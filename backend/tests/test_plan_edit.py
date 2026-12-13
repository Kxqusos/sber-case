"""Plan edits bind an operation to one real, eligible row of its own register."""

from uuid import uuid4

import pytest
import test_equipment
import test_process_api
from test_inventory import key

draft = test_process_api.draft


def register(monkeypatch, second="1500"):
    from app.equipment import import_equipment
    from app.retrieval import run_once

    # Use the existing synthetic PDF table with turning machines. Keep the real
    # extraction, physical source coordinates and index for every test.
    labels = {
        "Оборудование Z": "Токарный станок SOLEX",
        "Q-102": "NL635ZF",
        "Оборудование W": "Токарный центр",
        "Агрегат": "Токарный станок",
    }

    class RegisterCanvas(test_equipment.Canvas):
        def drawString(self, x, y, label):
            super().drawString(x, y, labels.get(label, label))

    with monkeypatch.context() as patch:
        patch.setattr(test_equipment, "Canvas", RegisterCanvas)
        data = test_equipment.equipment_pdf(second=second)
    version, _ = import_equipment(data, "turning.pdf")
    assert run_once(document_version_id=version, text_only=True)
    return version


def manual(kind="inspection"):
    return {
        "id": "manual-" + uuid4().hex,
        "kind": kind,
        "title": "Сверка размеров",
        "surface": "Торцы",
        "description": "Сравнить с чертежом.",
        "machine_evidence_id": None,
    }


def edit(operation, **changes):
    return {
        **{k: operation[k] for k in ("id", "kind", "title", "surface", "description")},
        "machine_evidence_id": None,
        **changes,
    }


@pytest.fixture
def editable(client, draft, monkeypatch):
    from app.db import engine

    _, card, _ = draft
    with engine.begin() as db:
        test_process_api.provisional_fields(db, draft)
    version = register(monkeypatch)
    plan = client.get(card + "/process-plan").json()
    assert not plan["edited"] and plan["equipment_version_id"] == version
    operations = plan["operations"]
    assert all(o["origin"] == "automatic" and o["machine"] is None for o in operations)
    turning = next(o for o in operations if o["kind"] == "turning")
    machine = next(m for m in turning["machines"] if m["status"] == "candidate")
    assert machine["row_number"] == "61"
    request = {
        "equipment_version_id": version,
        "operations": [
            manual(),
            edit(turning, title="Чистовое точение", machine_evidence_id=machine["evidence_id"]),
            edit(operations[0]),
        ],
    }
    return card, request, machine


def test_reorder_assign_unassign_then_restore_and_replay(client, editable):
    card, request, machine = editable
    url = card + "/process-plan"
    before = client.get(card)
    initial = client.get(url).json()["operations"]
    headers = key(before.headers["etag"])
    saved = client.put(url, headers=headers, json=request)
    assert saved.status_code == 200, saved.text
    data = saved.json()
    assert data["version"] == before.json()["version"] + 1
    assert data["input_version"] == before.json()["input_version"]
    assert saved.headers["etag"] == client.get(card).headers["etag"] != before.headers["etag"]
    assert data["plan_edit"]["operations"][1]["machine"] == machine
    assert data["plan_edit"]["equipment_version_id"] == request["equipment_version_id"]
    plan = client.get(url).json()
    assert plan["edited"]
    operations = plan["operations"]
    assert [o["number"] for o in operations] == ["005", "010", "015"]
    assert [o["id"] for o in operations] == [o["id"] for o in request["operations"]]
    assert [o["origin"] for o in operations] == ["manual", "edited", "automatic"]
    assert operations[0]["evidence_ids"] == []
    assert operations[1]["title"] == "Чистовое точение"
    assert operations[1]["machine"] == machine
    assert operations[1]["evidence_ids"] == next(
        o["evidence_ids"] for o in initial if o["kind"] == "turning"
    )
    # Remove the added step, move the edited step, and clear its assignment.
    change = {**request, "operations": [edit(operations[2]), edit(operations[1])]}
    assert client.put(url, headers=headers, json=change).status_code == 409
    assert client.put(url, headers=key(before.headers["etag"]), json=change).status_code == 412
    second = client.put(url, headers=key(saved.headers["etag"]), json=change)
    assert second.status_code == 200
    updated = client.get(url).json()["operations"]
    assert [o["number"] for o in updated] == ["005", "010"]
    assert updated[1]["title"] == "Чистовое точение" and updated[1]["machine"] is None
    replay = client.put(url, headers=headers, json=request)
    assert replay.json() == data and replay.headers["etag"] == saved.headers["etag"]
    assert client.get(card).json() == second.json()
    reset = client.put(
        url,
        headers=key(second.headers["etag"]),
        json={"operations": None, "equipment_version_id": None},
    )
    assert reset.status_code == 200 and reset.json()["plan_edit"] is None
    restored = client.get(url).json()
    assert not restored["edited"] and restored["operations"] == initial
    assert restored["input_version"] == data["input_version"]
    version = client.get(f"{card}/versions/{data['version']}").json()
    assert version["plan_edit"] == data["plan_edit"]
    history = client.get(card + "/history").json()["items"]
    assert [h["event_type"] for h in history] == [
        "plan_reset",
        "plan_saved",
        "plan_saved",
        "created",
    ]


def test_machine_catalog_uses_operation_kind_and_current_register(client, editable):
    card, request, machine = editable
    url = card + "/process-plan/machines"
    query = {"kind": "turning", "equipment_version_id": request["equipment_version_id"]}
    before = client.get(card)
    response = client.get(url, params=query)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    choices = response.json()
    assert choices["version"] == before.json()["version"]
    assert choices["equipment_version_id"] == query["equipment_version_id"]
    assert [o for o in choices["items"] if o["status"] == "candidate"] == [machine]
    assert client.get(url, params=query | {"kind": "milling"}).json()["items"] == []
    assert client.get(url, params={"kind": "turning"}).status_code == 422
    assert client.get(url, params=query | {"kind": "bogus"}).status_code == 422
    assert client.get(card).json() == before.json()
    op = manual("turning") | {
        "machine_evidence_id": machine["evidence_id"],
        "title": "Точение торца",
    }
    saved = client.put(
        card + "/process-plan",
        headers=key(before.headers["etag"]),
        json={**request, "operations": [op]},
    )
    assert saved.status_code == 200, saved.text
    (step,) = client.get(card + "/process-plan").json()["operations"]
    assert step["origin"] == "manual" and step["machine"] == machine


def test_reject_ineligible_and_cross_register_assignments_atomically(client, editable, monkeypatch):
    card, request, machine = editable
    url = card + "/process-plan"
    before = client.get(card)
    first, turning, prep = request["operations"]
    plan = client.get(url).json()
    rows = next(o["machines"] for o in plan["operations"] if o["kind"] == "turning")
    other = register(monkeypatch, second="34")
    second = client.get(
        url + "/machines", params={"kind": "turning", "equipment_version_id": other}
    ).json()["items"]
    assert [r["row_number"] for r in rows if r["status"] == "conflict"] == ["42", "77"]
    assert any(r["status"] == "unknown" for r in rows)
    assert any(r["status"] == "exceeds" for r in second)

    def reject(payload):
        response = client.put(url, headers=key(before.headers["etag"]), json=payload)
        assert response.status_code == 422, response.text

    for row in rows:
        if row["status"] != "candidate":
            reject(
                request
                | {"operations": [first, {**turning, "machine_evidence_id": row["evidence_id"]}]}
            )
    # Two equal-looking rows in different PDF versions have different evidence.
    foreign = next(r for r in second if r["status"] == "candidate")
    assert foreign["model"] == machine["model"] and foreign["evidence_id"] != machine["evidence_id"]
    reject(request | {"operations": [{**turning, "machine_evidence_id": foreign["evidence_id"]}]})
    exceeds = next(r for r in second if r["status"] == "exceeds")
    reject(
        {
            "equipment_version_id": other,
            "operations": [{**turning, "machine_evidence_id": exceeds["evidence_id"]}],
        }
    )
    reject({**request, "equipment_version_id": None})
    for invalid in (
        first | {"machine_evidence_id": machine["evidence_id"]},
        prep | {"machine_evidence_id": machine["evidence_id"]},
        turning | {"kind": "inspection"},
        turning | {"id": "auto-missing"},
        turning | {"machine": machine},
        turning | {"title": "   "},
        first | {"id": "manual-bogus"},
    ):
        reject({**request, "operations": [invalid]})
    for invalid_list in ([], [first, first], [turning, turning], [manual() for _ in range(61)]):
        reject({**request, "operations": invalid_list})
    assert client.get(card).json() == before.json()
    assert len(client.get(card + "/history").json()["items"]) == 1


def test_batch_preserves_plan_dimensions_clear_machine_and_new_variant_resets_plan(
    client, editable
):
    card, request, machine = editable
    url = card + "/process-plan"
    saved = client.put(url, headers=key(client.get(card).headers["etag"]), json=request)
    assert saved.status_code == 200
    batch = client.patch(card, headers=key(saved.headers["etag"]), json={"batch_size": 8})
    assert batch.json()["plan_edit"] == saved.json()["plan_edit"]
    assert client.get(url).json()["operations"][1]["machine"] == machine
    changed = client.patch(
        card,
        headers=key(batch.headers["etag"]),
        json={"fields": [{"field": "length", "unit": "mm", "raw_value": "498"}]},
    )
    assert changed.status_code == 200, changed.text
    after = client.get(url).json()
    assert after["edited"]
    assert [op["id"] for op in after["operations"]] == [op["id"] for op in request["operations"]]
    assert not any(o["machine"] for o in changed.json()["plan_edit"]["operations"])
    assert not any(o["machine"] for o in after["operations"])
    variant = client.patch(
        card, headers=key(changed.headers["etag"]), json={"execution": "04", "figure": "3"}
    )
    assert variant.status_code == 200 and variant.json()["plan_edit"] is None
    assert not client.get(url).json()["edited"]
    assert (
        client.get(f"{card}/versions/{saved.json()['version']}").json()["plan_edit"]
        == saved.json()["plan_edit"]
    )


def test_plan_commands_require_authorization_and_preconditions(client, editable):
    card, request, _ = editable
    url = card + "/process-plan"
    tag = client.get(card).headers["etag"]
    assert client.put(url, headers=key(), json=request).status_code == 428
    assert client.put(url, headers={"If-Match": tag}, json=request).status_code == 400
    assert (
        client.put(
            url, headers=key(tag) | {"Origin": "https://other.invalid"}, json=request
        ).status_code
        == 403
    )
    other = url.replace(card.split("/")[4], "other")
    assert client.put(other, headers=key(tag), json=request).status_code == 404
    assert (
        client.put(
            url, headers=key(tag), json={**request, "equipment_version_id": uuid4().hex}
        ).status_code
        == 404
    )
    client.cookies.clear()
    assert client.put(url, headers=key(tag), json=request).status_code == 401
    assert (
        client.get(
            url + "/machines",
            params={"kind": "turning", "equipment_version_id": request["equipment_version_id"]},
        ).status_code
        == 401
    )


def test_saved_register_survives_import_and_confirming_the_same_length(
    client, editable, monkeypatch
):
    from app import worker

    card, request, machine = editable
    url = card + "/process-plan"
    saved = client.put(url, headers=key(client.get(card).headers["etag"]), json=request)
    assert saved.status_code == 200
    other = register(monkeypatch, second="34")
    saved_plan = client.get(url).json()
    assert saved_plan["equipment_version_id"] == request["equipment_version_id"] != other
    assert saved_plan["operations"][1]["machine"]["evidence_id"] == machine["evidence_id"]
    # A transient comparison must not carry assignments to the other PDF.
    comparison = client.get(url, params={"equipment_version_id": other}).json()
    assert comparison["equipment_version_id"] == other
    assert not any(step["machine"] for step in comparison["operations"])
    assert client.get(card).json() == saved.json()
    length = next(f["proposed"] for f in saved.json()["fields"] if f["field"] == "length")
    confirm = {
        "field": "length",
        "action": "confirm",
        **{k: length[k] for k in ("value", "unit", "lower", "evidence_ids")},
    }
    submitted = client.post(
        card + "/decisions", headers=key(saved.headers["etag"]), json={"items": [confirm]}
    )
    assert submitted.status_code == 202 and worker.run_once()
    assert client.get(submitted.headers["location"]).json()["status"] == "succeeded"
    after = client.get(url).json()
    assert after["length_basis"] == "confirmed"
    assert (
        after["edited"]
        and after["operations"][1]["machine"]["evidence_id"] == machine["evidence_id"]
    )


def test_reopened_length_issue_cannot_resurrect_a_machine(client, editable):
    from app import worker

    card, edit, machine = editable
    plan = card + "/process-plan"

    def decide(change):
        response = client.post(
            card + "/decisions",
            headers=key(client.get(card).headers["etag"]),
            json={"items": [change]},
        )
        assert response.status_code == 202 and worker.run_once()
        assert client.get(response.headers["location"]).json()["status"] == "succeeded"

    changed = client.patch(
        card,
        headers=key(client.get(card).headers["etag"]),
        json={"fields": [{"field": "length", "raw_value": "127", "unit": "mm"}]},
    ).json()
    finding = changed["findings"][0]["id"]
    length = next(f["proposed"] for f in changed["fields"] if f["field"] == "length")
    decide(
        {
            "action": "confirm",
            "field": "length",
            "finding_id": finding,
            **{k: length[k] for k in ("value", "unit", "lower", "evidence_ids")},
        }
    )
    saved = client.put(plan, headers=key(client.get(card).headers["etag"]), json=edit).json()
    assert saved["plan_edit"]["operations"][1]["machine"]["evidence_id"] == machine["evidence_id"]
    decide({"action": "reopen", "finding_id": finding, "reason": "Уточнить размер."})
    assert client.get(card).json()["plan_edit"]["operations"][1]["machine"] is None
    decide(
        {
            "action": "dismiss",
            "finding_id": finding,
            "reason": "Источник проверен.",
            "evidence_ids": length["evidence_ids"],
        }
    )
    assert client.get(plan).json()["operations"][1]["machine"] is None
    historical = client.get(f"{card}/versions/{saved['version']}").json()
    assert historical["plan_edit"] == saved["plan_edit"]


def test_manual_plan_without_register_needs_a_reviewable_passport(client, draft):
    from app.db import engine

    _, card, _ = draft
    url = card + "/process-plan"
    tag = client.get(card).headers["etag"]
    request = {"equipment_version_id": None, "operations": [manual() for _ in range(60)]}
    assert client.put(url, headers=key(tag), json=request).status_code == 409
    with engine.begin() as db:
        test_process_api.provisional_fields(db, draft)
    saved = client.put(url, headers=key(tag), json=request)
    assert saved.status_code == 200, saved.text
    plan = client.get(url).json()
    assert plan["edited"] and plan["equipment_version_id"] is None
    assert [op["number"] for op in plan["operations"]] == [f"{i * 5:03d}" for i in range(1, 61)]
    assert all(op["machine"] is None and not op["machines"] for op in plan["operations"])


def test_proposal_only_sees_automatic_steps_at_their_current_numbers(client, editable, monkeypatch):
    from app import plan_model

    card, request, _ = editable
    url = card + "/process-plan"
    request["operations"][0]["description"] = "PRIVATE-MANUAL-NOTE"
    request["operations"][1]["surface"] = "PRIVATE-EDITED-SURFACE"
    saved = client.put(url, headers=key(client.get(card).headers["etag"]), json=request)
    assert saved.status_code == 200
    current = client.get(url).json()
    automatic = current["operations"][2]
    assert automatic["number"] == "015" and automatic["origin"] == "automatic"

    def choose(plan, menus):
        assert plan["operations"] == [automatic]
        assert "PRIVATE-" not in str(plan)
        assert set(menus) == {"blank", "op_015"}
        return {key: next(iter(choices)) for key, choices in menus.items()}

    monkeypatch.setenv("MODEL_SOCKET", "/test/unused")
    monkeypatch.setattr(plan_model, "_complete", choose)
    response = client.post(url + "/proposal", json={"version": saved.json()["version"]})
    assert response.status_code == 200 and response.json()["status"] == "generated"
    (suggestion,) = response.json()["steps"]
    assert suggestion["number"] == "015" and suggestion["evidence_ids"] == automatic["evidence_ids"]
    assert "PRIVATE-" not in response.text
    manual_only = client.put(
        url,
        headers=key(saved.headers["etag"]),
        json={**request, "operations": request["operations"][:1]},
    )
    assert manual_only.status_code == 200
    monkeypatch.setattr(plan_model, "_complete", lambda *_: pytest.fail("No source-backed steps"))
    result = client.post(url + "/proposal", json={"version": manual_only.json()["version"]}).json()
    assert result["status"] == "insufficient" and not result["steps"] and result["blank"] is None
