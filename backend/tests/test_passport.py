"""Transactional passport creation, retries, and independent planning context."""

from uuid import uuid4

import pytest
from sqlalchemy import text
from test_inventory import AS_OF, key, workbook
from test_search import document


@pytest.fixture
def passport(client, monkeypatch):
    from app.http import PROJECT

    project, drawing = uuid4().hex, uuid4().hex
    monkeypatch.setitem(PROJECT, "id", project)
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200
    document(drawing, project)
    return f"/api/v1/projects/{project}/cards", {
        "name": "Вал",
        "drawing_version_id": drawing,
        "execution": "03",
        "figure": "2",
    }


def test_standalone_pdf_does_not_invent_an_incomplete_order(client, passport, monkeypatch):
    from app import vision, worker

    cards, draft = passport
    proposal = {
        "field": "contact_patch",
        "value": "80",
        "unit": "%",
        "source": "import",
        "raw_text": "5. Пятно контакта 80%.",
        "page": 1,
        "bbox": [0.2, 0.3, 0.3, 0.1],
    }
    monkeypatch.setattr(vision, "extract", lambda *a, **kw: [proposal])
    response = client.post(cards, headers=key(), json={**draft, "start_analysis": True})
    assert response.status_code == 201 and worker.run_once()
    result = client.get(response.headers["location"]).json()
    assert result["latest_job"]["status"] == "succeeded"
    assert not result["findings"]
    field = next(f for f in result["fields"] if f["field"] == "contact_patch")
    assert field["proposed"]["value"] == "80" and not field["confirmed"]


def test_start_once_and_edit_batch_without_changing_review_or_tool(client, passport, monkeypatch):
    from app import vision, worker
    from app.db import engine
    from app.inventory import import_snapshot

    cards, draft = passport
    with engine.begin() as db:
        import_snapshot(db, workbook(), AS_OF)
    data = dict(draft, start_analysis=True, batch_size=25, catalog_snapshot_id="s15")
    headers = key()
    created = client.post(cards, headers=headers, json=data)
    assert created.status_code == 201
    url = created.headers["location"]
    assert url == f"{cards}/{created.json()['id']}"
    queued = client.get(url)
    assert queued.headers["etag"] == created.headers["etag"]
    assert created.json() == {k: queued.json()[k] for k in created.json()}
    assert (queued.json()["stage"], queued.json()["version"], queued.json()["input_version"]) == (
        "processing",
        2,
        1,
    )
    job = queued.json()["latest_job"]
    assert job["type"] == "extract" and job["status"] == "queued"
    assert client.get(url + "/versions/1").json()["stage"] == "draft"
    assert client.get(url + "/versions/2").json()["batch_size"] == 25
    assert client.post(cards, headers=headers, json=data).json() == created.json()
    for change in ({"batch_size": 30}, {"start_analysis": False}):
        assert client.post(cards, headers=headers, json=data | change).status_code == 409
    assert (
        client.patch(url, headers=key(queued.headers["etag"]), json={"batch_size": 15}).status_code
        == 409
    )

    def extract(path, *, execution, figure, regions, surfaces):
        assert surfaces == []
        assert path.stem == draft["drawing_version_id"]
        assert (execution, figure) == ("03", "2")
        assert regions == [{"page": 1, "bbox": [0, 0, 1, 1]}]
        return [
            {
                "field": "thread",
                "value": "M5-6H",
                "unit": None,
                "page": 1,
                "bbox": [0.2, 0.2, 0.4, 0.1],
                "model_version": "test",
            }
        ]

    monkeypatch.setattr(vision, "extract", extract)
    assert worker.run_once()
    reviewed = client.get(url)
    assert reviewed.json()["stage"] == "review" and reviewed.json()["version"] == 3
    assert reviewed.json()["batch_size"] == 25
    assert client.post(cards, headers=headers, json=data).json() == created.json()
    assert client.get(url).json() == reviewed.json() and not worker.run_once()
    thread = next(f for f in reviewed.json()["fields"] if f["field"] == "thread")
    evidence = thread["proposed"]["evidence_ids"]
    assert not thread["confirmed"]
    decision = {"field": "thread", "value": "M5-6H", "action": "confirm", "evidence_ids": evidence}
    assert (
        client.post(
            url + "/decisions", headers=key(reviewed.headers["etag"]), json={"items": [decision]}
        ).status_code
        == 202
    )
    assert worker.run_once()
    choice = {
        "confirmed": True,
        "quantity": "2",
        "unit": "pcs",
        "row_id": "r11",
        "evidence_id": evidence[0],
        "catalog_snapshot_id": "s15",
    }
    assert (
        client.put(
            url + "/tool-selection", headers=key(client.get(url).headers["etag"]), json=choice
        ).status_code
        == 202
    )
    assert worker.run_once()
    original = client.get(url)
    before = original.json()
    assert before["check_run_id"] and before["selected_tool"]["selection"] == choice
    update = key(original.headers["etag"])
    changed = client.patch(url, headers=update, json={"batch_size": 1_000_000})
    assert changed.status_code == 200 and changed.headers["etag"] != original.headers["etag"]
    assert changed.json()["batch_size"] == 1_000_000
    assert changed.json()["version"] == before["version"] + 1
    assert (
        client.patch(url, headers=update, json={"batch_size": 1_000_000}).json() == changed.json()
    )
    assert (
        client.patch(url, headers=key(original.headers["etag"]), json={"batch_size": 1}).status_code
        == 412
    )
    clear = client.patch(url, headers=key(changed.headers["etag"]), json={"batch_size": None})
    assert clear.status_code == 200 and clear.json()["batch_size"] is None
    for field in (
        "input_version",
        "fields",
        "check_run_id",
        "blockers",
        "tool_request",
        "selected_tool",
    ):
        assert changed.json()[field] == clear.json()[field] == before[field]
    assert client.get(f"{url}/versions/{before['version']}").json()["batch_size"] == 25
    assert not worker.run_once()


def test_enqueue_failure_rolls_back_creation_and_key(client, passport, monkeypatch):
    from app import review
    from app.http import Problem

    cards, draft = passport
    data = {**draft, "start_analysis": True}
    headers = key()
    enqueue = review.enqueue

    def fail(*args, **kwargs):
        enqueue(*args, **kwargs)
        raise Problem(503, "dependency_unavailable", "Ошибка постановки в очередь.")

    with monkeypatch.context() as patch:
        patch.setattr(review, "enqueue", fail)
        assert client.post(cards, headers=headers, json=data).status_code == 503
    assert not client.get(cards).json()["items"]
    response = client.post(cards, headers=headers, json=data)
    assert response.status_code == 201
    # Cancel the synthetic job before the next test can claim it.
    assert (
        client.post(
            response.headers["location"] + "/manual-review", headers=key(response.headers["etag"])
        ).status_code
        == 200
    )


def test_legacy_replay_and_strict_inputs(client, passport):
    from app.db import engine
    from app.http import fingerprint

    cards, draft = passport
    headers = key()
    created = client.post(cards, headers=headers, json=draft)
    assert created.status_code == 201 and created.json()["stage"] == "draft"
    # Clients of the earlier API expect to replay these canonical payloads after an upgrade.
    legacy = dict(
        draft,
        catalog_snapshot_id=None,
        fields=[],
        ruleset_id=None,
        assignee_id=None,
        tool_request=None,
    )
    with engine.connect() as db:
        assert db.scalar(
            text("SELECT fingerprint FROM commands WHERE body->>'id'=:id"),
            {"id": created.json()["id"]},
        ) == fingerprint([legacy, None])
    defaults = dict(draft, start_analysis=False, batch_size=None)
    assert client.post(cards, headers=headers, json=defaults).json() == created.json()
    url = created.headers["location"]
    for invalid in ("true", 0, 1, None):
        assert (
            client.post(cards, headers=key(), json=dict(draft, start_analysis=invalid)).status_code
            == 422
        )
    for size in (0, -1, 1_000_001, True, 2.0, "2"):
        assert (
            client.post(cards, headers=key(), json=dict(draft, batch_size=size)).status_code == 422
        )
        assert (
            client.patch(
                url, headers=key(created.headers["etag"]), json={"batch_size": size}
            ).status_code
            == 422
        )
    assert client.get(url).json()["batch_size"] is None
    assert client.get(url).json()["sample"] is False
    assert client.get(cards).json()["items"][0]["sample"] is False


def test_sample_flag_is_explicit_in_registry_and_details(client, passport, monkeypatch):
    from app import db
    from app.demo import seed

    cards, _ = passport
    monkeypatch.setattr(db, "demo_seed", True)
    seed()
    rows = client.get(cards).json()["items"]
    assert rows and all(c["sample"] for c in rows)
    assert client.get(cards + "/demo-022").json()["sample"] is True


def test_hidden_cards_are_filtered_before_paging_and_preserve_history(client, passport):
    from app.db import engine
    from app.http import PROJECT

    cards, draft = passport
    responses = [client.post(cards, headers=key(), json=draft) for _ in range(3)]
    first, hidden, last = [response.json()["id"] for response in responses]
    url = f"{cards}/{hidden}"
    before = client.get(url)
    version = client.get(url + "/versions/1")
    assert before.status_code == version.status_code == 200
    params = {"project": PROJECT["id"], "card": hidden}
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO registry_hidden_cards(project_id, card_id) VALUES (:project, :card)"),
            params,
        )

    filters = {"q": "вал", "stage": "draft", "author_id": before.json()["author_id"], "limit": 1}
    page = client.get(cards, params=filters).json()
    assert [row["id"] for row in page["items"]] == [last]
    following = client.get(cards, params={**filters, "cursor": page["next_cursor"]}).json()
    assert [row["id"] for row in following["items"]] == [first]
    assert following["next_cursor"] is None
    assert client.get(cards, params={"q": before.json()["series_id"]}).json()["items"] == []
    assert client.get(url).json() == before.json()
    assert client.get(url + "/versions/1").json() == version.json()

    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM registry_hidden_cards WHERE project_id=:project AND card_id=:card"),
            params,
        )
    assert [row["id"] for row in client.get(cards).json()["items"]] == [last, hidden, first]


def test_disabling_samples_keeps_unlinked_uploads_and_shared_sources(client, passport, monkeypatch):
    from app import db
    from app.demo import seed

    cards, draft = passport
    documents = cards.removesuffix("/cards") + "/documents"
    seed()
    assert not db.demo_seed
    assert client.get(cards).json() == {"items": [], "next_cursor": None}
    page = client.get(documents, params={"limit": 1}).json()
    assert [row["current_version_id"] for row in page["items"]] == [draft["drawing_version_id"]]
    assert page["next_cursor"] is None

    sample = client.get(cards + "/demo-022").json()
    shared = sample["drawing_version_id"]
    response = client.post(cards, headers=key(), json={**draft, "drawing_version_id": shared})
    assert response.status_code == 201
    assert [row["id"] for row in client.get(cards).json()["items"]] == [response.json()["id"]]
    actual = client.get(documents).json()["items"]
    assert {row["current_version_id"] for row in actual} == {draft["drawing_version_id"], shared}

    monkeypatch.setattr(db, "demo_seed", True)
    assert len(client.get(documents).json()["items"]) > len(actual)
    assert any(row["sample"] for row in client.get(cards).json()["items"])
