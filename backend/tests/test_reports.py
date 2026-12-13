"""Draft artifacts use a frozen card version and never promote it to issued."""

import hashlib
from uuid import uuid4

import pytest

from app.pdf import make_sample

PROJECT = "/api/v1/projects/demo"


def key(tag=None):
    return {"Idempotency-Key": str(uuid4()), **({"If-Match": tag} if tag else {})}


@pytest.fixture
def drawing_card(client, tmp_path):
    from app.worker import run_once

    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200
    path = tmp_path / "draft.pdf"
    make_sample(path, "DRAFT")
    source = client.post(
        PROJECT + "/documents",
        files={"file": ("test.pdf", path.read_bytes(), "application/pdf")},
        data={"kind": "drawing"},
        headers=key(),
    )
    assert source.status_code == 202 and run_once()
    drawing = source.json()["document_version_id"]
    response = client.post(
        PROJECT + "/cards",
        headers=key(),
        json={
            "name": "Деталь <A&B>",
            "execution": "00",
            "figure": "1",
            "drawing_version_id": drawing,
            "fields": [{"field": "length", "raw_value": "199,6", "unit": "mm"}],
        },
    )
    assert response.status_code == 201
    return response.headers["location"]


def test_private_immutable_draft(client, drawing_card, monkeypatch):
    from app import vision, worker
    from app.db import storage

    card = drawing_card
    original = client.get(card)
    doc = original.json()["drawing_version_id"]
    monkeypatch.setattr(
        vision,
        "extract",
        lambda *a, **kw: [
            {
                "field": "length",
                "value": "179.6",
                "unit": "mm",
                "model_version": "test",
                "lower": "-0.2",
                "raw_text": "179,6−0,2",
                "page": 1,
                "bbox": [0.1, 0.2, 0.3, 0.4],
            }
        ],
    )
    assert (
        client.post(
            card + "/extractions",
            json={"document_version_id": doc, "pages": [1]},
            headers=key(original.headers["etag"]),
        ).status_code
        == 202
    )
    assert worker.run_once()
    before = client.get(card)
    assert (
        before.json()["open_findings"] == 1 and "export_draft" in before.json()["available_actions"]
    )
    report_url = card + "/reports"
    assert client.get(report_url).json()["items"] == []
    request = {"mode": "draft"}
    tag = before.headers["etag"]
    assert client.post(report_url, json=request, headers=key()).status_code == 428
    assert client.post(report_url, json=request, headers=key('"stale"')).status_code == 412
    issued = {"mode": "issued", "check_run_id": before.json()["check_run_id"]}
    assert client.post(report_url, json=issued, headers=key(tag)).status_code == 403
    command = key(tag)
    response = client.post(report_url, json=request, headers=command)
    assert response.status_code == 202
    location = response.headers["location"]
    pending = client.get(card)
    assert pending.json()["latest_job"] == {
        "id": response.json()["job_id"],
        "type": "report",
        "status": "queued",
    }
    assert client.get(report_url).json()["items"] == []
    busy = client.post(report_url, json=request, headers=key(pending.headers["etag"]))
    assert busy.status_code == 409
    assert worker.run_once()
    job = client.get(location).json()
    assert job["status"] == "succeeded" and job["type"] == "report", job
    assert client.post(report_url, json=request, headers=command).json() == response.json()
    assert not worker.run_once()
    after = client.get(card)
    for k in (
        "input_version",
        "fields",
        "findings",
        "check_run_id",
        "blockers",
        "stage",
        "open_findings",
    ):
        assert after.json()[k] == before.json()[k]
    (report,) = client.get(report_url).json()["items"]
    assert report["id"] == job["result"]["report_id"] and report["mode"] == "draft"
    assert report["input_version"] == before.json()["input_version"]
    assert client.get(card + "/history").json()["items"][0]["report_id"] == report["id"]
    url = report["content_url"]
    content = client.get(url)
    assert content.content.startswith(b"%PDF-") and content.content.rstrip().endswith(b"%%EOF")
    assert hashlib.sha256(content.content).hexdigest() == report["sha256"]
    assert content.headers["content-type"] == "application/pdf"
    assert "attachment" in content.headers["content-disposition"]
    assert "no-store" in content.headers["cache-control"]
    assert (
        client.patch(
            card, headers=key(after.headers["etag"]), json={"name": "Другая деталь"}
        ).status_code
        == 200
    )
    assert client.get(url).content == content.content
    assert client.get(url.replace("/demo/", "/other/")).status_code == 404
    (storage / ("report-" + report["id"] + ".pdf")).write_bytes(b"broken")
    assert client.get(url).status_code == 503
    client.cookies.clear()
    assert client.get(url).status_code == 401


def test_report_failure_remains_private(client, drawing_card, monkeypatch):
    from app import reports, worker
    from app.db import storage

    def fail(job):
        raise RuntimeError("sensitive PDF name")

    monkeypatch.setattr(reports, "generate", fail)
    card = drawing_card
    existed = set(storage.glob("report-*.pdf"))
    response = client.post(
        card + "/reports", headers=key(client.get(card).headers["etag"]), json={"mode": "draft"}
    )
    assert response.status_code == 202 and worker.run_once()
    job = client.get(response.headers["location"])
    assert job.json()["status"] == "failed" and job.json()["error"]["code"] == "report_failed"
    assert "sensitive PDF name" not in job.text
    assert client.get(card).json()["stage"] == "draft"
    assert client.get(card + "/reports").json()["items"] == []
    assert set(storage.glob("report-*.pdf")) == existed


def test_stale_report_never_becomes_visible(client, drawing_card, monkeypatch):
    from sqlalchemy import text

    from app import reports, worker
    from app.db import engine, storage

    original = reports.generate
    artifacts = set(storage.glob("report-*.pdf"))

    def lose_lease(job):
        rendered = original(job)
        with engine.begin() as db:
            db.execute(
                text("UPDATE report_jobs SET lease_until=now() WHERE id=:id"), {"id": job["id"]}
            )
        return rendered

    monkeypatch.setattr(reports, "generate", lose_lease)
    tag = client.get(drawing_card).headers["etag"]
    event = client.post(drawing_card + "/reports", headers=key(tag), json={"mode": "draft"})
    assert event.status_code == 202 and worker.run_once()
    assert client.get(drawing_card + "/reports").json()["items"] == []
    assert set(storage.glob("report-*.pdf")) == artifacts
    monkeypatch.setattr(reports, "generate", original)
    assert worker.run_once()
    ready = client.get(event.headers["location"]).json()
    assert ready["status"] == "succeeded" and ready["attempt"] == 2
    assert len(client.get(drawing_card + "/reports").json()["items"]) == 1
    assert len(set(storage.glob("report-*.pdf")) - artifacts) == 1


def test_upgrade_preserves_early_cards(api, postgres, monkeypatch):
    """Use a separate schema to simulate an already-populated installation."""
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine
    from sqlalchemy.schema import CreateSchema, DropSchema

    from app import db

    schema = f"upgrade_{uuid4().hex}"
    admin = create_engine(postgres)
    with admin.begin() as connection:
        connection.execute(CreateSchema(schema))
    engine = create_engine(postgres.update_query_dict({"options": f"-csearch_path={schema}"}))
    try:
        monkeypatch.setattr(db, "engine", engine)
        config = Config(Path(__file__).parents[1] / "alembic.ini")
        command.upgrade(config, "0001")
        with engine.begin() as conn:
            assert conn.exec_driver_sql("SELECT current_schema()").scalar_one() == schema
            conn.exec_driver_sql("""
                INSERT INTO documents(project_id,id,version_id,filename,sha256,size_bytes,pages,uploaded_by)
                VALUES ('demo','doc','v1','fixture.pdf',repeat('0',64),1,1,'anna');
                INSERT INTO jobs(project_id,id,version_id,status,attempt) VALUES ('demo','job','v1','succeeded',1);
                INSERT INTO cards(project_id,id,series_id,stage,name,execution,figure,author_id,drawing_version_id,sample)
                VALUES ('demo','c1','pr-021','issued','Пример','00','1','anna','v1',TRUE);
                INSERT INTO card_versions(project_id,card_id,version,snapshot)
                VALUES ('demo','c1',1,'{"stage":"issued","version":1}');
            """)
        command.upgrade(config, "head")
        with engine.begin() as conn:
            assert (
                conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
                == ScriptDirectory.from_config(config).get_current_head()
            )
            assert conn.exec_driver_sql(
                "SELECT stage,version,sample,latest_job,findings,batch_size FROM cards"
            ).one() == ("issued", 1, True, None, [], None)
            assert conn.exec_driver_sql("SELECT snapshot FROM card_versions").scalar_one() == {
                "stage": "issued",
                "version": 1,
            }
            assert conn.exec_driver_sql("SELECT id,status,attempt FROM jobs").one() == (
                "job",
                "succeeded",
                1,
            )
            assert conn.exec_driver_sql("SELECT count(*) FROM review_jobs").scalar_one() == 0
            assert conn.exec_driver_sql("SELECT count(*) FROM report_jobs").scalar_one() == 0
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()
