"""Operation calculations belong to a saved reviewed route, never to the model."""

import pytest
import test_operation_tools
import test_plan_edit
import test_process_api
from test_inventory import key
from test_operation_tools import pick, save
from test_plan_edit import edit, manual, register

draft = test_plan_edit.draft
ready = test_operation_tools.ready
editable = test_plan_edit.editable

INPUTS = {
    "diameter_mm": "20",
    "length_mm": "25",
    "approach_mm": "1",
    "overrun_mm": "2",
    "count": 2,
    "feed_mm_rev": "0.2",
    "base_speed_m_min": "60",
    "regime_source": "Учебная таблица, с. 5",
    "geometry_source": "Эскиз на листе 1",
    "factors": [],
}


@pytest.mark.parametrize("kind", ["turning", "drilling"])
def test_preview_matches_saved_snapshot_and_is_read_only(client, ready, kind):
    before = client.get(ready)
    version = before.json()["version"]
    url = ready + "/process-plan"
    body = {"version": version, "kind": kind, "inputs": INPUTS}
    preview = client.post(url + "/calculation", json=body)
    assert preview.status_code == 200, preview.text
    assert "no-store" in preview.headers["cache-control"]
    assert preview.json()["version"] == version
    result = preview.json()["calculation"]
    assert result["kind"] == kind and result["profile"] == "machining-1"
    assert result["inputs"]["regime_source"] == INPUTS["regime_source"]
    assert result["lines"] and result["time_min"]
    assert client.get(ready).json() == before.json()
    assert len(client.get(ready + "/history").json()["items"]) == 1

    step = manual(kind) | {"calculation": INPUTS}
    headers = key(before.headers["etag"])
    saved = save(client, ready, step, headers=headers)
    assert saved.status_code == 200, saved.text
    snapshot = saved.json()
    assert snapshot["version"] == version + 1
    assert snapshot["input_version"] == before.json()["input_version"]
    assert snapshot["plan_edit"]["operations"][0]["calculation"] == result
    assert client.get(url).json()["operations"][0]["calculation"] == result
    assert client.post(url + "/calculation", json=body).status_code == 409
    assert save(client, ready, step, headers=key(before.headers["etag"])).status_code == 412
    assert save(client, ready, edit(step), headers=headers).status_code == 409
    assert save(client, ready, step, headers=headers).json() == snapshot
    history = client.get(ready + "/history").json()["items"]
    assert len(history) == 2 and history[0]["event_type"] == "plan_saved"
    assert "расч" in history[0]["reason"].lower()


def test_preview_stage_scope_and_validation(client, draft):
    from app.db import engine

    root, card, _ = draft
    url = card + "/process-plan/calculation"
    body = {"version": client.get(card).json()["version"], "kind": "turning", "inputs": INPUTS}
    assert client.post(url, json=body).status_code == 409
    with engine.begin() as db:
        test_process_api.provisional_fields(db, draft)
    assert client.post(url.replace(root, "/api/v1/projects/other"), json=body).status_code == 404
    assert (
        client.post(url, json=body, headers={"Origin": "https://other.invalid"}).status_code == 403
    )
    for bad in (
        {"kind": "milling"},
        {"version": True},
        {"inputs": INPUTS | {"rpm": "1000"}},
        {"inputs": INPUTS | {"regime_source": "  "}},
    ):
        assert client.post(url, json=body | bad).status_code == 422
    client.cookies.clear()
    assert client.post(url, json=body).status_code == 401


def test_scan_links_require_the_matching_successful_handbook(client, ready, monkeypatch):
    import test_handbook_api
    from sqlalchemy import text

    from app import djvu, machining
    from app.db import engine
    from app.handbook import import_handbook

    url = ready + "/process-plan"
    monkeypatch.setattr(djvu, "inspect_book", lambda _: 256)
    monkeypatch.setattr(djvu, "render_page", lambda *_: test_handbook_api.scan(1))
    version, _ = import_handbook(test_handbook_api.DATA, "example.djvu")
    assert client.get(url).json()["calculation_handbook_id"] is None
    with engine.begin() as db:
        params = {"sha": machining.BOOK_SHA, "version": version}
        db.execute(text("UPDATE documents SET sha256=:sha WHERE version_id=:version"), params)
    assert client.get(url).json()["calculation_handbook_id"] == version
    with engine.begin() as db:
        assert machining.handbook_id(db, "other") is None
        db.execute(text("UPDATE jobs SET status='failed' WHERE version_id=:version"), params)
    assert client.get(url).json()["calculation_handbook_id"] is None


def test_reorder_legacy_editor_and_explicit_clear_keep_history(client, ready):
    first, second = manual("turning"), manual("drilling")
    saved = save(client, ready, first | {"calculation": INPUTS}, second).json()
    original = saved["plan_edit"]["operations"][0]["calculation"]
    moved = save(client, ready, second, first).json()["plan_edit"]["operations"]
    assert not moved[0].get("calculation")
    assert moved[1]["calculation"] == original
    assert moved[1]["number"] == "010"
    cleared = save(client, ready, first | {"calculation": None}).json()
    assert not cleared["plan_edit"]["operations"][0].get("calculation")
    assert not client.get(ready + "/process-plan").json()["operations"][0].get("calculation")
    historic = client.get(f"{ready}/versions/{saved['version']}").json()
    assert historic["plan_edit"] == saved["plan_edit"]


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "drilling"},
        {"surface": "Другой участок"},
        {"description": "Изменить переход."},
        {"tools": [pick(15, "turning_tool")]},
    ],
)
def test_changed_operation_discards_calculation_without_explicit_recalculation(
    client, ready, change
):
    step = manual("turning")
    assert save(client, ready, step | {"calculation": INPUTS}).status_code == 200
    changed = save(client, ready, step | change)
    assert changed.status_code == 200, changed.text
    assert not changed.json()["plan_edit"]["operations"][0].get("calculation")


def test_incompatible_drill_and_forged_result_cannot_write_partial_route(client, ready):
    before = client.get(ready).json()
    step = manual("drilling") | {"tools": [pick(10), pick(12)]}
    for invalid in (
        step | {"calculation": INPUTS},
        manual("turning") | {"calculation": INPUTS | {"time_min": "0"}},
        manual("inspection") | {"calculation": INPUTS},
    ):
        response = save(client, ready, manual(), invalid)
        assert response.status_code == 422, response.text
        assert client.get(ready).json() == before
    saved = save(client, ready, step | {"calculation": INPUTS | {"diameter_mm": "5.00"}})
    assert saved.status_code == 200, saved.text
    different = save(client, ready, step | {"tools": [pick(12)]})
    assert not different.json()["plan_edit"]["operations"][0].get("calculation")


def test_calculation_without_assignments_expires_on_drawing_change(client, ready):
    step = manual("turning") | {"calculation": INPUTS}
    saved = save(client, ready, step)
    batch = client.patch(ready, headers=key(saved.headers["etag"]), json={"batch_size": 5})
    assert batch.json()["plan_edit"] == saved.json()["plan_edit"]
    changed = client.patch(
        ready,
        headers=key(batch.headers["etag"]),
        json={"fields": [{"field": "length", "raw_value": "128", "unit": "mm"}]},
    )
    assert changed.status_code == 200
    assert not changed.json()["plan_edit"]["operations"][0].get("calculation")
    historic = client.get(f"{ready}/versions/{saved.json()['version']}").json()
    assert historic["plan_edit"] == saved.json()["plan_edit"]


@pytest.mark.parametrize("name,value", [("length_mm", "451.001"), ("diameter_mm", "150.001")])
def test_turning_geometry_respects_known_machine_limits(client, editable, monkeypatch, name, value):
    from app import machines

    read = machines._read
    monkeypatch.setattr(machines, "_read", lambda row: read(row) | {"diameter_mm": "150"})
    card, request, _ = editable
    url = card + "/process-plan"
    before = client.get(card)
    step = request["operations"][1]
    step["calculation"] = INPUTS | {name: value}
    bad = client.put(url, json=request, headers=key(before.headers["etag"]))
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_selection"
    assert client.get(card).json() == before.json()
    step["calculation"] = INPUTS | {"diameter_mm": "150", "length_mm": "451"}
    assert client.put(url, json=request, headers=key(before.headers["etag"])).status_code == 200


def test_register_comparison_hides_calculation_without_overwriting_it(
    client, editable, monkeypatch
):
    card, request, _ = editable
    url = card + "/process-plan"
    op = request["operations"][1]
    op["calculation"] = INPUTS
    saved = client.put(url, json=request, headers=key(client.get(card).headers["etag"]))
    assert saved.status_code == 200, saved.text
    other = register(monkeypatch, second="34")
    from_other = client.get(url, params={"equipment_version_id": other}).json()
    assert not from_other["operations"][1].get("calculation")
    original = client.get(url).json()["operations"][1]
    assert original["calculation"] == saved.json()["plan_edit"]["operations"][1]["calculation"]
    op.pop("calculation")
    op["machine_evidence_id"] = None
    cleared = client.put(url, json=request, headers=key(saved.headers["etag"]))
    assert not cleared.json()["plan_edit"]["operations"][1].get("calculation")


def test_unassigned_calculation_survives_default_register_and_stays_out_of_model(
    client, editable, monkeypatch
):
    from app import plan_model

    card, _, _ = editable
    url = card + "/process-plan"
    automatic = next(
        step for step in client.get(url).json()["operations"] if step["kind"] == "turning"
    )
    saved = save(client, card, edit(automatic, calculation=INPUTS))
    assert saved.status_code == 200
    (step,) = client.get(url).json()["operations"]
    assert step["origin"] == "automatic" and step["calculation"]["kind"] == "turning"

    def propose(plan):
        assert "calculation" not in plan["operations"][0]
        assert INPUTS["regime_source"] not in str(plan)
        return plan_model.fallback(plan)

    monkeypatch.setattr(plan_model, "propose", propose)
    result = client.post(url + "/proposal", json={"version": saved.json()["version"]})
    assert result.status_code == 200


def test_invalidated_stock_cannot_display_saved_calculation(client, ready, monkeypatch):
    from app import operation_tools
    from app.http import Problem

    assigned = manual("drilling") | {
        "tools": [pick(10)],
        "calculation": INPUTS | {"diameter_mm": "5"},
    }
    saved = save(client, ready, assigned)
    assert saved.status_code == 200

    def reject(*args):
        raise Problem(422, "invalid_selection", "Складская строка недоступна.")

    monkeypatch.setattr(operation_tools, "assign", reject)
    (step,) = client.get(ready + "/process-plan").json()["operations"]
    assert not step["tools"] and not step.get("calculation")
    assert client.get(ready).json() == saved.json()
