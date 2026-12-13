"""Immutable PDF regions and currently published handbook passages."""

from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

from app.cards import Label
from app.db import storage
from app.documents import get_source
from app.http import Access, Limit, Problem, command, missing, paginate, utc
from app.pdf import InvalidDocument
from app.render import read_region

router = APIRouter()
SOURCES = "SELECT * FROM evidence WHERE project_id=:project AND document_version_id=:version"


class Region(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    type: Literal["pdf"]
    page: int = Field(strict=True, ge=1)
    bbox: list[Annotated[float, Field(strict=True, ge=0, le=1)]] = Field(min_length=4, max_length=4)

    @model_validator(mode="after")
    def in_bounds(self):
        x, y, w, h = self.bbox
        if w <= 0 or h <= 0 or x + w > 1 or y + h > 1:
            raise ValueError("Область за пределами листа.")
        return self


class EvidenceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: Region
    execution: Label | None = None
    figure: Label | None = None


def as_evidence(row):
    return {
        k: v for k, v in row.items() if k != "project_id" and (v is not None or k == "raw_text")
    } | {"updated_at": utc(row["updated_at"])}


def insert(db, project, version_id, data, raw_text=None):
    row = (
        db.execute(
            text("""
        INSERT INTO evidence (project_id,id,document_version_id,execution,figure,address,raw_text)
        VALUES (:project, gen_random_uuid()::text, :version,:execution,:figure,:address,:raw)
        RETURNING *
    """),
            {
                "project": project,
                "version": version_id,
                "execution": data.execution,
                "figure": data.figure,
                "address": data.address.model_dump_json(),
                "raw": raw_text,
            },
        )
        .mappings()
        .one()
    )
    return as_evidence(row)


def get_linked(db, row, evidence_ids: list[str]):
    """Reject the entire batch if any source is missing, foreign, or on another figure."""
    params = {
        "project": row["project_id"],
        "version": row["drawing_version_id"],
        "ids": evidence_ids,
    }
    links = db.execute(text(SOURCES + " AND id = ANY(:ids)"), params).mappings()
    found = {
        ev["id"]: as_evidence(ev)
        for ev in links
        if ev["execution"] in (None, row["execution"]) and ev["figure"] in (None, row["figure"])
    }
    if not evidence_ids or len(found) != len(evidence_ids):
        raise Problem(422, "invalid_evidence", "Выделите фрагменты текущего чертежа и исполнения.")
    return [found[i] for i in evidence_ids]


def _visible_evidence(project_id):
    """Keep DjVu links in sync with the same successful import and index as search."""
    from app import retrieval

    query = f"""
        SELECT src.* FROM evidence src WHERE src.project_id=:project
        AND (src.address->>'type' <> 'djvu' OR EXISTS (
            SELECT 1 {retrieval.FRAGMENTS}
            WHERE {retrieval.ORIGINAL} AND d.kind='handbook' AND f.kind='handbook'
                AND e.id=src.id AND d.version_id=src.document_version_id
        ))
    """
    return query, {"project": project_id, "revision": retrieval.INDEX_VERSION}


@router.get("/evidence/{id}", operation_id="getEvidence")
def get_evidence(project_id: str, id: str, db: Access):
    if id.startswith("stock-"):
        from app.inventory import row_evidence

        return row_evidence(db, project_id, id)
    query, params = _visible_evidence(project_id)
    row = db.execute(text(query + " AND id=:id"), {**params, "id": id}).mappings().first()
    if not row:
        raise missing()
    return as_evidence(row)


@router.get("/document-versions/{id}/evidence", operation_id="listEvidence")
def list_evidence(
    project_id: str,
    id: str,
    db: Access,
    limit: Limit = 25,
    cursor: str | None = None,
    page: Annotated[int | None, Query(ge=1)] = None,
    sheet: str | None = None,
    execution: str | None = None,
):
    get_source(db, project_id, id)
    query, params = _visible_evidence(project_id)
    query += " AND document_version_id=:version"
    params["version"] = id
    if page is not None:
        query += " AND CAST(address->>'page' AS integer)=:page"
        params["page"] = page
    if execution is not None:
        query += " AND execution=:execution"
        params["execution"] = execution
    if sheet is not None:
        raise Problem(422, "invalid_field", "Выберите страницу PDF.")
    return paginate(db, query, params, limit, cursor, as_evidence)


@router.post("/document-versions/{id}/evidence", operation_id="createEvidence", status_code=201)
def create_evidence(project_id: str, id: str, db: Access, request: Request, data: EvidenceInput):
    source = get_source(db, project_id, id)
    if source["kind"] != "drawing":
        raise Problem(422, "invalid_evidence", "Выделять области можно только на чертеже.")
    if data.address.page > source["pages"]:
        raise Problem(422, "invalid_evidence", "Такого листа в документе нет.")

    def execute():
        try:
            _, excerpt = read_region(
                storage / f"{id}.pdf", data.address.page, data.address.bbox, 320
            )
        except InvalidDocument:
            raise Problem(422, "invalid_evidence", "Выделите более крупный фрагмент.") from None
        ev = insert(db, project_id, id, data, excerpt.strip() or None)
        return 201, ev, {"Location": f"/api/v1/projects/{project_id}/evidence/{ev['id']}"}

    return command(db, request, data.model_dump(), execute)
