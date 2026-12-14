"""Contract-level review scenarios with a controlled vision adapter."""

from uuid import uuid4

import pytest
from sqlalchemy import text

from app.pdf import make_sample

PROJECT = "/api/v1/projects/demo"


def headers(etag=None):
    value = {"Idempotency-Key": str(uuid4())}
    if etag:
        value["If-Match"] = etag
    return value


@pytest.fixture
def case(client, tmp_path):
    from app.worker import run_once

    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200
    pdf = tmp_path / "review.pdf"
    make_sample(pdf, "REVIEW")
    upload = client.post(
        PROJECT + "/documents",
        files={"file": ("review.pdf", pdf.read_bytes(), "application/pdf")},
        data={"kind": "drawing"},
        headers=headers(),
    )
    assert upload.status_code == 202 and run_once()
    drawing = upload.json()["document_version_id"]
    body = {
        "name": "Проверка",
        "drawing_version_id": drawing,
        "execution": "00",
        "figure": "1",
        "fields": [
            {"field": "length", "raw_value": "199,6", "unit": "mm"},
            {"field": "contact_patch", "raw_value": None, "unit": "%"},
            {"field": "material", "raw_value": "38Х2МЮА"},
        ],
    }
    created = client.post(PROJECT + "/cards", json=body, headers=headers())
    assert created.status_code == 201
    return created.headers["location"], drawing, created.headers["etag"]


def reading(field="length", value="179.6", unit="mm"):
    return {
        "field": field,
        "value": value,
        "unit": unit,
        "model_version": "test-v1",
        "bbox": [0.1, 0.2, 0.3, 0.1],
        "page": 1,
        "raw_text": value,
    }


def detect(client, case):
    url, drawing, tag = case
    key = headers(tag)
    body = {"document_version_id": drawing, "pages": [1]}
    accepted = client.post(url + "/extractions", json=body, headers=key)
    assert accepted.status_code == 202, accepted.text
    assert client.post(url + "/extractions", json=body, headers=key).json() == accepted.json()
    assert accepted.json()["stage"] == "processing"
    return accepted.headers["location"]


def select(client, drawing, **kwargs):
    key = headers()
    area = {"type": "pdf", "page": 1, "bbox": [0.05, 0.10, 0.2, 0.25]}
    url = f"{PROJECT}/document-versions/{drawing}/evidence"
    body = {"address": area, "execution": "00", "figure": "1", **kwargs}
    ev = client.post(url, headers=key, json=body)
    assert ev.status_code == 201, ev.text
    assert ev.json() == client.post(url, headers=key, json=body).json()
    assert ev.json() == client.get(ev.headers["location"]).json()
    return ev.json()["id"]


def fields(card):
    return {f["field"]: f for f in card["fields"]}


def test_drawing_decisions_and_history(client, case, monkeypatch):
    """AT-04, AT-05. Link both figures but never accept the other figure's length."""
    from app import vision, worker

    url, _drawing, tag = case
    result = [
        {
            **reading(),
            "lower": "-0.2",
            "other_figure": "2",
            "other_value": "199.6",
            "related": [
                {"page": 1, "bbox": [0, 0, 0.1, 0.1], "raw_text": "Таблица"},
                {"page": 1, "bbox": [0.5, 0.4, 0.1, 0.1], "raw_text": "199,6", "figure": "2"},
            ],
        },
        reading("contact_patch", "80", "%"),
        reading("material", "38Х2МЮА", None),
        {
            **reading("thread", "M5-6H", None),
            "related": [{"page": 1, "bbox": [0.55, 0.3, 0.1, 0.1], "raw_text": "M5-6H"}],
        },
    ]

    def adapter(path, *, execution, figure, regions, surfaces):
        assert surfaces == []
        assert execution == "00" and figure == "1"
        assert regions == [{"page": 1, "bbox": [0, 0, 1, 1]}]
        return result

    monkeypatch.setattr(vision, "extract", adapter)
    job = detect(client, case)
    assert client.get(job).json()["status"] == "queued"
    assert client.get(url).json()["latest_job"]["id"] == job.split("/")[-1]
    assert worker.run_once()
    assert client.get(job).json()["status"] == "succeeded"
    card = client.get(url)
    tag = card.headers["etag"]
    assert card.json()["stage"] == "review" and card.json()["version"] == 3
    assert {f["code"] for f in card.json()["findings"]} == {
        "execution_mismatch",
        "missing_requirement",
    }
    items = fields(card.json())
    assert items["length"]["raw_value"] == "199,6"
    assert not items["length"]["confirmed"]
    proposed = items["length"]["proposed"]
    assert proposed["lower"] == "-0.2" and "upper" not in proposed
    assert len(proposed["evidence_ids"]) == 2 and proposed["source"] == "model"
    assert "shaft_end" not in fields(card.json())
    issue = client.get(url + "/findings?status=open&field=length").json()["items"][0]
    alternate = issue["evidence_ids"][-1]
    assert client.get(PROJECT + "/evidence/" + alternate).json()["figure"] == "2"
    assert client.get(PROJECT + "/evidence/" + alternate + "/image").content.startswith(b"\x89PNG")
    confirm = {
        "action": "confirm",
        "field": "length",
        "value": "179.6",
        "unit": "mm",
        "lower": "-0.2",
        "evidence_ids": proposed["evidence_ids"],
        "finding_id": issue["id"],
    }
    reject = client.post(
        url + "/decisions",
        headers=headers(tag),
        json={"items": [{**confirm, "evidence_ids": [alternate]}]},
    )
    assert reject.status_code == 422
    links = items["thread"]["proposed"]["evidence_ids"]
    assert len(links) == len(set(links)) == 2
    thread = {"action": "confirm", "field": "thread", "value": "M5-6H", "evidence_ids": links}
    bad = client.post(url + "/decisions", headers=headers(tag), json={"items": [confirm, thread]})
    assert bad.status_code == 422 and client.get(url).json() == card.json()
    thread["evidence_ids"] = links[1:]
    contact = {
        "action": "correct",
        "field": "contact_patch",
        "unit": "%",
        "value": "80",
        "scope": "8 сфер Ø23,5H6",
        "evidence_ids": items["contact_patch"]["proposed"]["evidence_ids"],
        "reason": "Проверено на листе",
    }
    key = headers(tag)
    payload = {"items": [confirm, contact, thread]}
    decision = client.post(url + "/decisions", headers=key, json=payload)
    assert decision.status_code == 202, decision.text
    assert client.get(url).json()["open_findings"] == 2
    monkeypatch.setattr(
        vision, "extract", lambda *a, **kw: pytest.fail("Unexpected repeat extraction")
    )
    assert worker.run_once()
    assert client.get(decision.headers["location"]).json()["type"] == "check"
    assert client.post(url + "/decisions", headers=key, json=payload).json() == decision.json()
    now = client.get(url)
    after = now.json()
    assert after["open_findings"] == 0 and after["stage"] == "review"
    assert after["version"] == 5 and after["input_version"] == 2
    assert "rules_unavailable" in after["blockers"] and not after["tool_request"]
    assert fields(after)["length"]["accepted"]["source"] == "model"
    assert fields(after)["length"]["raw_value"] == "199,6"
    assert fields(after)["contact_patch"]["accepted"]["source"] == "manual"
    assert fields(after)["thread"]["accepted"]["evidence_ids"] == links[1:]
    assert client.get(url + "/findings?version=3&status=open").json()["items"]
    checks = client.get(url + "/checks?version=5&basis=standard&status=unavailable").json()["items"]
    assert checks[0]["id"] == after["check_run_id"]
    history = client.get(url + "/history?limit=2").json()
    assert [event["version"] for event in history["items"]] == [5, 4]
    assert history["items"][0]["actor_id"] is None
    assert history["items"][1]["decisions"] == payload["items"]
    assert (
        client.get(url + "/history", params={"cursor": history["next_cursor"]}).json()["items"][0][
            "version"
        ]
        == 3
    )
    switched = client.patch(
        url, headers=headers(now.headers["etag"]), json={"execution": "01", "figure": "2"}
    )
    assert switched.status_code == 200
    assert not fields(switched.json())["length"]["confirmed"]
    assert switched.json()["check_run_id"] is None and not switched.json()["findings"]
    assert fields(client.get(url + "/versions/5").json())["length"]["confirmed"]


def test_manual_cancel_fences_model(client, case, monkeypatch):
    """AT-09. Finishing an already cancelled attempt cannot alter a manual decision."""
    from app import review_worker, vision, worker

    url, drawing, _tag = case
    job = detect(client, case)
    attempt = review_worker.claim()
    assert client.get(job).json()["status"] == "running"
    manual = client.post(url + "/manual-review", headers=headers(client.get(url).headers["etag"]))
    assert manual.status_code == 200
    assert client.get(job).json()["status"] == "cancelled"
    ev = select(client, drawing)
    item = {
        "action": "correct",
        "field": "length",
        "value": "177.4",
        "lower": "-0.1",
        "reason": "Размер с чертежа",
        "unit": "mm",
        "evidence_ids": [ev],
    }
    saved = client.post(
        url + "/decisions", headers=headers(manual.headers["etag"]), json={"items": [item]}
    )
    assert saved.status_code == 202
    assert worker.run_once()
    reviewed = client.get(url).json()
    review_worker.publish(attempt, [reading()])
    assert client.get(url).json() == reviewed
    assert fields(reviewed)["length"]["accepted"]["value"] == "177.4"
    monkeypatch.setattr(vision, "extract", lambda *a, **kw: [reading()])
    accepted = client.post(
        url + "/extractions",
        headers=headers(client.get(url).headers["etag"]),
        json={"document_version_id": drawing, "pages": [1]},
    )
    assert accepted.status_code == 202 and worker.run_once()
    assert fields(client.get(url).json())["length"]["accepted"]["value"] == "177.4"


def test_invalid_regions_and_model_references(client, case, monkeypatch):
    from app import vision, worker

    url, drawing, tag = case
    route = f"{PROJECT}/document-versions/{drawing}/evidence"
    for page, bbox in [(2, [0, 0, 1, 1]), (1, [0, 0, 1, 0]), (1, [0.9, 0, 0.2, 0.1])]:
        payload = {"address": {"type": "pdf", "bbox": bbox, "page": page}}
        assert client.post(route, headers=headers(), json=payload).status_code == 422
    wrong = select(client, drawing, execution="02")
    for options in (
        {"pages": [2]},
        {"pages": [1], "evidence_ids": [wrong]},
        {"evidence_ids": [wrong]},
    ):
        assert (
            client.post(
                url + "/extractions",
                headers=headers(tag),
                json={"document_version_id": drawing, **options},
            ).status_code
            == 422
        )
    ev = select(client, drawing)
    assert len(client.get(route + "?execution=00&page=1").json()["items"]) == 1
    assert client.get(PROJECT.replace("demo", "other") + "/evidence/" + ev).status_code == 404

    def malicious(path, *, execution, figure, regions, surfaces):
        assert surfaces is None
        assert regions[0]["id"] == ev
        return [{**reading(), **regions[0], "evidence_id": wrong}]

    monkeypatch.setattr(vision, "extract", malicious)
    queued = client.post(
        url + "/extractions",
        headers=headers(tag),
        json={"document_version_id": drawing, "evidence_ids": [ev]},
    )
    assert queued.status_code == 202 and worker.run_once()
    result = client.get(queued.headers["location"]).json()
    assert result["status"] == "failed" and result["error"]["code"] == "invalid_evidence"
    assert all(not f.get("proposed") for f in client.get(url).json()["fields"])


def test_lost_lease_and_model_retry_budget(client, case, monkeypatch):
    from app import review_worker, vision, worker
    from app.db import engine

    url, _, _ = case
    job = detect(client, case)
    stale = review_worker.claim()
    with engine.begin() as db:
        db.execute(
            text("UPDATE review_jobs SET lease_until=now() WHERE id=:id"), {"id": stale["id"]}
        )
    review_worker.publish(stale, [reading()])
    assert client.get(job).json()["status"] == "running"

    def unavailable(*a, **kw):
        raise vision.VisionError("model_unavailable")

    monkeypatch.setattr(vision, "extract", unavailable)
    assert worker.run_once()
    result = client.get(job).json()
    assert result["attempt"] == 2 and result["status"] == "failed"
    assert result["error"]["code"] == "model_unavailable"
    assert client.get(url).json()["stage"] == "review"
    assert not worker.run_once()


def test_patch_only_touched_inputs_without_vision(client, case, monkeypatch):
    from app import vision, worker

    url, _, _ = case
    monkeypatch.setattr(
        vision, "extract", lambda *a, **kw: [reading(), reading("material", "38Х2МЮА", None)]
    )
    detect(client, case)
    assert worker.run_once()
    reviewed = client.get(url)
    material = fields(reviewed.json())["material"]
    data = {
        "items": [
            {
                "action": "confirm",
                "field": "material",
                "value": "38Х2МЮА",
                "evidence_ids": material["proposed"]["evidence_ids"],
            }
        ]
    }
    assert (
        client.post(
            url + "/decisions", headers=headers(reviewed.headers["etag"]), json=data
        ).status_code
        == 202
    )
    assert worker.run_once()
    before = client.get(url)
    field = {"field": "length", "raw_value": "179,6", "unit": "mm"}
    changed = client.patch(url, headers=headers(before.headers["etag"]), json={"fields": [field]})
    assert changed.status_code == 200
    card = changed.json()
    assert fields(card)["length"]["raw_value"] == "179,6"
    assert fields(card)["length"]["proposed"]["value"] == "179.6"
    assert not fields(card)["length"]["confirmed"]
    assert fields(card)["material"] == fields(before.json())["material"]
    assert card["input_version"] == before.json()["input_version"] + 1
    assert not card["open_findings"] and not card["check_run_id"]
    assert not worker.run_once()
    tag = changed.headers["etag"]
    assert (
        client.patch(url, headers=headers(tag), json={"fields": [field, field]}).status_code == 422
    )
    invalid = {**field, "evidence_ids": ["missing"]}
    assert client.patch(url, headers=headers(tag), json={"fields": [invalid]}).status_code == 422
    assert client.get(url).json() == card


def test_model_retry_then_success_and_clarification(client, case, monkeypatch):
    from app import vision, worker
    from app.db import engine

    url, _, _ = case
    attempts = []

    def transient(*args, **kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            raise vision.VisionError("model_timeout")
        return [reading()]

    monkeypatch.setattr(vision, "extract", transient)
    job = detect(client, case)
    assert worker.run_once()
    pending = client.get(job).json()
    assert pending["status"] == "retry_wait" and pending["next_attempt_at"]
    assert pending["error"]["code"] == "model_timeout"
    with engine.begin() as db:
        db.execute(
            text("UPDATE review_jobs SET next_attempt_at=now() WHERE id=:id"), {"id": pending["id"]}
        )
    assert worker.run_once()
    assert client.get(job).json()["status"] == "succeeded"
    before = client.get(url)
    assert before.json()["version"] == 3
    finding = before.json()["findings"][0]
    question = {
        "action": "request_clarification",
        "finding_id": finding["id"],
        "assignee_id": "anna",
        "question": "Уточнить исполнение",
    }
    data = {"items": [question]}
    keys = headers(before.headers["etag"])
    assert client.post(url + "/decisions", headers=keys, json=data).status_code == 202
    assert worker.run_once()
    reviewed = client.get(url)
    assert reviewed.json()["open_findings"] == 1
    history = client.get(url + "/history").json()["items"]
    assert history[1]["decisions"] == [question]
    assert (
        client.post(url + "/checks", headers=headers(reviewed.headers["etag"]), json={}).status_code
        == 422
    )
    fresh = client.post(
        url + "/checks",
        headers=headers(reviewed.headers["etag"]),
        json={"reason": "Проверить заново"},
    )
    assert fresh.status_code == 202 and worker.run_once()
    assert len(attempts) == 2
