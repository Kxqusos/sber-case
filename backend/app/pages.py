"""Private, bounded rendering of the same PDF pages and regions used by extraction."""

from threading import BoundedSemaphore
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Path, Query, Response

from app import djvu, drawing
from app.db import storage
from app.documents import get_source
from app.evidence import get_evidence
from app.http import Access, Problem, missing
from app.pdf import InvalidDocument
from app.render import render_region

router = APIRouter()
# A render runs in a separate process. Bound the total memory spent on large sheets.
slots = BoundedSemaphore(2)


@router.get("/document-versions/{id}/layout", operation_id="getDrawingLayout")
def layout(project_id: str, id: str, db: Access, page: Annotated[int, Query(ge=1)] = 1):
    source = get_source(db, project_id, id)
    if source["kind"] != "drawing":
        raise missing()
    if not source["pages"] or page > source["pages"]:
        raise missing()
    if page == 1 and source["drawing_layout"] is not None:
        return source["drawing_layout"]
    return read_layout(source["version_id"], page)


def read_layout(version_id: str, page: int = 1):
    """Parse an already authorized sheet, including imports that predate the layout cache."""
    if not slots.acquire(timeout=4):
        raise Problem(503, "busy", "Разбор листа занят. Повторите запрос.")
    try:
        return drawing.describe(storage / f"{version_id}.pdf", page)
    finally:
        slots.release()


def _image(source, page: int, bbox: list[float], edge: int) -> Response:
    if not source["pages"] or page > source["pages"]:
        raise missing()
    if not slots.acquire(timeout=4):
        raise Problem(503, "busy", "Предпросмотр занят. Повторите запрос.")
    try:
        if source["kind"] == "handbook":
            png = djvu.render_page(storage / f"{source['version_id']}.djvu", page, edge)
        else:
            png = render_region(storage / f"{source['version_id']}.pdf", page, bbox, edge)
    except InvalidDocument:
        raise Problem(422, "invalid_document", "Не удалось открыть выбранный лист.") from None
    finally:
        slots.release()
    return Response(
        png,
        media_type="image/png",
        headers={
            "X-Page-Count": str(source["pages"]),
            "X-Filename": quote(source["filename"], safe=""),
        },
    )


@router.get("/document-versions/{id}/pages/{page}", operation_id="getDrawingPage")
def drawing_page(project_id: str, id: str, page: Annotated[int, Path(ge=1)], db: Access):
    source = get_source(db, project_id, id)
    return _image(source, page, [0, 0, 1, 1], 3000)


@router.get("/evidence/{id}/image", operation_id="getEvidenceImage")
def evidence_image(project_id: str, id: str, db: Access):
    evidence = get_evidence(project_id, id, db)
    area = evidence["address"]
    if area["type"] not in ("pdf", "djvu"):
        raise missing()
    source = get_source(db, project_id, evidence["document_version_id"])
    if (area["type"] == "djvu") != (source["kind"] == "handbook"):
        raise missing()
    if area["type"] == "djvu":
        return _image(source, area["page"], [0, 0, 1, 1], 2300)
    return _image(source, area["page"], area["bbox"], 1200)
