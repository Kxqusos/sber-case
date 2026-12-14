import hashlib
import os
from uuid import uuid4

from fastapi import APIRouter, Form, Request, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import Connection, text

from app import db as database
from app.db import storage
from app.http import Access, Limit, Problem, command, current_user, missing, paginate, utc
from app.pdf import MAX_BYTES

router = APIRouter()
SOURCES = """SELECT d.*, j.id AS job_id, j.status, j.attempt, j.error, j.updated_at,
    j.status='succeeded' AND NOT EXISTS (
        SELECT FROM cards c WHERE c.project_id=d.project_id
        AND c.drawing_version_id=d.version_id AND c.sample
    ) AS searchable
    FROM documents d JOIN jobs j USING (project_id, version_id)
    WHERE d.project_id=:project"""


def version(row):
    return {
        "id": row["version_id"],
        "document_id": row["id"],
        "kind": row["kind"],
        "revision": 1,
        "media_type": "image/vnd.djvu" if row["kind"] == "handbook" else "application/pdf",
        "searchable": row["searchable"],
        "created_at": utc(row["created_at"]),
        "updated_at": utc(row["updated_at"]),
        "as_of": None,
        **{
            key: row[key]
            for key in (
                "filename",
                "size_bytes",
                "sha256",
                "pages",
                "status",
                "job_id",
                "uploaded_by",
            )
        },
    }


def document(row):
    return {
        "id": row["id"],
        "name": row["filename"],
        "kind": row["kind"],
        "current_version_id": row["version_id"] if row["status"] == "succeeded" else None,
        "latest_version": version(row),
        "updated_at": utc(row["updated_at"]),
    }


def get_source(db: Connection, project: str, version_id: str):
    row = (
        db.execute(text(SOURCES + " AND d.version_id=:id"), {"project": project, "id": version_id})
        .mappings()
        .first()
    )
    if not row:
        raise missing()
    if row["status"] != "succeeded":
        raise Problem(409, "not_ready", "Дождитесь успешной загрузки чертежа.")
    return row


@router.get("/documents", operation_id="listDocuments")
def documents(project_id: str, db: Access, limit: Limit = 25, cursor: str | None = None):
    query = SOURCES
    if not database.demo_seed:
        # Keep new uploads and sources shared with at least one regular card.
        query += """ AND NOT EXISTS (
            SELECT FROM cards c WHERE c.project_id=d.project_id
            AND c.drawing_version_id=d.version_id HAVING bool_and(c.sample)
        )"""
    return paginate(db, query, {"project": project_id}, limit, cursor, document)


@router.get("/documents/{id}/versions", operation_id="listDocumentVersions")
def versions(project_id: str, id: str, db: Access, limit: Limit = 25, cursor: str | None = None):
    result = paginate(
        db, SOURCES + " AND d.id=:id", {"project": project_id, "id": id}, limit, cursor, version
    )
    if not result["items"]:
        raise missing()
    return result


@router.post("/documents", operation_id="uploadDocument", status_code=202)
def upload(project_id: str, db: Access, request: Request, file: UploadFile, kind: str = Form()):
    filename = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
    if not filename or len(filename) > 300 or not filename.isprintable():
        raise Problem(422, "invalid_document", "Проверьте имя файла.")
    if file.size and file.size > MAX_BYTES:
        raise Problem(413, "file_too_large", "Выберите файл размером до 50 МБ.")
    if kind != "drawing" or file.content_type != "application/pdf" or file.file.read(5) != b"%PDF-":
        raise Problem(415, "unsupported_media", "Загрузите чертёж в формате PDF.")
    file.file.seek(0)
    digest = hashlib.file_digest(file.file, "sha256").hexdigest()
    payload = {"kind": kind, "filename": filename, "sha256": digest}

    def execute():
        doc, ver, job = (uuid4().hex for _ in range(3))
        path = storage / f"{ver}.pdf"
        file.file.seek(0)
        try:
            with path.open("xb") as target:
                while chunk := file.file.read(1024 * 1024):
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
            db.execute(
                text("""INSERT INTO documents(project_id, id, version_id, filename,sha256,size_bytes,uploaded_by)
                VALUES (:project,:doc,:ver,:name,:hash,:size,:user)"""),
                {
                    "project": project_id,
                    "doc": doc,
                    "ver": ver,
                    "name": filename,
                    "hash": digest,
                    "size": file.size,
                    "user": current_user()["id"],
                },
            )
            db.execute(
                text("""INSERT INTO jobs(project_id,id,version_id)
                VALUES (:project,:job,:ver)"""),
                {"project": project_id, "job": job, "ver": ver},
            )
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return (
            202,
            {"document_id": doc, "document_version_id": ver, "job_id": job, "status": "queued"},
            {"Location": f"/api/v1/projects/{project_id}/jobs/{job}"},
        )

    return command(db, request, payload, execute)


@router.get("/jobs/{id}", operation_id="getJob")
def job(project_id: str, id: str, db: Access, response: Response):
    row = (
        db.execute(text(SOURCES + " AND j.id=:id"), {"project": project_id, "id": id})
        .mappings()
        .first()
    )
    if not row:
        review = (
            db.execute(
                text("""SELECT id,card_id,document_version_id,attempt,status,result,error,kind,updated_at,next_attempt_at
                    FROM review_jobs WHERE project_id=:project AND id=:id
                    UNION ALL
                    SELECT id,card_id,document_version_id,attempt,status,result,error,kind,updated_at,next_attempt_at
                    FROM report_jobs WHERE project_id=:project AND id=:id"""),
                {"project": project_id, "id": id},
            )
            .mappings()
            .first()
        )
        if not review:
            raise missing()
        response.headers["ETag"] = f'"{id}-{review["attempt"]}-{review["status"]}"'
        return {
            **{
                k: review[k]
                for k in (
                    "id",
                    "card_id",
                    "document_version_id",
                    "attempt",
                    "status",
                    "result",
                    "error",
                )
            },
            "type": review["kind"],
            "updated_at": utc(review["updated_at"]),
            "next_attempt_at": utc(review["next_attempt_at"])
            if review["next_attempt_at"]
            else None,
        }
    response.headers["ETag"] = f'"{id}-{row["attempt"]}-{row["status"]}"'
    result = None
    if row["status"] == "succeeded":
        result = {
            "document_id": row["id"],
            "document_version_id": row["version_id"],
            "pages": row["pages"],
        }
    return {
        "id": id,
        "type": "import",
        "attempt": row["attempt"],
        "status": row["status"],
        "document_version_id": row["version_id"],
        "result": result,
        "error": row["error"],
        "updated_at": utc(row["updated_at"]),
    }


@router.get("/document-versions/{id}/preview", operation_id="getDrawingPreview")
def preview(project_id: str, id: str, db: Access):
    row = get_source(db, project_id, id)
    path = storage / f"{id}.png"
    if not path.is_file():
        raise OSError
    return FileResponse(path, media_type="image/png", headers={"X-Page-Count": str(row["pages"])})


@router.get("/document-versions/{id}/content", operation_id="downloadDocumentVersion")
def content(project_id: str, id: str, db: Access):
    row = get_source(db, project_id, id)
    handbook = row["kind"] == "handbook"
    path = storage / (id + (".djvu" if handbook else ".pdf"))
    if not path.is_file():
        raise OSError
    return FileResponse(
        path,
        media_type="image/vnd.djvu" if handbook else "application/pdf",
        filename=row["filename"],
    )
