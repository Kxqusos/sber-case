"""Time studies must stay bound to the exact current operation and its resources."""

from decimal import Decimal

import test_operation_tools
import test_plan_edit
from sqlalchemy import text
from test_calculation_api import INPUTS
from test_inventory import key
from test_operation_tools import pick, save
from test_plan_edit import manual, register

draft = test_plan_edit.draft
ready = test_operation_tools.ready
editable = test_plan_edit.editable


def request_for(plan):
    rows = []
    for step in plan["operations"]:
        values = [
            ("auxiliary", "0.5", "min"),
            ("service", "5", "percent"),
            ("rest", "3", "percent"),
            ("setup", "8", "min"),
            ("finish", "2", "min"),
        ]
        if not step.get("calculation") and not step.get("transition_basis"):
            basic = {"turning": "1.5", "drilling": "1.2"}.get(step["kind"], "1")
            values.insert(0, ("basic", basic, "min"))
        items = [
            {
                "manual": {
                    "category": category,
                    "value": value,
                    "unit": unit,
                    "label": "Норма " + category,
                    "source": "Протокол измерений № 1",
                },
                "quantity": 1,
            }
            for category, value, unit in values
        ]
        rows.append({"id": step["id"], "items": items})
    return {
        "version": plan["version"],
        "equipment_version_id": plan["equipment_version_id"],
        "operations": rows,
    }


def record(client, card, data=None):
    plan = card + "/process-plan"
    response = client.put(
        plan + "/timing",
        headers=key(client.get(card).headers["etag"]),
        json=data or request_for(client.get(plan).json()),
    )
    assert response.status_code == 200, response.text
    return response


def test_preview_then_materialize_automatic_plan_once(client, ready, monkeypatch):
    from app import plan_model

    url = ready + "/process-plan"
    before = client.get(ready)
    original = client.get(url).json()
    assert not original["edited"] and "time_summary" not in original
    data = request_for(original)
    preview = client.post(url + "/timing/preview", json=data)
    assert preview.status_code == 200, preview.text
    assert "no-store" in preview.headers["cache-control"]
    result = preview.json()
    assert result["time_summary"]["complete"] and not result["time_summary"]["example"]
    assert client.get(ready).json() == before.json()
    assert len(client.get(ready + "/history").json()["items"]) == 1
    headers = key(before.headers["etag"])
    saved = client.put(url + "/timing", headers=headers, json=data)
    assert saved.status_code == 200, saved.text
    card = saved.json()
    assert card["version"] == data["version"] + 1
    assert card["input_version"] == before.json()["input_version"]
    assert saved.headers["etag"] == client.get(ready).headers["etag"]
    assert card["plan_edit"]["time_summary"] == result["time_summary"]
    plan = client.get(url).json()
    assert plan["edited"] and plan["time_summary"] == result["time_summary"]
    for new, old, computed, stored in zip(
        plan["operations"],
        original["operations"],
        result["operations"],
        card["plan_edit"]["operations"],
        strict=True,
    ):
        assert new["id"] == old["id"] == computed["id"] == stored["id"]
        assert new["timing"] == computed["timing"] == stored["timing"]
        assert "machines" not in stored and "references" not in stored
        assert new["origin"] == "automatic"
    replay = client.put(url + "/timing", headers=headers, json=data)
    assert replay.json() == card and replay.headers["etag"] == saved.headers["etag"]
    assert client.put(url + "/timing", headers=headers, json=request_for(plan)).status_code == 409
    stale = key(before.headers["etag"])
    assert client.put(url + "/timing", headers=stale, json=data).status_code == 412
    assert client.post(url + "/timing/preview", json=data).status_code == 409
    assert (
        client.put(url + "/timing", headers=key(saved.headers["etag"]), json=data).status_code
        == 409
    )
    history = client.get(ready + "/history").json()["items"]
    assert len(history) == 2 and history[0]["event_type"] == "plan_saved"

    def propose(plan):
        assert "time_summary" not in plan and plan["operations"]
        assert not any("timing" in step for step in plan["operations"])
        return plan_model.fallback(plan)

    monkeypatch.setattr(plan_model, "propose", propose)
    assert client.post(url + "/proposal", json={"version": card["version"]}).status_code == 200


def test_stage_project_and_authentication(client, draft):
    from app.db import engine

    root, card, drawing = draft
    url = card + "/process-plan/timing"
    data = request_for({"version": 1, "equipment_version_id": None, "operations": [manual()]})
    assert client.post(url + "/preview", json=data).status_code == 409
    assert (
        client.put(url, headers=key(client.get(card).headers["etag"]), json=data).status_code == 409
    )
    foreign = url.replace(root, "/api/v1/projects/other")
    assert client.post(foreign + "/preview", json=data).status_code == 404
    assert client.put(foreign, headers=key(), json=data).status_code == 404
    with engine.begin() as db:
        db.execute(text("UPDATE cards SET sample=true WHERE drawing_version_id=:v"), {"v": drawing})
    assert client.post(url + "/preview", json=data).status_code == 404
    assert client.put(url, headers=key(), json=data).status_code == 404
    client.cookies.clear()
    assert client.post(url + "/preview", json=data).status_code == 401
    assert client.put(url, headers=key(), json=data).status_code == 401


def test_timing_cannot_be_forged_or_applied_to_another_sequence(client, ready):
    plan = ready + "/process-plan"
    first, last = manual("turning"), manual()
    saved = save(client, ready, first, last)
    assert saved.status_code == 200
    data = request_for(client.get(plan).json())
    assert save(client, ready, first | {"timing": {}}, last).status_code == 422
    for operations in (
        data["operations"][::-1],
        data["operations"][:1],
        data["operations"][:1] * 2,
        [data["operations"][0] | {"timing": {"piece_min": "0"}}, data["operations"][1]],
    ):
        body = data | {"operations": operations}
        assert client.post(plan + "/timing/preview", json=body).status_code in (409, 422)
        assert client.put(
            plan + "/timing", headers=key(saved.headers["etag"]), json=body
        ).status_code in (409, 422)
    assert client.get(ready).json() == saved.json()


def test_reorder_preserves_times_and_changed_setup_expires_only_one_operation(client, ready):
    drill = manual("drilling") | {
        "tools": [pick(10)],
        "calculation": INPUTS | {"diameter_mm": "5"},
    }
    last = manual()
    original = save(client, ready, drill, last).json()["plan_edit"]
    snapshot = record(client, ready).json()["plan_edit"]
    step = snapshot["operations"][0]
    assert step["tools"] == original["operations"][0]["tools"]
    assert step["calculation"] == original["operations"][0]["calculation"]
    assert step["timing"]["basic_min"] == step["calculation"]["time_min"]
    moved = save(client, ready, last, drill).json()["plan_edit"]
    assert moved["operations"][1]["timing"] == step["timing"]
    assert moved["time_summary"] == snapshot["time_summary"]
    changed = drill | {"calculation": drill["calculation"] | {"count": 3}}
    altered = save(client, ready, last, changed).json()["plan_edit"]
    assert "timing" not in altered["operations"][1]
    assert altered["operations"][0]["timing"] == snapshot["operations"][1]["timing"]
    assert altered["time_summary"]["timed_count"] == 1
    assert not altered["time_summary"]["complete"]
    clear = request_for(client.get(ready + "/process-plan").json())
    for op in clear["operations"]:
        op["items"] = []
    empty = record(client, ready, clear).json()["plan_edit"]
    assert "time_summary" not in empty and not any("timing" in op for op in empty["operations"])
    assert empty["operations"][1]["calculation"] == altered["operations"][1]["calculation"]


def test_batch_change_recomputes_without_changing_history_and_new_drawing_clears_times(
    client, ready
):
    assert save(client, ready, manual()).status_code == 200
    saved = record(client, ready)
    original = saved.json()["plan_edit"]
    prior = original["operations"][0]["timing"]
    assert prior["batch_size"] is None
    changed = client.patch(ready, headers=key(saved.headers["etag"]), json={"batch_size": 5})
    assert changed.status_code == 200, changed.text
    plan = changed.json()["plan_edit"]
    timing = plan["operations"][0]["timing"]
    assert timing["items"] == prior["items"] and timing["batch_size"] == 5
    assert timing["batch_min"] == plan["time_summary"]["batch_min"]
    assert Decimal(timing["unit_min"]) * 5 == Decimal(timing["batch_min"])
    assert client.get(ready + "/process-plan").json()["time_summary"] == plan["time_summary"]
    updated = client.patch(
        ready,
        headers=key(changed.headers["etag"]),
        json={"fields": [{"field": "length", "raw_value": "128", "unit": "mm"}]},
    )
    result = updated.json()["plan_edit"]
    assert "time_summary" not in result and "timing" not in result["operations"][0]
    old = client.get(f"{ready}/versions/{saved.json()['version']}").json()
    assert old["plan_edit"] == original


def test_callout_change_expires_thread_times_only(client, ready):
    assert save(client, ready, manual("threading"), manual("turning")).status_code == 200
    saved = record(client, ready)
    updated = client.patch(
        ready,
        headers=key(saved.headers["etag"]),
        json={"fields": [{"field": "thread", "raw_value": "M8"}]},
    )
    assert updated.status_code == 200, updated.text
    plan = updated.json()["plan_edit"]
    assert "timing" not in plan["operations"][0]
    assert plan["operations"][1]["timing"] == saved.json()["plan_edit"]["operations"][1]["timing"]
    assert plan["time_summary"]["timed_count"] == 1


def test_changed_register_or_lost_assignment_cannot_replace_a_saved_route(
    client, editable, monkeypatch
):
    from app import plan_edit

    card, request, machine = editable
    request["operations"][1]["calculation"] = INPUTS
    url = card + "/process-plan"
    initial = client.put(url, headers=key(client.get(card).headers["etag"]), json=request)
    assert initial.status_code == 200, initial.text
    saved = record(client, card)
    step = saved.json()["plan_edit"]["operations"][1]
    assert step["machine"] == machine and "calculation" in step and "timing" in step
    data = request_for(client.get(url).json())
    other = register(monkeypatch, second="34")
    params = {"equipment_version_id": other}
    assert "time_summary" not in client.get(url, params=params).json()
    headers = key(saved.headers["etag"])
    assert client.put(url + "/timing", headers=headers, json=data | params).status_code == 409
    monkeypatch.setattr(plan_edit, "candidate", lambda *args, **kwargs: None)
    stale = client.get(url).json()
    assert "timing" not in stale["operations"][1] and stale["time_summary"]["timed_count"] == 2
    assert (
        client.put(url + "/timing", headers=key(saved.headers["etag"]), json=data).status_code
        == 409
    )
    assert client.get(card).json() == saved.json()


def test_sole_register_can_be_pinned_without_losing_unassigned_calculation_or_times(
    client, ready, monkeypatch
):
    assert save(client, ready, manual("turning") | {"calculation": INPUTS}).status_code == 200
    before = record(client, ready).json()["plan_edit"]
    assert before["equipment_version_id"] is None
    version = register(monkeypatch)
    current = client.get(ready + "/process-plan").json()
    assert current["equipment_version_id"] == version
    assert current["time_summary"] == before["time_summary"]
    pinned = record(client, ready).json()["plan_edit"]
    assert pinned["equipment_version_id"] == version
    assert pinned["operations"] == before["operations"]


def test_invalidated_tool_does_not_disappear_when_resaving_times(client, ready, monkeypatch):
    from app import operation_tools
    from app.http import Problem

    drill = manual("drilling") | {"tools": [pick(10)]}
    assert save(client, ready, drill).status_code == 200
    snapshot = record(client, ready)
    url = ready + "/process-plan"
    data = request_for(client.get(url).json())

    def reject(*args):
        raise Problem(422, "invalid_selection", "Строка недоступна.")

    monkeypatch.setattr(operation_tools, "assign", reject)
    current = client.get(url).json()
    assert "time_summary" not in current and "timing" not in current["operations"][0]
    assert client.post(url + "/timing/preview", json=data).status_code == 409
    rejected = client.put(url + "/timing", headers=key(snapshot.headers["etag"]), json=data)
    assert rejected.status_code == 409
    assert client.get(ready).json() == snapshot.json()
