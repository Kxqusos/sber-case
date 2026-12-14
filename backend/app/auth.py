"""Private project accounts, opaque sessions and throttled local sign-in."""

import os
import re
import secrets
from threading import BoundedSemaphore
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app import passwords
from app.db import DB, demo_mode, origins
from app.http import USER, fingerprint, missing

router = APIRouter()
_USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_HASH_SLOTS = BoundedSemaphore(2)
_LIFETIME = 7 * 86400
_IDLE = 86400


def configured_mode():
    selected = os.getenv("AUTH_MODE", "password")
    if (
        selected == "local"
        and demo_mode
        and origins
        and all(urlsplit(url).hostname in {"localhost", "127.0.0.1", "::1"} for url in origins)
    ):
        return "local"
    return "password"


mode = configured_mode()


def _normalize(username: str):
    return username.strip().lower()


def _save_account(db, username, encoded, display_name, *, initial=False):
    username = _normalize(username)
    display_name = display_name.strip()
    if (
        not _USERNAME.fullmatch(username)
        or not display_name.isprintable()
        or not 1 <= len(display_name) <= 100
    ):
        raise ValueError("Проверьте логин и имя пользователя.")
    if not passwords.valid_hash(encoded):
        raise ValueError("Неверный формат хеша.")
    # Keep the owner of all earlier demo passports and their history.
    user_id = USER["id"] if username == "demo" else uuid4().hex
    conflict = (
        "DO NOTHING"
        if initial
        else """DO UPDATE SET
        password_hash=EXCLUDED.password_hash, display_name=EXCLUDED.display_name,
        active=true, updated_at=clock_timestamp()"""
    )
    row = (
        db.execute(
            text(f"""INSERT INTO accounts(id,username,display_name,password_hash)
                VALUES (:id,:username,:display,:encoded) ON CONFLICT(username) {conflict}
                RETURNING id,display_name"""),
            {"id": user_id, "username": username, "display": display_name, "encoded": encoded},
        )
        .mappings()
        .first()
    )
    if row:
        _revoke(db, row["id"], username)
        return dict(row)
    return None


def _revoke(db, user_id, username):
    db.execute(text("DELETE FROM sessions WHERE user_id=:id"), {"id": user_id})
    db.execute(text("DELETE FROM login_attempts WHERE bucket=:key"), {"key": fingerprint(username)})


def set_password(db, username, password, display_name):
    return _save_account(db, username, passwords.make_hash(password), display_name)


def disable(db, username):
    username = _normalize(username)
    key = db.scalar(
        text("""UPDATE accounts SET active=false, updated_at=clock_timestamp()
                        WHERE username=:username RETURNING id"""),
        {"username": username},
    )
    if not key:
        raise ValueError("Нет такого пользователя.")
    _revoke(db, key, username)


def worker_user(db, user_id: str, *, lock=True):
    if mode == "local":
        return USER if user_id == USER["id"] else None
    row = (
        db.execute(
            text(
                "SELECT id,display_name FROM accounts WHERE id=:id AND active"
                + (" FOR SHARE" if lock else "")
            ),
            {"id": user_id},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def session_user(request, db):
    token = request.cookies.get("session")
    if not token or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token):
        return None
    digest = fingerprint(token)
    row = (
        db.execute(
            text("""SELECT user_id, idle_until < now() + interval '23 hours' AS renew
            FROM sessions WHERE token_hash=:token AND auth_kind=:kind
            AND expires_at > now() AND idle_until > now()"""),
            {"token": digest, "kind": mode},
        )
        .mappings()
        .first()
    )
    if not row:
        return None
    user = worker_user(db, row["user_id"], lock=False)
    if user and row["renew"]:
        db.execute(
            text("""UPDATE sessions SET idle_until=now()+make_interval(secs=>:idle)
            WHERE token_hash=:token AND idle_until > now()"""),
            {"token": digest, "idle": _IDLE},
        )
    return user


def _drop_cookie_session(request, db):
    if token := request.cookies.get("session"):
        db.execute(
            text("DELETE FROM sessions WHERE token_hash=:token"), {"token": fingerprint(token)}
        )


def _cookie_options(request):
    return {
        "path": "/api/v1",
        "secure": request.headers["origin"].startswith("https://"),
        "httponly": True,
        "samesite": "strict",
    }


def _issue(db, request, response, user):
    _drop_cookie_session(request, db)
    token = secrets.token_urlsafe(32)
    db.execute(
        text(
            "DELETE FROM sessions WHERE expires_at<=now() OR idle_until<=now() OR auth_kind IS NULL"
        )
    )
    db.execute(
        text("""INSERT INTO sessions(token_hash,user_id,auth_kind,expires_at,idle_until)
        VALUES (:token,:user,:kind,now()+make_interval(secs=>:life),now()+make_interval(secs=>:idle))"""),
        {
            "token": fingerprint(token),
            "user": user["id"],
            "kind": mode,
            "life": _LIFETIME,
            "idle": _IDLE,
        },
    )
    response.set_cookie("session", token, max_age=_LIFETIME, **_cookie_options(request))
    return user


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f]+$")
    password: str = Field(min_length=1, max_length=256, repr=False)


@router.get("/auth/config", operation_id="getAuthConfig")
def config():
    return {"mode": mode}


@router.post("/demo/session", operation_id="startDemoSession")
def local_login(db: DB, request: Request, response: Response):
    if mode != "local":
        raise missing()
    return _issue(db, request, response, USER)


def _reject(request, limited=False):
    # Return a response so that failed attempts commit with the transaction.
    return JSONResponse(
        {
            "error": {
                "code": "login_limited" if limited else "invalid_credentials",
                "message": "Слишком много попыток. Повторите через минуту."
                if limited
                else "Неверный логин или пароль.",
                "request_id": request.state.request_id,
                "retryable": limited,
            }
        },
        429 if limited else 401,
        headers={"Retry-After": "60"} if limited else {},
    )


@router.post("/auth/login", operation_id="login")
def login(db: DB, request: Request, response: Response, data: LoginRequest):
    if mode != "password":
        raise missing()
    key = _normalize(data.username)
    bucket = fingerprint(key)
    if not _HASH_SLOTS.acquire(blocking=False):
        return _reject(request, True)
    try:
        # Lock only the affected login. Keep counters across workers and restarts.
        if not db.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 1))"), {"key": bucket}
        ):
            return _reject(request, True)
        db.execute(text("DELETE FROM login_attempts WHERE expires_at <= now()"))
        row = (
            db.execute(
                text("""SELECT id,display_name,password_hash FROM accounts
                          WHERE username=:name AND active FOR SHARE"""),
                {"name": key},
            )
            .mappings()
            .first()
        )
        if db.scalar(
            text("SELECT failures>=6 FROM login_attempts WHERE bucket=:key"), {"key": bucket}
        ):
            return _reject(request, True)
        if not passwords.verify(data.password, row["password_hash"] if row else None) or not row:
            db.execute(
                text("""INSERT INTO login_attempts(bucket,failures,expires_at)
                        VALUES (:key,1,now()+interval '60 seconds')
                        ON CONFLICT(bucket) DO UPDATE SET failures=login_attempts.failures+1"""),
                {"key": bucket},
            )
            return _reject(request)
        db.execute(text("DELETE FROM login_attempts WHERE bucket=:key"), {"key": bucket})
        return _issue(db, request, response, {"id": row["id"], "display_name": row["display_name"]})
    finally:
        _HASH_SLOTS.release()


@router.post("/auth/logout", operation_id="logout", status_code=204)
def logout(db: DB, request: Request):
    _drop_cookie_session(request, db)
    response = Response(status_code=204)
    response.delete_cookie("session", **_cookie_options(request))
    return response
