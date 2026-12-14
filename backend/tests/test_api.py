"""HTTP, PostgreSQL and worker integration for UI-01 and UI-02."""

from uuid import uuid4

import pytest
from sqlalchemy import text

from app.pdf import make_sample

LOGIN = "/api/v1/demo/session"
PROJECT = "/api/v1/projects/demo"
CARDS = f"{PROJECT}/cards"
DOCS = f"{PROJECT}/documents"


def key():
    return {"Idempotency-Key": str(uuid4())}


@pytest.fixture
def signed_in(client):
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post(LOGIN).status_code == 200
    return client


@pytest.fixture
def drawing(tmp_path):
    path = tmp_path / "drawing.pdf"
    make_sample(path, "PR-024")
    return path.read_bytes()


def upload(client, payload, headers=None, mime="application/pdf"):
    return client.post(
        DOCS,
        headers=headers or key(),
        files={"file": ("drawing.pdf", payload, mime)},
        data={"kind": "drawing"},
    )


@pytest.fixture
def draft(signed_in, drawing):
    from app.worker import run_once

    response = upload(signed_in, drawing)
    assert response.status_code == 202
    assert run_once()
    assert signed_in.get(response.headers["location"]).json()["status"] == "succeeded"
    return {
        "name": "Вал 1",
        "execution": "00",
        "figure": "1",
        "drawing_version_id": response.json()["document_version_id"],
    }


def test_session_and_project_boundary(client):
    assert client.get("/health/live").status_code == client.get("/health/ready").status_code == 200
    assert client.get(CARDS).status_code == 401
    assert client.post(LOGIN).status_code == 403
    assert client.post(LOGIN, headers={"Origin": "https://other.invalid"}).status_code == 403
    login = client.post(LOGIN, headers={"Origin": "http://localhost:3000"})
    assert login.status_code == 200
    assert "httponly" in login.headers["set-cookie"].lower()
    assert client.get("/api/v1/me").json() == login.json()
    assert client.get("/api/v1/projects").json()["items"] == [client.get(PROJECT).json()]
    assert client.get("/api/v1/projects/other/cards").status_code == 404
    assert client.post(CARDS, headers=key(), json={}).status_code == 403


def test_invalid_card_does_not_echo_user_data(signed_in):
    marker = "sensitive-document-name"
    response = signed_in.post(CARDS, headers=key(), json={"name": marker, "stage": "issued"})
    assert response.status_code == 422
    assert marker not in response.text
    assert response.json()["error"]["request_id"] == response.headers["x-request-id"]
    assert "no-store" in response.headers["cache-control"]


def test_import_replay_and_visibility(signed_in, drawing):
    """AT-18, AT-28. A retry yields one job. PDF and PNG require a current session."""
    from app.worker import run_once

    headers = key()
    response = upload(signed_in, drawing, headers)
    assert response.status_code == 202
    job_url = response.headers["location"]
    version_id = response.json()["document_version_id"]
    base = f"{PROJECT}/document-versions/{version_id}"
    assert signed_in.get(job_url).json()["status"] == "queued"
    assert signed_in.get(f"{base}/content").status_code == 409
    assert run_once()
    job = signed_in.get(job_url).json()
    assert job["status"] == "succeeded" and job["attempt"] == 1
    assert job["result"]["pages"] == 1 and job["result"]["document_version_id"] == version_id
    repeated = upload(signed_in, drawing, headers)
    assert repeated.status_code == 202 and repeated.json() == response.json()
    assert repeated.headers["location"] == job_url
    assert upload(signed_in, drawing + b"\n", headers).status_code == 409
    assert not run_once()
    doc = signed_in.get(DOCS).json()["items"][0]
    assert doc["current_version_id"] == version_id
    assert doc["latest_version"]["size_bytes"] == len(drawing)
    assert signed_in.get(f"{base}/content").content == drawing
    preview = signed_in.get(f"{base}/preview")
    assert preview.headers["x-page-count"] == "1"
    assert preview.content.startswith(b"\x89PNG")
    assert "no-store" in preview.headers["cache-control"]
    signed_in.cookies.clear()
    assert signed_in.get(f"{base}/preview").status_code == 401
    assert signed_in.get(f"{base}/content").status_code == 401


def test_rejected_drawing_never_becomes_public(signed_in, drawing):
    from app.worker import run_once

    assert upload(signed_in, drawing, mime="text/plain").status_code == 415
    assert upload(signed_in, b"wrong signature").status_code == 415
    response = upload(signed_in, b"%PDF-1.6\ninvalid\n%%EOF")
    assert response.status_code == 202 and run_once()
    job = signed_in.get(response.headers["location"]).json()
    assert job["status"] == "failed" and job["error"]["code"] == "invalid_document"
    base = f"{PROJECT}/document-versions/{response.json()['document_version_id']}"
    assert signed_in.get(f"{base}/content").status_code == 409
    assert signed_in.get(f"{base}/preview").status_code == 409


def test_create_and_update_replay_before_version_check(signed_in, draft):
    """AT-18 and AT-19. Distinguish exact retries from competing changes."""
    assert signed_in.post(CARDS, json=draft).status_code == 400
    headers = key()
    created = signed_in.post(CARDS, headers=headers, json=draft)
    assert created.status_code == 201 and created.json()["stage"] == "draft"
    again = signed_in.post(CARDS, headers=headers, json=draft)
    assert again.status_code == 201 and again.json() == created.json()
    conflict = signed_in.post(CARDS, headers=headers, json={**draft, "name": "Вал 2"})
    assert (
        conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_conflict"
    )

    card = created.headers["location"]
    original = signed_in.get(card)
    assert original.json()["execution"] == "00"
    assert original.headers["etag"] == created.headers["etag"]
    changes = {"execution": "01", "figure": "2"}
    assert signed_in.patch(card, headers=key(), json=changes).status_code == 428
    update = {**key(), "If-Match": original.headers["etag"]}
    saved = signed_in.patch(card, headers=update, json=changes)
    assert saved.status_code == 200 and saved.headers["etag"] != original.headers["etag"]
    replay = signed_in.patch(card, headers=update, json=changes)
    assert replay.status_code == 200 and replay.json() == saved.json()
    stale = signed_in.patch(card, headers={**update, **key()}, json={"name": "Вал 2"})
    assert stale.status_code == 412
    detail = signed_in.get(card).json()
    assert detail["name"] == draft["name"] and detail["execution"] == "01"
    assert detail["version"] == detail["input_version"] == 2
    renamed = signed_in.patch(
        card, headers={**key(), "If-Match": saved.headers["etag"]}, json={"name": "Вал 2"}
    )
    assert renamed.status_code == 200
    assert renamed.json()["version"] == 3 and renamed.json()["input_version"] == 2
    before = signed_in.get(f"{card}/versions/1").json()
    assert before == {**original.json(), "available_actions": []}
    assert signed_in.get(f"{card}/versions/4").status_code == 404


def test_filtered_registry_cursor(signed_in, draft):
    """AT-01. Filter before taking a page, then continue with the same filters."""
    for name in ("Корпус 1", "Корпус 2", "Вал 3"):
        assert signed_in.post(CARDS, headers=key(), json={**draft, "name": name}).status_code == 201
    params = {"q": "Корпус", "stage": "draft", "author_id": "anna", "limit": 1}
    first = signed_in.get(CARDS, params=params).json()
    assert [row["name"] for row in first["items"]] == ["Корпус 2"]
    assert first["next_cursor"]
    continuation = {**params, "cursor": first["next_cursor"]}
    second = signed_in.get(CARDS, params=continuation).json()
    assert [row["name"] for row in second["items"]] == ["Корпус 1"]
    assert second["next_cursor"] is None
    assert signed_in.get(CARDS, params={**continuation, "q": "Вал"}).status_code == 400
    assert not signed_in.get(CARDS, params={**params, "stage": "issued"}).json()["items"]


def test_expired_import_cannot_replace_newer_attempt(signed_in, drawing, monkeypatch):
    """AT-27. Resume the first renderer only after a replacement has finished."""
    from app import worker

    response = upload(signed_in, drawing)
    job_id = response.json()["job_id"]
    original = worker.render_preview

    def stale_render(path, output):
        with worker.engine.begin() as conn:
            conn.execute(text("UPDATE jobs SET lease_until=now() WHERE id=:id"), {"id": job_id})
        monkeypatch.setattr(worker, "render_preview", original)
        assert worker.run_once()
        output.write_bytes(b"stale")
        return 2

    monkeypatch.setattr(worker, "render_preview", stale_render)
    assert worker.run_once()
    result = signed_in.get(response.headers["location"]).json()
    assert result["attempt"] == 2 and result["result"]["pages"] == 1
    base = f"{PROJECT}/document-versions/{response.json()['document_version_id']}"
    assert signed_in.get(f"{base}/preview").content.startswith(b"\x89PNG")


def test_demo_registry_is_idempotent_and_read_only(signed_in, monkeypatch):
    from app import db
    from app.demo import seed

    monkeypatch.setattr(db, "demo_seed", True)
    seed()
    seed()
    samples = signed_in.get(CARDS, params={"q": "ПР-02", "stage": "issued"}).json()["items"]
    assert [sample["id"] for sample in samples] == ["demo-021"]
    sample = signed_in.get(f"{CARDS}/demo-021").json()
    assert signed_in.get(sample["content_url"]).content.startswith(b"%PDF-")
    draft = signed_in.get(f"{CARDS}/demo-022")
    assert not draft.json()["available_actions"]
    edit = signed_in.patch(
        f"{CARDS}/demo-022",
        headers={**key(), "If-Match": draft.headers["etag"]},
        json={"name": "Изменённый образец"},
    )
    assert edit.status_code == 409


def test_training_draft_preserves_unconfirmed_inputs(signed_in, draft):
    """FR-04. Preserve locale, units and unknown values across draft edits."""
    fields = [
        {"field": "length", "raw_value": "199,6", "unit": "mm"},
        {"field": "contact_patch", "raw_value": None, "unit": "%"},
        {"field": "material", "raw_value": "38Х2МЮА", "unit": None},
    ]
    created = signed_in.post(
        CARDS, headers=key(), json={**draft, "catalog_snapshot_id": "s15", "fields": fields}
    )
    assert created.status_code == 201
    url = created.headers["location"]
    current = signed_in.get(url)
    assert current.json()["fields"] == [{**field, "confirmed": False} for field in fields]
    amended = signed_in.patch(
        url,
        headers={**key(), "If-Match": current.headers["etag"]},
        json={"figure": "2", "execution": "01"},
    )
    assert amended.json()["fields"] == current.json()["fields"]
    assert amended.json()["catalog_snapshot_id"] == "s15"
