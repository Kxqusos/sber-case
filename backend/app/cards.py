import json
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import Connection, text

from app.db import storage
from app.documents import get_source
from app.http import CATALOG, USER, Access, Limit, Problem, command, missing, paginate, utc

router = APIRouter()
Label = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=300, pattern="^[^\\x00]+$"),
]
Stage = Literal["draft", "processing", "review", "ready", "issued", "archived"]


class InputField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(pattern="^[a-z][a-z0-9_]*$")
    raw_value: str | None = Field(max_length=4000, pattern="^[^\\x00]*$")
    unit: Label | None = None
    scope: Label | None = None


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Label
    drawing_version_id: Label
    execution: Label
    figure: Label
    catalog_snapshot_id: Label | None = None
    fields: list[InputField] = Field(default_factory=list, max_length=100)
    ruleset_id: None = None
    assignee_id: None = None
    tool_request: None = None


class Patch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Label | None = None
    execution: Label | None = None
    figure: Label | None = None


def summary(row):
    return {
        **{
            k: row[k]
            for k in (
                "id",
                "series_id",
                "revision",
                "version",
                "input_version",
                "stage",
                "name",
                "execution",
                "figure",
                "author_id",
                "assignee_id",
                "open_findings",
            )
        },
        "latest_job": None,
        "updated_at": utc(row["updated_at"]),
    }


def detail(row):
    card = summary(row)
    checked = row["stage"] in ("ready", "issued")
    card.update(
        drawing_version_id=row["drawing_version_id"],
        catalog_snapshot_id=row["catalog_snapshot_id"],
        ruleset_id="demo-rules" if checked else None,
        fields=row["fields"],
        findings=[],
        tool_request=None,
        selected_tool=None,
        check_run_id=f"check-{row['id']}" if checked else None,
        blockers=[] if checked else ["not_checked"],
        available_actions=["edit"] if row["stage"] == "draft" and not row["sample"] else [],
    )
    if row["sample"]:
        for field in ("material", "length", "mass")[: row["open_findings"]]:
            card["findings"].append(
                {
                    "id": f"{row['id']}-{field}",
                    "code": "demo_review",
                    "field": field,
                    "state": "open",
                    "evidence_ids": [],
                    "basis": "drawing",
                    "message": "Учебный пример. Проверьте значение вручную.",
                    "blocking": True,
                    "updated_at": card["updated_at"],
                }
            )
        if row["stage"] == "issued":
            card.update(
                report_id="demo-report",
                content_url=(
                    f"/api/v1/projects/{row['project_id']}/cards/{row['id']}/reports/demo-report/content"
                ),
            )
    return card


def etag(row):
    return f'"{row["id"]}-v{row["version"]}"'


def snapshot(db: Connection, row):
    data = detail(row)
    db.execute(
        text("""INSERT INTO card_versions(project_id,card_id,version,snapshot)
        VALUES (:project,:card,:version,:snapshot)"""),
        {
            "project": row["project_id"],
            "card": row["id"],
            "version": row["version"],
            "snapshot": json.dumps(data),
        },
    )
    return data


@router.get("/cards", operation_id="listCards")
def cards(
    project_id: str,
    db: Access,
    limit: Limit = 25,
    cursor: str | None = None,
    q: Label | None = None,
    stage: Stage | None = None,
    author_id: Label | None = None,
    assignee_id: Label | None = None,
):
    query = "SELECT * FROM cards WHERE project_id=:project"
    params = {"project": project_id}
    for key, value in (("stage", stage), ("author_id", author_id), ("assignee_id", assignee_id)):
        if value is not None:
            query += f" AND {key}=:{key}"
            params[key] = value
    if q is not None:
        # PostgreSQL with the C locale only lowercases ASCII.
        upper = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"
        query += """ AND (strpos(translate(lower(name),:upper,:lower),:name)>0
                        OR strpos(series_id,:number)>0)"""
        params.update(
            upper=upper, lower=upper.lower(), name=q.lower(), number=q.lower().replace("пр-", "pr-")
        )
    return paginate(db, query, params, limit, cursor, summary)


@router.post("/cards", operation_id="createCard", status_code=201)
def create(project_id: str, db: Access, request: Request, draft: Draft):
    get_source(db, project_id, draft.drawing_version_id)
    if draft.catalog_snapshot_id not in (None, CATALOG["id"]):
        raise missing()

    def execute():
        fields = [
            dict(item.model_dump(exclude_unset=True), confirmed=False) for item in draft.fields
        ]
        if len({(i.field, i.scope) for i in draft.fields}) != len(fields):
            raise Problem(422, "invalid_field", "Поле в одной области указано несколько раз.")
        number = db.scalar(text("SELECT nextval('series_number')"))
        params = {
            **draft.model_dump(),
            "id": uuid4().hex,
            "series": f"pr-{number:03}",
            "project": project_id,
            "user": USER["id"],
            "fields": json.dumps(fields),
        }
        row = (
            db.execute(
                text("""INSERT INTO cards(project_id,id,series_id,name,execution,figure,
            author_id,drawing_version_id,catalog_snapshot_id,fields)
            VALUES (:project,:id,:series,:name,:execution,:figure,
                :user,:drawing_version_id,:catalog_snapshot_id,:fields) RETURNING *"""),
                params,
            )
            .mappings()
            .one()
        )
        snapshot(db, row)
        body = {
            k: row[k] for k in ("id", "series_id", "revision", "version", "input_version", "stage")
        }
        return 201, body, {"ETag": etag(row), "Location": f"{request.url.path}/{row['id']}"}

    return command(db, request, draft.model_dump(), execute)


def get_row(db: Connection, project: str, id: str, *, lock=False):
    query = "SELECT * FROM cards WHERE project_id=:project AND id=:id"
    if lock:
        query += " FOR UPDATE"
    row = db.execute(text(query), {"project": project, "id": id}).mappings().first()
    if not row:
        raise missing()
    return row


@router.get("/cards/{card_id}", operation_id="getCard")
def card(project_id: str, card_id: str, db: Access, response: Response):
    row = get_row(db, project_id, card_id)
    response.headers["ETag"] = etag(row)
    return detail(row)


@router.get("/cards/{card_id}/versions/{version}", operation_id="getCardVersion")
def historical_card(project_id: str, card_id: str, version: Annotated[int, Path(ge=1)], db: Access):
    data = db.scalar(
        text("""SELECT snapshot FROM card_versions
        WHERE project_id=:project AND card_id=:card AND version=:version"""),
        {"project": project_id, "card": card_id, "version": version},
    )
    if not data:
        raise missing()
    return {**data, "available_actions": []}


@router.patch("/cards/{card_id}", operation_id="updateCard")
def change(project_id: str, card_id: str, db: Access, request: Request, patch: Patch):
    changes = patch.model_dump(exclude_unset=True)
    if not changes or None in changes.values():
        raise Problem(422, "invalid_field", "Укажите изменённые значения карточки.")
    current = get_row(db, project_id, card_id, lock=True)
    if current["author_id"] != USER["id"]:
        raise Problem(403, "forbidden", "Вы не можете изменить эту карточку.")

    def execute():
        expected = request.headers.get("if-match")
        if not expected:
            raise Problem(428, "precondition_required", "Передайте метку актуальной версии.")
        if expected != etag(current):
            raise Problem(412, "version_conflict", "Карточка изменилась. Сравните изменения.")
        if current["sample"] or current["stage"] != "draft":
            raise Problem(409, "invalid_stage", "Доступен только просмотр.")
        new = {**current, **changes}
        affects_input = any(new[k] != current[k] for k in ("execution", "figure"))
        row = (
            db.execute(
                text("""UPDATE cards SET name=:name,execution=:execution,
            figure=:figure,version=version+1,input_version=input_version+:delta,updated_at=now()
            WHERE project_id=:project_id AND id=:id RETURNING *"""),
                {**new, "delta": int(affects_input)},
            )
            .mappings()
            .one()
        )
        return 200, snapshot(db, row), {"ETag": etag(row)}

    return command(db, request, changes, execute)


@router.get("/cards/{card_id}/reports/{id}/content", operation_id="downloadReport")
def sample_report(project_id: str, card_id: str, id: str, db: Access):
    row = get_row(db, project_id, card_id)
    if not row["sample"] or row["stage"] != "issued" or id != "demo-report":
        raise missing()
    return FileResponse(
        storage / f"{card_id}-report.pdf", media_type="application/pdf", filename="demo-report.pdf"
    )
