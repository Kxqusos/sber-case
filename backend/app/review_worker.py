"""Card jobs. Never hold a PostgreSQL connection while calling the model or rendering a PDF."""

import json
from copy import deepcopy

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import auth, inspection, reports, thread_groups, vision
from app.cards import get_row, save_version
from app.db import engine, storage
from app.decisions import ensure_fields
from app.http import Problem

MESSAGES = {
    "model_unavailable": "Локальная модель недоступна. Продолжите вручную или повторите позже.",
    "invalid_evidence": "Не удалось надёжно прочитать данные. Уточните область или введите значение вручную.",
    "model_timeout": "Истекло время ожидания модели. Повторите запрос или проверьте вручную.",
    "dependency_unavailable": "Не удалось завершить задание. Повторите запрос.",
    "report_failed": "Не удалось подготовить черновик. Повторите запрос.",
}


def running_state(db, job, status):
    db.execute(
        text("""UPDATE cards SET latest_job=jsonb_set(latest_job, '{status}', to_jsonb(CAST(:state AS text)))
         WHERE project_id=:project_id AND id=:card_id AND latest_job->>'id'=:id"""),
        {**job, "state": status},
    )


def claim(*, draft=False):
    # Lock the card first, just like commands that can cancel an active job.
    table = "report_jobs" if draft else "review_jobs"
    with engine.begin() as db:
        item = (
            db.execute(
                text(f"""SELECT j.*, c.execution, c.figure, c.author_id AS owner_id,
                    v.event->>'actor_id' AS author_id FROM {table} j JOIN cards c
           ON c.id=j.card_id AND c.project_id=j.project_id
           JOIN card_versions v ON v.project_id=j.project_id
              AND v.card_id=j.card_id AND v.version=j.version
           WHERE j.status='queued' OR (j.status='running' AND j.lease_until<=now())
              OR (j.status='retry_wait' AND j.next_attempt_at<=now())
           ORDER BY j.updated_at,j.id LIMIT 1 FOR UPDATE OF c SKIP LOCKED""")
            )
            .mappings()
            .first()
        )
        if not item:
            return None
        current = (
            db.execute(
                text(f"""UPDATE {table} SET status='running',updated_at=clock_timestamp(),
            attempt=attempt+1,lease_until=clock_timestamp()+interval '180 seconds',
            next_attempt_at=NULL,error=NULL
            WHERE project_id=:project_id AND id=:id AND (status='queued'
            OR (status='running' AND lease_until<=now())
            OR (status='retry_wait' AND next_attempt_at<=now()))
            RETURNING *"""),
                item,
            )
            .mappings()
            .first()
        )
        if not current:
            return None
        job = {**item, **current}
        # A retry must still belong to the actor who requested this exact version.
        job["authorized"] = job["author_id"] == job["owner_id"] and bool(
            auth.worker_user(db, job["author_id"])
        )
        running_state(db, job, "running")
        return job


def complete_card(db, row, job, error, readings, report, surfaces):
    kind = job["kind"]
    status = "failed" if error else "succeeded"
    changes = {"latest_job": {"id": job["id"], "type": kind, "status": status}}
    run = None
    meta = {"job_id": job["id"]}
    result = {"card_id": row["id"], "version": row["version"] + 1}
    if kind == "report":
        if report:
            result.update(report_id=report["id"], content_url=report["content_url"])
            meta["report_id"] = report["id"]
    else:
        changes.update(
            stage="review", fields=ensure_fields(row), findings=deepcopy(row["findings"])
        )
        if not error:
            if kind == "extract":
                if readings or not surfaces:
                    changes.update(inspection.merge(db, row, job["regions"], readings))
                if surfaces is not None:
                    changes["surface_marks"] = inspection.link_surfaces(
                        db, row, job["regions"], surfaces
                    )
                grouped = thread_groups.materialize(db, {**row, **changes})
                changes.update(fields=grouped["fields"], findings=grouped["findings"])
            run = inspection.check(row, changes["fields"], changes["findings"], db=db)
            changes["check_run_id"] = run["id"]
            result["check_run_id"] = run["id"]
        links = [
            i
            for f in changes["fields"]
            for i in ((f.get("accepted") if f["confirmed"] else f.get("proposed")) or {}).get(
                "evidence_ids", []
            )
        ]
        links.extend(mark["evidence_id"] for mark in changes.get("surface_marks", []))
        meta["evidence_ids"] = list(dict.fromkeys(links))
    event = "extraction" if kind == "extract" else kind
    save_version(
        db,
        row,
        changes,
        event + ("_failed" if error else "_completed"),
        system=True,
        event=meta,
        check_run=run,
    )
    return status, result if not error else None


def publish(job, readings=None, code=None, report=None, *, surfaces=None):
    """Only the live attempt may publish evidence, job status and a new card version."""
    draft = job["kind"] == "report"
    table = "report_jobs" if draft else "review_jobs"
    with engine.begin() as db:
        row = get_row(db, job["project_id"], job["card_id"], lock=True)
        if not db.scalar(
            text(f"""SELECT 1 FROM {table} WHERE project_id=:project_id AND id=:id
              AND status='running' AND attempt=:attempt AND lease_until>clock_timestamp() FOR UPDATE"""),
            job,
        ):
            return False
        if (
            not job["authorized"]
            or row["author_id"] != job["author_id"]
            or not auth.worker_user(db, job["author_id"])
            or row["version"] != job["version"]
            or row["input_version"] != job["input_version"]
            or row["drawing_version_id"] != job["document_version_id"]
            or (row["latest_job"] or {}).get("id") != job["id"]
        ):
            db.execute(
                text(f"""UPDATE {table} SET status='cancelled',lease_until=NULL,updated_at=clock_timestamp()
               WHERE project_id=:project_id AND id=:id"""),
                job,
            )
            running_state(db, job, "cancelled")
            return False
        retryable = code in ("model_unavailable", "model_timeout", "dependency_unavailable")
        error = {"code": code, "message": MESSAGES[code], "retryable": retryable} if code else None
        if retryable and job["attempt"] < 2:
            db.execute(
                text(f"""UPDATE {table} SET status='retry_wait',error=:error,
                next_attempt_at=clock_timestamp()+(1+random())*interval '1 second',
                lease_until=NULL,updated_at=clock_timestamp() WHERE project_id=:project_id AND id=:id"""),
                {**job, "error": json.dumps(error)},
            )
            running_state(db, job, "retry_wait")
            return False
        status, result = complete_card(db, row, job, error, readings, report, surfaces)
        artifact = ",report_id=:report_key,report=:metadata" if draft else ""
        final = db.execute(
            text(f"""UPDATE {table} SET status=:state,error=:failure,result=:output,
            updated_at=clock_timestamp(),lease_until=NULL {artifact} WHERE project_id=:project_id AND id=:id
            AND status='running' AND attempt=:attempt AND lease_until>clock_timestamp()"""),
            {
                **job,
                "state": status,
                "failure": json.dumps(error) if error else None,
                "report_key": report["id"] if report else None,
                "metadata": json.dumps(report) if report else None,
                "output": json.dumps(result) if result else None,
            },
        )
        if not final.rowcount:
            db.rollback()
            return False
        return True


def run_once():
    job = claim() or claim(draft=True)
    if not job:
        return False
    if job["attempt"] > 2 or not job["authorized"]:
        publish(job, code="dependency_unavailable")
        return True
    if job["kind"] == "report":
        try:
            report = reports.generate(job)
        except SQLAlchemyError:
            raise
        except Exception:  # noqa: BLE001
            # PDF libraries may include user text in exceptions. Only expose a stable code.
            publish(job, code="report_failed")
            return True
        if not publish(job, report=report):
            reports.artifact_path(report).unlink(missing_ok=True)
        return True
    try:
        readings = None
        surfaces = None
        if job["kind"] == "extract":
            # A manual crop cannot clear or add whole-sheet geometry.
            if all(not area.get("id") for area in job["regions"]):
                surfaces = []
            readings = vision.extract(
                storage / f"{job['document_version_id']}.pdf",
                execution=job["execution"],
                figure=job["figure"],
                regions=job["regions"],
                surfaces=surfaces,
            )
        publish(job, readings, surfaces=surfaces)
    except vision.VisionError as exc:
        publish(job, code=exc.code if exc.code in MESSAGES else "invalid_evidence")
    except (ValueError, TypeError, KeyError, Problem):
        publish(job, code="invalid_evidence")
    except OSError:
        publish(job, code="dependency_unavailable")
    return True
