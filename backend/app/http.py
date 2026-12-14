import base64
import hashlib
import json
import re
from collections.abc import AsyncIterator, Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Connection, text

from app.db import DB

USER = {"id": "anna", "display_name": "Анна Котова"}
PROJECT = {
    "id": "demo",
    "name": "Учебный проект",
    "roles": ["technologist"],
    "can_issue": False,
    "available_actions": ["upload_document", "create_card"],
    "updated_at": "2026-12-12T00:00:00Z",
}
CATALOG = {
    "id": "s15",
    "document_version_id": "demo-inventory",
    "kind": "inventory",
    "as_of": "2026-06-15",
    "status": "published",
    "row_count": 0,
    "issues": [],
    "importer_version": "demo-metadata-only",
    "updated_at": "2026-06-15T00:00:00Z",
}


class Problem(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


def missing():
    return Problem(404, "not_found", "Ресурс не найден.")


def utc(date: datetime) -> str:
    return date.astimezone(UTC).isoformat().replace("+00:00", "Z")


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


_identity: ContextVar[dict | None] = ContextVar("account", default=None)


def current_user():
    """Only the seed, CLI and background code run outside an authenticated request."""
    return _identity.get() or USER


def authorized(request: Request, db: DB) -> Connection:
    from app.auth import session_user

    principal = session_user(request, db)
    if principal is None:
        raise Problem(401, "session_required", "Войдите в систему ещё раз.")
    if request.path_params.get("project_id", PROJECT["id"]) != PROJECT["id"]:
        raise missing()
    request.state.principal = principal
    return db


async def scoped_user(
    request: Request, db: Annotated[Connection, Depends(authorized, scope="function")]
) -> AsyncIterator[Connection]:
    # Bind in the async request task so sync endpoints inherit the right identity.
    token = _identity.set(request.state.principal)
    try:
        yield db
    finally:
        _identity.reset(token)


Access = Annotated[Connection, Depends(scoped_user, scope="function")]


def command(
    db: Connection, request: Request, payload: dict, execute: Callable[[], tuple[int, dict, dict]]
) -> JSONResponse:
    key = request.headers.get("idempotency-key", "")
    if not re.fullmatch(r"[!-~]{1,255}", key):
        raise Problem(400, "key_required", "Передайте ключ повтора команды.")
    scope = fingerprint(
        [PROJECT["id"], current_user()["id"], request.method, request.url.path, key]
    )
    digest = fingerprint([payload, request.headers.get("if-match")])
    # Serialise identical keys even before the first transaction inserts its result.
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 0))"), {"id": scope})
    previous = (
        db.execute(text("SELECT * FROM commands WHERE scope=:id"), {"id": scope}).mappings().first()
    )
    if previous:
        if previous["fingerprint"] != digest:
            raise Problem(
                409, "idempotency_conflict", "Ключ повтора уже использован для другой команды."
            )
        return JSONResponse(previous["body"], previous["status"], previous["headers"])

    status, body, headers = execute()
    db.execute(
        text("""INSERT INTO commands(scope, fingerprint, status, headers, body)
        VALUES (:id, :digest, :status, :headers, :body)"""),
        {
            "id": scope,
            "digest": digest,
            "status": status,
            "headers": json.dumps(headers),
            "body": json.dumps(body),
        },
    )
    db.execute(
        text("""INSERT INTO audit_events(request_id, project_id, user_id, action, object_id, version)
        VALUES (:id, :project, :user, :action, :target, :version)"""),
        {
            "id": request.state.request_id,
            "project": PROJECT["id"],
            "user": current_user()["id"],
            "action": request.scope["route"].operation_id,
            "target": body.get("id") or body.get("card_id") or body["document_id"],
            "version": body.get("version"),
        },
    )
    return JSONResponse(body, status, headers)


Limit = Annotated[int, Query(ge=1, le=100)]


def paginate(db: Connection, source: str, params: dict, limit: int, cursor: str | None, serialize):
    """Keyset pagination. The source query must expose id and updated_at."""
    signature = fingerprint([source, params])
    bounds = ""
    if cursor is not None:
        try:
            sig, last_date, last_id = json.loads(base64.urlsafe_b64decode(cursor))
            stamp = datetime.fromisoformat(last_date)
            if sig != signature or stamp.tzinfo is None or not isinstance(last_id, str):
                raise ValueError
        except (ValueError, TypeError):
            raise Problem(400, "invalid_request", "Сбросьте фильтры и повторите поиск.") from None
        bounds = "WHERE (updated_at, id) < (:last_date, :last_id)"
        params.update(last_date=stamp, last_id=last_id)
    rows = (
        db.execute(
            text(f"""SELECT * FROM ({source}) AS page {bounds}
        ORDER BY updated_at DESC, id DESC LIMIT :count"""),
            {**params, "count": limit + 1},
        )
        .mappings()
        .all()
    )
    after = None
    if len(rows) > limit:
        last = rows[limit - 1]
        data = json.dumps([signature, utc(last["updated_at"]), last["id"]]).encode()
        after = base64.urlsafe_b64encode(data).decode()
    return {"items": [serialize(row) for row in rows[:limit]], "next_cursor": after}
