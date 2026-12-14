"""Transactional review commands and the read-only, versioned review log."""

import json
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Query, Request
from pydantic import Field, model_validator
from sqlalchemy import text

from app.cards import active, detail, etag, get_row, require_edit, save_version
from app.decisions import (
    CheckRequest,
    Decisions,
    Input,
    Label,
    Links,
    apply,
    ensure_fields,
    invalid,
)
from app.documents import get_source
from app.evidence import get_linked
from app.http import Access, Limit, Problem, command, missing, paginate, utc

router = APIRouter(prefix="/cards/{card_id}")
Version = Annotated[int | None, Query(ge=1)]
Basis = Literal["drawing", "standard", "inventory", "equipment", "project"]


class Extraction(Input):
    document_version_id: Label
    pages: list[Annotated[int, Field(strict=True, ge=1)]] | None = Field(
        default=None, min_length=1, max_length=3
    )
    evidence_ids: Links | None = None

    @model_validator(mode="after")
    def one_selection(self):
        chosen = self.pages or self.evidence_ids
        if (
            not chosen
            or len(chosen) > 3
            or len(set(chosen)) != len(chosen)
            or len(self.model_fields_set) != 2
        ):
            raise ValueError("Укажите до трёх страниц или областей.")
        return self


def enqueue(db, row, kind, event_type, changes, *, regions=None, event=None):
    task = {"id": uuid4().hex, "type": kind, "status": "queued"}
    state = {
        **changes,
        "latest_job": task,
        "stage": "processing" if kind == "extract" else row["stage"],
        "check_run_id": row["check_run_id"] if kind == "report" else None,
    }
    meta = {**(event or {}), "job_id": task["id"]}
    if tool := changes.get("selected_tool"):
        selection = tool["selection"]
        meta["evidence_ids"] = [
            selection["evidence_id"],
            "stock-" + selection["row_id"].removeprefix("r"),
        ]
    updated = save_version(db, row, state, event_type, inputs=bool(changes), event=meta)
    table = "report_jobs" if kind == "report" else "review_jobs"
    db.execute(
        text(f"""INSERT INTO {table}(project_id,id,card_id,version,input_version,
        document_version_id,kind,regions)
        VALUES (:project_id,:task,:id,:version,:input_version,:drawing_version_id,:kind,:regions)"""),
        {**updated, "task": task["id"], "kind": kind, "regions": json.dumps(regions or [])},
    )
    location = f"/api/v1/projects/{row['project_id']}/jobs/{task['id']}"
    return (
        202,
        {
            "card_id": row["id"],
            "version": updated["version"],
            "job_id": task["id"],
            "stage": updated["stage"],
        },
        {"Location": location, "ETag": etag(updated)},
    )


def enqueue_check(db, row, event_type="tool_selected", *, changes, event=None):
    if row["stage"] != "review":
        raise Problem(409, "invalid_stage", "Сначала откройте сверку чертежа.")
    return enqueue(db, row, "check", event_type, changes, event=event)


@router.post("/extractions", operation_id="startExtraction", status_code=202)
def extract(project_id: str, card_id: str, db: Access, request: Request, data: Extraction):
    row = get_row(db, project_id, card_id, lock=True)

    def execute():
        require_edit(row, request)
        if data.document_version_id != row["drawing_version_id"]:
            raise Problem(422, "invalid_evidence", "Выберите исходный чертёж карточки.")
        doc = get_source(db, project_id, data.document_version_id)
        if data.pages:
            if max(data.pages) > doc["pages"]:
                raise Problem(422, "invalid_evidence", "Выбранного листа нет в документе.")
            regions = [{"page": page, "bbox": [0, 0, 1, 1]} for page in data.pages]
        else:
            regions = [
                {"id": e["id"], "page": e["address"]["page"], "bbox": e["address"]["bbox"]}
                for e in get_linked(db, row, data.evidence_ids)
            ]
        return enqueue(
            db,
            row,
            "extract",
            "extraction_started",
            {},
            regions=regions,
            event={"evidence_ids": data.evidence_ids or []},
        )

    return command(db, request, data.model_dump(), execute)


@router.post("/manual-review", operation_id="startManualReview")
def manual(project_id: str, card_id: str, db: Access, request: Request):
    row = get_row(db, project_id, card_id, lock=True)

    def execute():
        require_edit(row, request, manual=True)
        changes = {"stage": "review", "fields": ensure_fields(row)}
        if active(row):
            job_id = row["latest_job"]["id"]
            db.execute(
                text("""UPDATE review_jobs SET status='cancelled',lease_until=NULL,
                next_attempt_at=NULL, updated_at=clock_timestamp()
                WHERE project_id=:project AND card_id=:card AND id=:job"""),
                {"project": project_id, "card": card_id, "job": job_id},
            )
            changes["latest_job"] = {**row["latest_job"], "status": "cancelled"}
        updated = save_version(db, row, changes, "manual_review")
        return 200, detail(updated), {"ETag": etag(updated)}

    return command(db, request, {}, execute)


@router.post("/decisions", operation_id="submitDecisions", status_code=202)
def decide(project_id: str, card_id: str, db: Access, request: Request, data: Decisions):
    row = get_row(db, project_id, card_id, lock=True)
    payload = data.model_dump(exclude_unset=True)

    def execute():
        require_edit(row, request)
        changes = apply(db, row, data.items)
        ids = list(dict.fromkeys(i for d in data.items for i in d.evidence_ids or []))
        event = {"decisions": payload["items"], "evidence_ids": ids}
        return enqueue_check(db, row, "decisions", changes=changes, event=event)

    return command(db, request, payload, execute)


@router.post("/checks", operation_id="startCheck", status_code=202)
def check(project_id: str, card_id: str, db: Access, request: Request, data: CheckRequest):
    row = get_row(db, project_id, card_id, lock=True)
    payload = data.model_dump(exclude_none=True)

    def execute():
        require_edit(row, request)
        if row["check_run_id"] and not data.reason:
            raise invalid("Укажите причину повторной сверки.")
        return enqueue_check(db, row, "check_started", changes={}, event=payload)

    return command(db, request, payload, execute)


def history_entry(row):
    snapshot = row["snapshot"]
    event = row["event"] or {
        "event_type": "created" if row["version"] == 1 else "updated",
        "actor_id": snapshot["author_id"],
        "evidence_ids": [],
    }
    return {
        **event,
        "id": row["id"],
        "version": row["version"],
        "occurred_at": utc(row["updated_at"]),
    }


@router.get("/history", operation_id="listCardHistory")
def history(
    project_id: str, card_id: str, db: Access, limit: Limit = 25, cursor: str | None = None
):
    get_row(db, project_id, card_id)
    sql = """SELECT card_id || '-' || version AS id,version,event,snapshot,
           CAST(snapshot->>'updated_at' AS timestamptz) AS updated_at FROM card_versions
           WHERE project_id=:project AND card_id=:card"""
    return paginate(db, sql, {"project": project_id, "card": card_id}, limit, cursor, history_entry)


@router.get("/findings", operation_id="listFindings")
def findings(
    project_id: str,
    card_id: str,
    db: Access,
    version: Version = None,
    field: str | None = None,
    status: Literal["open", "resolved", "dismissed"] | None = None,
    basis: Basis | None = None,
    limit: Limit = 25,
    cursor: str | None = None,
):
    row = get_row(db, project_id, card_id)
    params = {"project": project_id, "card": card_id, "version": version or row["version"]}
    if params["version"] > row["version"]:
        raise missing()
    sql = """SELECT item->>'id' AS id,item,CAST(item->>'updated_at' AS timestamptz) AS updated_at
        FROM card_versions, jsonb_array_elements(snapshot->'findings') AS item
        WHERE project_id=:project AND card_id=:card AND version=:version"""
    if version is None:
        sql += " AND item->>'id'=ANY(:visible)"
        params["visible"] = [f["id"] for f in row["findings"]]
    for key, value in (("field", field), ("state", status), ("basis", basis)):
        if value is not None:
            sql += f" AND item->>'{key}'=:{key}"
            params[key] = value
    return paginate(db, sql, params, limit, cursor, lambda x: x["item"])


@router.get("/checks", operation_id="listChecks")
def checks(
    project_id: str,
    card_id: str,
    db: Access,
    version: Version = None,
    field: str | None = None,
    status: Literal["passed", "failed", "unavailable", "needs_review"] | None = None,
    basis: Basis | None = None,
    limit: Limit = 25,
    cursor: str | None = None,
):
    get_row(db, project_id, card_id)
    sql = """SELECT check_run->>'id' AS id, check_run,
           CAST(check_run->>'updated_at' AS timestamptz) AS updated_at
           FROM card_versions WHERE project_id=:project AND card_id=:card AND check_run IS NOT NULL"""
    params = {"project": project_id, "card": card_id}
    if version is not None:
        sql += " AND version=:version"
        params["version"] = version
    filters = {key: v for key, v in (("field", field), ("basis", basis), ("status", status)) if v}
    if filters:
        sql += " AND check_run->'results' @> CAST(:filters AS jsonb)"
        params["filters"] = json.dumps([filters])
    return paginate(db, sql, params, limit, cursor, lambda x: x["check_run"])
