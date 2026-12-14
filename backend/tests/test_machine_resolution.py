"""Screen each disputed machine record without turning a recommendation into an assignment."""

from copy import deepcopy

import test_engineering_api
import test_plan_edit
import test_process_api
from test_engineering_api import commit, timed, version
from test_machines import row
from test_plan_edit import manual, register

from app.machines import equipment_conflicts
from app.operations import machine_options

draft = test_plan_edit.draft
editable = test_plan_edit.editable
ready = test_engineering_api.ready
route = test_engineering_api.route
LENGTH = {"length": {"confirmed": True, "value": "110", "unit": "mm"}}
REASON = "Проверено по паспорту станка участка 4, страница 11."


def test_operation_screens_disputed_rows_but_register_stays_intact():
    rows = [
        row(1, max_length_mm="109.9"),
        row(2, max_length_mm="110"),
        row(3, max_length_mm="225", name="Фрезерный центр"),
        row(4, max_length_mm="500", model="Y"),
        row(5, max_length_mm="140", model="Z"),
    ]
    before = deepcopy(rows)
    chosen = machine_options("turning", LENGTH, rows)
    a, b, c = chosen[:3]
    assert [r["status"] for r in chosen[:3]] == ["conflict"] * 3
    assert [r["eligibility"] for r in chosen[:3]] == ["exceeds", "candidate", "incompatible"]
    assert "109,9" in a["reason"] and "110" in b["reason"]
    assert "не соответствует" in c["reason"]
    assert [r["row_number"] for r in chosen if r.get("recommended")] == ["2", "5"]
    assert all("resolution" not in r for r in chosen)
    assert rows == before
    assert [r["evidence_id"] for r in equipment_conflicts(rows)] == ["e1", "e2", "e3"]
    assert all("eligibility" not in r and "recommended" not in r for r in equipment_conflicts(rows))
    assert machine_options("turning", LENGTH, list(reversed(rows))) == chosen


def test_no_arbitrary_recommendation_for_a_tie_or_incomplete_limits():
    rows = [
        row(1, max_length_mm="125"),
        row(2, max_length_mm="130"),
        row(3, max_length_mm="140", model="Y"),
        row(4, max_length_mm="140", model="Z"),
    ]
    assert not any(m.get("recommended") for m in machine_options("turning", LENGTH, rows))
    rows[0] = row(1, conflict="true")
    assert not any(m.get("recommended") for m in machine_options("turning", LENGTH, rows))
    options = machine_options("turning", {}, rows)
    assert all(m["eligibility"] == "unknown" for m in options[:2])
    assert not any(m.get("recommended") for m in options)


def machines(client, url, equipment):
    response = client.get(
        url + "/machines", params={"kind": "turning", "equipment_version_id": equipment}
    )
    assert response.status_code == 200
    return {m["row_number"]: m for m in response.json()["items"]}


def put(client, card, equipment, *steps):
    return client.put(
        card + "/process-plan",
        headers=version(client, card),
        json={"equipment_version_id": equipment, "operations": list(steps)},
    )


def test_only_current_verified_entry_can_be_saved_and_reused(client, editable, monkeypatch):
    card, request, normal = editable
    url = card + "/process-plan"
    equipment = request["equipment_version_id"]
    rows = machines(client, url, equipment)
    selected = rows["77"]
    assert selected["recommended"] and selected["eligibility"] == "candidate"
    assert rows["42"]["eligibility"] == "exceeds"
    first = request["operations"][1] | {"machine_evidence_id": selected["evidence_id"]}
    original = client.get(card).json()
    for bad in (None, " ", "а\nб", "текст\n", "а" * 501, 6):
        response = put(client, card, equipment, first | {"machine_resolution": bad})
        assert response.status_code == 422, response.text
    for bad in (None, normal["evidence_id"], rows["91"]["evidence_id"], rows["42"]["evidence_id"]):
        op = first | {"machine_evidence_id": bad, "machine_resolution": REASON}
        assert put(client, card, equipment, op).status_code == 422
    assert put(client, card, equipment, first).status_code == 422
    assert client.get(card).json() == original
    saved = put(client, card, equipment, first | {"machine_resolution": "  " + REASON + " "})
    assert saved.status_code == 200, saved.text
    (op,) = saved.json()["plan_edit"]["operations"]
    assert op["machine"] == {**selected, "resolution": REASON}
    assert "machine_resolution" not in op
    hydrated = client.get(url).json()["operations"][0]
    assert hydrated["machine"] == op["machine"]
    assert all("resolution" not in row for row in hydrated["machines"])
    assert put(client, card, equipment, first | {"machine_resolution": None}).status_code == 422
    prior = first | {"title": "Уточнённая операция"}
    assert (
        put(client, card, equipment, prior).json()["plan_edit"]["operations"][0]["machine"]
        == op["machine"]
    )
    new = manual("turning") | {"machine_evidence_id": selected["evidence_id"]}
    assert put(client, card, equipment, new).status_code == 422
    other = register(monkeypatch, second="145")
    foreign = machines(client, url, other)["77"]["evidence_id"]
    assert put(client, card, other, first | {"machine_evidence_id": foreign}).status_code == 422
    assert put(client, card, other, first | {"machine_resolution": REASON}).status_code == 422
    compared = client.get(url, params={"equipment_version_id": other}).json()
    assert compared["operations"][0]["machine"] is None
    assert client.get(url).json()["operations"][0]["machine"] == op["machine"]


def test_unknown_length_needs_a_decision_on_its_own_model_and_operation(client, draft, monkeypatch):
    from app.db import engine

    _, card, drawing = draft
    with engine.begin() as db:
        test_process_api.set_readings(db, drawing, "housing", [])
    equipment = register(monkeypatch)
    rows = machines(client, card + "/process-plan", equipment)
    assert rows["77"]["eligibility"] == rows["42"]["eligibility"] == "unknown"
    op = manual("turning") | {"machine_evidence_id": rows["77"]["evidence_id"]}
    assert put(client, card, equipment, op).status_code == 422
    assert put(client, card, equipment, op | {"machine_resolution": REASON}).is_success
    # Even though the other row has the very same model, the reason is not transferable.
    changed = op | {"machine_evidence_id": rows["42"]["evidence_id"]}
    assert put(client, card, equipment, changed).status_code == 422
    assert put(client, card, equipment, changed | {"machine_resolution": REASON}).is_success


def test_transition_cannot_bypass_review_and_machine_change_rechecks_limits(client, route):
    card, url, inputs, ops = route
    equipment = inputs["equipment_version_id"]
    rows = machines(client, url, equipment)
    conflict = rows["77"]["evidence_id"]
    original = ops[0]["machine_evidence_id"]
    commit(client, card, inputs)
    timed(client, card, url)
    changed = ops[0] | {"machine_evidence_id": conflict, "machine_resolution": REASON}
    saved = put(client, card, equipment, changed, ops[1])
    assert saved.status_code == 200, saved.text
    plan = client.get(url).json()
    assert "timing" not in plan["operations"][0] and plan["operations"][1]["timing"]
    moved = plan["engineering"]["operations"][0]["transitions"]
    assert all(t["machine"]["resolution"] == REASON for t in moved)
    assert all(t["machine"]["evidence_id"] == conflict for t in moved)
    probe = {
        "version": plan["version"],
        "equipment_version_id": equipment,
        "inputs": plan["engineering"]["inputs"],
    }
    assert client.post(url + "/engineering/preview", json=probe).is_success
    for forged in (original, rows["42"]["evidence_id"]):
        wrong = deepcopy(probe)
        wrong["inputs"]["operations"][0]["transitions"][0]["machine_evidence_id"] = forged
        assert client.post(url + "/engineering/preview", json=wrong).status_code == 422
    wrong = deepcopy(probe)
    wrong["inputs"]["operations"][0]["transitions"][0]["mode"]["length_mm"] = "1501"
    assert client.post(url + "/engineering/preview", json=wrong).status_code == 422
    wrong["inputs"]["operations"][0]["transitions"][0]["machine_evidence_id"] = None
    assert client.post(url + "/engineering/preview", json=wrong).status_code == 422
    longer = deepcopy(probe)
    longer["inputs"]["operations"][0]["transitions"][0]["mode"]["length_mm"] = "452"
    commit(client, card, longer)
    assert put(client, card, equipment, *ops).status_code == 422
    assert client.get(url).json()["operations"][0]["machine"]["evidence_id"] == conflict
    cleared = put(client, card, equipment, ops[0] | {"machine_evidence_id": None}, ops[1])
    assert cleared.status_code == 200
    probe["version"] = cleared.json()["version"]
    assert client.post(url + "/engineering/preview", json=probe).status_code == 422
    current = client.get(url).json()["engineering"]["inputs"]["operations"][0]["transitions"]
    assert all(t["machine_evidence_id"] is None for t in current)


def test_ranking_only_does_not_invalidate_old_setup(client, editable):
    from app import plan_edit

    _, request, normal = editable
    op = request["operations"][1] | {"machine": normal, "tools": []}
    previous = deepcopy(op)
    previous["machine"].pop("recommended", None)
    previous["machine"]["reason"] = "Прежняя формулировка."
    assert plan_edit._same_timing_inputs(previous, op)
    previous["machine"]["max_length_mm"] = "5"
    assert not plan_edit._same_timing_inputs(previous, op)


def test_review_does_not_authorize_another_operation_or_machine_without_model(client):
    from app import plan_edit

    choices = machine_options(
        "turning",
        LENGTH,
        [
            row(1, max_length_mm="350"),
            row(2, max_length_mm="470", name="Фрезерный центр"),
            row(3, max_length_mm="200", conflict="true", model="—"),
        ],
    )
    assert plan_edit.candidate(choices, "e1", REASON)["status"] == "conflict"
    assert plan_edit.candidate(choices, "e2", REASON) is None
    assert plan_edit.candidate(choices, "e3", REASON) is None
    assert not any("resolution" in m for m in choices)
