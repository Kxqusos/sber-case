"""One project can have multiple technologists. Each passport has one author."""

from uuid import uuid4

import pytest
from sqlalchemy import text
from test_review import headers, reading

from app.pdf import make_sample


@pytest.fixture
def workspace(client, monkeypatch, tmp_path):
    from app import auth, worker
    from app.db import engine
    from app.http import PROJECT

    monkeypatch.setattr(auth, "mode", "password")
    monkeypatch.setitem(PROJECT, "id", uuid4().hex)
    root = f"/api/v1/projects/{PROJECT['id']}"
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    accounts = []
    with engine.begin() as db:
        for name in ("Ирина Петрова", "Павел Соколов"):
            username = "tech-" + uuid4().hex[:12]
            password = uuid4().hex
            auth.set_password(db, username, password, name)
            accounts.append({"username": username, "password": password})

    def login(index):
        client.cookies.clear()
        response = client.post("/api/v1/auth/login", json=accounts[index])
        assert response.status_code == 200
        assert response.json() == client.get("/api/v1/me").json()
        return response.json()

    owner = login(0)
    pdf = tmp_path / "drawing.pdf"
    make_sample(pdf, "TEST")
    upload = client.post(
        root + "/documents",
        files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")},
        data={"kind": "drawing"},
        headers=headers(),
    )
    assert upload.status_code == 202 and worker.run_once()
    document = upload.json()["document_id"]
    version = client.get(f"{root}/documents/{document}/versions").json()["items"][0]
    assert version["uploaded_by"] == owner["id"]
    payload = {
        "name": "Проверка",
        "drawing_version_id": version["id"],
        "execution": "00",
        "figure": "1",
    }
    key = headers()
    created = client.post(root + "/cards", json=payload, headers=key)
    assert created.status_code == 201
    return root, login, owner, created.headers["location"], payload, key


def test_project_read_access_and_user_scoped_writes(client, workspace):
    from app.db import engine
    from app.http import PROJECT

    root, login, owner, url, payload, key = workspace
    original = client.get(url)
    assert original.json()["author_id"] == owner["id"]
    assert "edit" in original.json()["available_actions"]
    other = login(1)
    assert other["id"] != owner["id"]
    assert client.get(url).json()["available_actions"] == ["history"]
    # Reusing a command key as a different user must create a separate passport.
    second = client.post(root + "/cards", json=payload, headers=key)
    assert second.status_code == 201
    second_url = second.headers["location"]
    assert second_url != url
    assert client.get(second_url).json()["author_id"] == other["id"]
    assert client.get(second_url + "/history").json()["items"][0]["actor_id"] == other["id"]
    for method, suffix, data in (
        ("PATCH", "", {"name": "Изменение"}),
        (
            "POST",
            "/extractions",
            {"document_version_id": payload["drawing_version_id"], "pages": [1]},
        ),
        ("PUT", "/process-plan", {"operations": None, "equipment_version_id": None}),
        ("POST", "/reports", {"mode": "draft"}),
        ("POST", "/process-plan/reopen", {"version": 1, "reason": "Проверка"}),
    ):
        result = client.request(
            method, url + suffix, json=data, headers=headers(original.headers["etag"])
        )
        assert result.status_code == 403
    assert login(0) == owner
    assert client.get(url).json() == original.json()
    assert client.get(second_url).json()["available_actions"] == ["history"]
    with engine.begin() as db:
        audit = (
            db.execute(
                text(
                    "SELECT user_id FROM audit_events WHERE project_id=:p AND action='createCard'"
                ),
                {"p": PROJECT["id"]},
            )
            .scalars()
            .all()
        )
    assert sorted(audit) == sorted([owner["id"], other["id"]])


def test_worker_uses_requesting_author_for_reviews_and_pdf(client, workspace, monkeypatch):
    from app import report_pdf, vision, worker
    from app.db import engine
    from app.http import PROJECT

    _, login, owner, url, payload, _ = workspace
    monkeypatch.setattr(vision, "extract", lambda *a, **kw: [reading()])
    job = client.post(
        url + "/extractions",
        headers=headers(client.get(url).headers["etag"]),
        json={"document_version_id": payload["drawing_version_id"], "pages": [1]},
    )
    assert job.status_code == 202
    login(1)
    assert client.get(url).json()["available_actions"] == ["history"]
    assert worker.run_once()
    assert client.get(job.headers["location"]).json()["status"] == "succeeded"
    login(0)
    analyzed = client.get(url)
    assert "edit" in analyzed.json()["available_actions"]
    with engine.connect() as db:
        actions = db.scalar(
            text("""SELECT snapshot->'available_actions' FROM card_versions
                    WHERE project_id=:project AND card_id=:card AND version=:version"""),
            {
                "project": PROJECT["id"],
                "card": analyzed.json()["id"],
                "version": analyzed.json()["version"],
            },
        )
    assert actions == analyzed.json()["available_actions"]
    field = next(f for f in analyzed.json()["fields"] if f["field"] == "length")
    decision = {
        "field": "length",
        "action": "confirm",
        "value": "179.6",
        "unit": "mm",
        "evidence_ids": field["proposed"]["evidence_ids"],
    }
    result = client.post(
        url + "/decisions", json={"items": [decision]}, headers=headers(analyzed.headers["etag"])
    )
    assert result.status_code == 202 and worker.run_once()
    checked = client.get(url)
    field = next(f for f in checked.json()["fields"] if f["field"] == "length")
    assert field["confirmed_by"] == owner["id"]
    authors = []
    original = report_pdf.render_draft

    def render(card, source, evidence, events):
        authors.append(source["author_name"])
        return original(card, source, evidence, events)

    monkeypatch.setattr(report_pdf, "render_draft", render)
    report = client.post(
        url + "/reports", headers=headers(checked.headers["etag"]), json={"mode": "draft"}
    )
    assert report.status_code == 202
    login(1)
    assert worker.run_once()
    assert authors == [owner["display_name"]]
    (report,) = client.get(url + "/reports").json()["items"]
    assert report["author_id"] == owner["id"]
    assert client.get(report["content_url"]).content.startswith(b"%PDF-")
    history = client.get(url + "/history").json()["items"]
    assert {event["actor_id"] for event in history} == {owner["id"], None}


@pytest.mark.parametrize("before_claim", [True, False])
def test_revoking_author_cancels_pending_job_and_discards_render(
    client, workspace, monkeypatch, before_claim
):
    from app import auth, reports, worker
    from app.db import engine, storage

    _, login, owner, url, _, _ = workspace
    result = client.post(
        url + "/reports", headers=headers(client.get(url).headers["etag"]), json={"mode": "draft"}
    )
    assert result.status_code == 202
    existing = set(storage.glob("report-*.pdf"))
    login(1)

    def revoke():
        with engine.begin() as db:
            username = db.scalar(
                text("SELECT username FROM accounts WHERE id=:id"), {"id": owner["id"]}
            )
            auth.disable(db, username)

    if before_claim:
        revoke()
        monkeypatch.setattr(
            reports, "generate", lambda *_: pytest.fail("Inactive author's job must not run")
        )
    else:
        generate = reports.generate

        def revoke_after_render(job):
            artifact = generate(job)
            revoke()
            return artifact

        monkeypatch.setattr(reports, "generate", revoke_after_render)

    assert worker.run_once()
    assert client.get(result.headers["location"]).json()["status"] == "cancelled"
    assert not client.get(url + "/reports").json()["items"]
    assert set(storage.glob("report-*.pdf")) == existing
