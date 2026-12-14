"""Draft-only PDF artifacts. Visibility starts at atomic completion of the job."""

import hashlib
import os
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import text

from app import auth, rules, thread_groups
from app.cards import Label, get_row, require_edit
from app.db import engine, storage
from app.decisions import Input
from app.documents import get_source, version
from app.evidence import get_evidence
from app.http import Access, Limit, Problem, command, missing, paginate, utc
from app.inventory import metadata
from app.review import enqueue, history_entry

router = APIRouter(prefix="/cards/{card_id}/reports")


class ReportRequest(Input):
    mode: Literal["draft", "issued"]
    check_run_id: Label | None = None


@router.post("", operation_id="createReport", status_code=202)
def create_report(project_id: str, card_id: str, db: Access, request: Request, data: ReportRequest):
    row = get_row(db, project_id, card_id, lock=True)

    def execute():
        require_edit(row, request)
        if data.mode == "issued":
            raise Problem(
                403,
                "forbidden",
                "Для выпуска требуется утверждённый профиль предприятия. Доступен черновик.",
            )
        if data.check_run_id and data.check_run_id != row["check_run_id"]:
            raise Problem(409, "not_ready", "Указанная сверка устарела.")
        return enqueue(db, row, "report", "report_started", {})

    return command(db, request, data.model_dump(), execute)


@router.get("", operation_id="listReports")
def list_reports(
    project_id: str, card_id: str, db: Access, limit: Limit = 25, cursor: str | None = None
):
    get_row(db, project_id, card_id)
    source = """SELECT report_id AS id,updated_at,report FROM report_jobs
           WHERE project_id=:project AND card_id=:card AND status='succeeded'"""
    return paginate(
        db, source, {"project": project_id, "card": card_id}, limit, cursor, lambda x: x["report"]
    )


@router.get("/{id}/content", operation_id="downloadReport")
def download_report(project_id: str, card_id: str, id: str, db: Access):
    row = get_row(db, project_id, card_id)
    if row["sample"] and row["stage"] == "issued" and id == "demo-report":
        return FileResponse(
            storage / f"{card_id}-report.pdf",
            media_type="application/pdf",
            filename="demo-report.pdf",
        )
    report = db.scalar(
        text("""SELECT report FROM report_jobs WHERE project_id=:project
        AND card_id=:card AND report_id=:report AND status='succeeded'"""),
        {"project": project_id, "card": card_id, "report": id},
    )
    if not report:
        raise missing()
    pdf = artifact_path(report).read_bytes()
    if hashlib.sha256(pdf).hexdigest() != report["sha256"]:
        raise Problem(503, "dependency_unavailable", "Не удалось проверить сохранённый PDF.")
    return Response(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{report["filename"]}"'},
    )


def artifact_path(report):
    return storage / f"report-{report['id']}.pdf"


def report_inputs(job, report_id, created_at):
    """Render the immutable *requested* snapshot, not the later queue/status version."""
    project, card_id = job["project_id"], job["card_id"]
    params = {"project": project, "card": card_id, "version": job["version"] - 1}
    with engine.begin() as db:
        row = get_row(db, project, card_id)
        author = auth.worker_user(db, job["author_id"])
        if (
            not author
            or row["author_id"] != author["id"]
            or row["version"] != job["version"]
            or row["sample"]
        ):
            raise missing()
        card = db.scalar(
            text("""SELECT snapshot FROM card_versions WHERE project_id=:project
              AND card_id=:card AND version=:version"""),
            params,
        )
        if not card or card["author_id"] != author["id"]:
            raise missing()
        # A first export of a pre-grouping passport must match the read-only
        # projection presented on screen, without changing its past snapshot.
        card = thread_groups.materialize(db, {**card, "project_id": project})
        if not card["open_findings"]:
            card["blockers"] = [s for s in card["blockers"] if s != "open_findings"]
        if (
            any(not f["confirmed"] for f in card["fields"])
            and "unconfirmed_fields" not in card["blockers"]
        ):
            card["blockers"].append("unconfirmed_fields")
        if not card.get("tool_request"):
            card["blockers"] = [s for s in card["blockers"] if s != "tool_selection_required"]
        source = version(get_source(db, project, card["drawing_version_id"]))
        source.update(
            author_name=author["display_name"], generated_at=created_at, report_id=report_id
        )
        if card["catalog_snapshot_id"]:
            catalog = metadata(db, project, card["catalog_snapshot_id"])
            source["as_of"] = catalog["as_of"] if catalog["row_count"] else None
        # A previous export may have advanced the card version. Never substitute
        # the latest available check for the specific, immutable run referenced here.
        if card["check_run_id"] and card["ruleset_id"] == rules.RULESET_ID:
            run = db.scalar(
                text("""SELECT check_run FROM card_versions WHERE project_id=:project
                  AND card_id=:card AND version<=:version AND check_run->>'id'=:run"""),
                {**params, "run": card["check_run_id"]},
            )
            if (
                run
                and run["input_version"] == card["input_version"]
                and run["ruleset_id"] == card["ruleset_id"]
            ):
                source["ruleset"] = rules.profile()
                source["rules"] = [r for r in run["results"] if r.get("rule_code")]
        rows = db.execute(
            text("""SELECT card_id || '-' || version AS id,version,event,
              CAST(snapshot->>'updated_at' AS timestamptz) AS updated_at,
              jsonb_build_object('author_id',snapshot->'author_id') AS snapshot
              FROM card_versions WHERE project_id=:project AND card_id=:card
              AND version<=:version ORDER BY version DESC"""),
            params,
        ).mappings()
        events = [history_entry(e) for e in rows]
        links = set()
        for result in source.get("rules", []):
            links.update(result["evidence_ids"])
        for field in card["fields"]:
            for item in (field, field.get("accepted"), field.get("proposed")):
                links.update((item or {}).get("evidence_ids", []))
        for item in card["findings"] + events:
            links.update(item["evidence_ids"])
        if request := card["tool_request"]:
            links.add(request["evidence_id"])
        if tool := card["selected_tool"]:
            links.add("stock-" + tool["selection"]["row_id"].removeprefix("r"))
        evidence = {key: get_evidence(project, key, db) for key in links}
    return card, source, evidence, events


def generate(job):
    from app.report_pdf import render_draft

    report_id = uuid4().hex
    created_at = utc(datetime.now(UTC))
    card, source, evidence, events = report_inputs(job, report_id, created_at)
    pdf = render_draft(card, source, evidence, events)
    if not pdf.startswith(b"%PDF-") or not pdf.rstrip().endswith(b"%%EOF"):
        raise ValueError("Invalid draft document")
    report = {
        "id": report_id,
        "mode": "draft",
        "card_id": card["id"],
        "revision": card["revision"],
        "input_version": card["input_version"],
        "check_run_id": card["check_run_id"],
        "template_version": "draft-v2",
        "author_id": card["author_id"],
        "created_at": created_at,
        "sha256": hashlib.sha256(pdf).hexdigest(),
        "filename": f"draft-{report_id}.pdf",
        "content_url": f"/api/v1/projects/{job['project_id']}/cards/{card['id']}/reports/{report_id}/content",
    }
    path = artifact_path(report)
    with path.open("xb") as target:
        try:
            target.write(pdf)
            target.flush()
            os.fsync(target.fileno())
        except OSError:
            path.unlink(missing_ok=True)
            raise
    return report
