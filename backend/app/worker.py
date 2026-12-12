"""Claim imports and reviews in PostgreSQL, then run expensive work outside a transaction."""

import json
import logging
import time

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import drawing, retrieval, review_worker
from app.db import engine, storage
from app.pdf import InvalidDocument, render_preview

UNAVAILABLE = {
    "code": "dependency_unavailable",
    "message": "Не удалось подготовить превью. Повторите загрузку.",
    "retryable": True,
}


def claim():
    with engine.begin() as db:
        db.execute(
            text("""UPDATE jobs SET status='failed', updated_at=now(), error=:error,
            lease_until=NULL WHERE status='running' AND attempt>=3 AND lease_until<=now()"""),
            {"error": json.dumps(UNAVAILABLE)},
        )
        return (
            db.execute(
                text("""WITH candidate AS (
            SELECT project_id,id FROM jobs WHERE status='queued'
            OR (status='running' AND lease_until<=now() AND attempt<3)
            ORDER BY updated_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
        ) UPDATE jobs j SET status='running', attempt=attempt+1, updated_at=now(),
            lease_until=now()+interval '90 seconds'
          FROM candidate c WHERE j.project_id=c.project_id AND j.id=c.id
          RETURNING j.id,j.project_id,j.version_id,j.attempt""")
            )
            .mappings()
            .first()
        )


def run_once() -> bool:
    job = claim()
    if not job:
        return review_worker.run_once()
    ver = job["version_id"]
    attempt = storage / f"{ver}-{job['attempt']}.tmp"
    error = None
    try:
        try:
            pages = render_preview(storage / f"{ver}.pdf", attempt)
            layout = drawing.describe(storage / f"{ver}.pdf")
        except InvalidDocument as exc:
            error = {"code": "invalid_document", "message": str(exc), "retryable": False}
        except OSError:
            error = UNAVAILABLE
        with engine.begin() as db:
            changed = db.execute(
                text("""UPDATE jobs SET status=:status,error=:error,
                updated_at=now(),lease_until=NULL
                WHERE project_id=:project_id AND id=:id AND version_id=:version_id
                  AND status='running' AND attempt=:attempt AND lease_until>clock_timestamp()"""),
                {
                    **job,
                    "status": "failed" if error else "succeeded",
                    "error": json.dumps(error) if error else None,
                },
            )
            if changed.rowcount and not error:
                attempt.replace(storage / f"{ver}.png")
                db.execute(
                    text("""UPDATE documents SET pages=:pages, drawing_layout=:layout
                    WHERE project_id=:project_id AND version_id=:version_id"""),
                    {**job, "pages": pages, "layout": json.dumps(layout)},
                )
    finally:
        attempt.unlink(missing_ok=True)
    return True


def main():
    while True:
        try:
            if not run_once() and not retrieval.run_once():
                time.sleep(0.5)
        except (SQLAlchemyError, OSError):
            logging.getLogger(__name__).error("Worker dependency unavailable. Retrying.")
            time.sleep(3)


if __name__ == "__main__":
    main()
