"""Operation stock and engineering transitions must retain their own thread groups."""

from copy import deepcopy

import pytest
import test_process_api
from test_engineering_api import commit, version
from test_inventory import AS_OF, key, workbook
from test_operation_tools import pick, save, search
from test_plan_edit import manual
from test_route_tools import PATH, apply, choice, preview

from app import tool_needs

draft = test_process_api.draft


def group(i, value, confirmed=True):
    return {
        "evidence_id": f"field-{i}",
        "surface_evidence_id": f"mark-{i}",
        "value": value,
        "raw_text": value,
        "confirmed": confirmed,
        "count": None,
    }


def test_group_identity_takes_priority_over_text_or_position_in_list():
    groups = [group(1, "M8-6H"), group(2, "М8-6Н", False), group(3, "M8x1-7H")]
    thread = {"thread_groups": groups}
    step = {"id": "op", "kind": "threading"}
    move = {"id": "a", "method": "tapping", "title": "Нарезать резьбу"}

    def need(source, label="М8-6Н", **values):
        surface = {"kind": "inner", "nominal_mm": "8", "name": label, "evidence_id": source}
        return tool_needs.tap_requirement(step, move | values, surface, thread, [])

    assert need("mark-1").drawing_evidence_id == "field-1"
    assert need("field-1", "").drawing_evidence_id == "field-1"
    assert "группу 2" in need("mark-2").reason
    assert need(None).status == "clarify"  # Unconfirmed duplicates also count.
    assert need("foreign").status == "clarify"
    assert need("mark-1", "М8-7Н").status == "clarify"
    assert need("mark-1", mode={"diameter_mm": "10"}).status == "clarify"
    assert need("mark-3", "М8×1-7Н", mode={"pitch_mm": "0.75"}).status == "clarify"
    assert need(None, "М8×1-7Н").drawing_evidence_id == "field-3"
    assert need(None, "").status == "clarify"
    assert need("mark-3", "Наружная резьба").status == "clarify"
    op = step | {"title": "Нарезать резьбу М8×1-7Н"}
    assert tool_needs.tap_requirement(op, {}, {}, thread, []).drawing_evidence_id == "field-3"
    assert (
        tool_needs.tap_requirement(op | {"evidence_ids": ["field-1"]}, {}, {}, thread, []).status
        == "clarify"
    )
    assert (
        tool_needs.tap_requirement(
            step | {"evidence_ids": ["mark-1"]}, {}, {}, thread, []
        ).drawing_evidence_id
        == "field-1"
    )
    groups.reverse()
    assert need("mark-1").drawing_evidence_id == "field-1"


def persist(db, drawing, groups):
    from app.thread_groups import summarize

    field = {"field": "thread", "thread_groups": groups}
    summarize(field)
    test_process_api.set_readings(db, drawing, "housing", [field])


@pytest.fixture
def grouped(draft):
    """Provide the reviewed plan inputs, using real local PDF links and warehouse rows."""
    from app import evidence
    from app.db import engine
    from app.inventory import import_snapshot

    root, card, drawing = draft
    groups = [group(1, "М5-6Н"), group(2, "M8-7H"), group(3, "M5-6H")]
    with engine.begin() as db:
        import_snapshot(db, workbook([("МЕТЧИК М5-6Н, шт", 1), ("МЕТЧИК М8-7Н, шт", 3)]), AS_OF)
        for i, g in enumerate(groups):
            area = evidence.EvidenceInput(
                address={"type": "pdf", "page": 1, "bbox": [0.1 + i * 0.2, 0.2, 0.1, 0.1]},
                execution="03",
                figure="2",
            )
            for name in ("evidence_id", "surface_evidence_id"):
                g[name] = evidence.insert(db, root.split("/")[-1], drawing, area, g["value"])["id"]
        persist(db, drawing, groups)
    return card, groups


def test_manual_tap_search_requires_its_group_and_preserves_choice(client, grouped, draft):
    from app.db import engine

    card, groups = grouped
    source = groups[1]["evidence_id"]
    kwargs = {"operation_kind": "threading", "kind": "tap", "quantity": "1"}
    assert search(client, card, **kwargs)["warning"]
    assert not search(client, card, **kwargs, drawing_evidence_id="unknown")["items"]
    (hit,) = search(client, card, **kwargs, drawing_evidence_id=source)["items"]
    assert (hit["row_number"], hit["drawing_evidence_id"]) == (11, source)
    assert search(client, card, **kwargs, drawing_evidence_id=groups[1]["surface_evidence_id"])[
        "items"
    ] == [hit]
    step = manual("threading")
    tool = pick(11, "tap", "1", drawing_evidence_id=source)
    for bad in (None, "foreign", groups[0]["evidence_id"]):
        changed = tool | {"drawing_evidence_id": bad}
        assert save(client, card, step | {"tools": [changed]}).status_code == 422
    mismatch = step | {"title": "Нарезать М5-6Н", "tools": [tool]}
    assert save(client, card, mismatch).status_code == 422
    assert save(client, card, step | {"tools": [tool]}).is_success
    assert save(client, card, step | {"title": "Проверка сохранённой группы"}).is_success
    (op,) = client.get(card + "/process-plan").json()["operations"]
    assert op["tools"][0]["drawing_evidence_id"] == source
    groups[1]["confirmed"] = False
    with engine.begin() as db:
        persist(db, draft[2], groups)
    assert not search(client, card, **kwargs, drawing_evidence_id=source)["items"]
    assert save(client, card, step | {"tools": [tool]}).status_code == 422


def test_unconfirmed_group_never_borrows_identical_tap_or_stale_assignment(client, grouped, draft):
    from app.db import engine

    card, groups = grouped
    make_route(client, card, groups)
    steps = preview(client, card, quantity="1")
    a, _, _ = steps["items"]
    assert client.put(
        card + PATH, json=apply(steps, choice(a, 10, "1")), headers=version(client, card)
    ).is_success
    groups[0]["confirmed"] = False
    with engine.begin() as db:
        persist(db, draft[2], groups)
    # The third group has the same marking, but cannot take ownership of the old pick.
    plan = client.get(card + "/process-plan").json()
    assert not plan["operations"][0]["tools"]
    assert plan["warnings"]
    assert not search(
        client,
        card,
        kind="tap",
        operation_kind="threading",
        drawing_evidence_id=groups[0]["evidence_id"],
        quantity="1",
    )["items"]
    assert search(
        client,
        card,
        kind="tap",
        operation_kind="threading",
        drawing_evidence_id=groups[2]["evidence_id"],
        quantity="1",
    )["items"]


def make_route(client, card, groups):
    step = manual("threading")
    before = save(client, card, step)
    assert before.status_code == 200
    operation = {"id": step["id"], "shop": "2", "station": "1", "code": "11", "transitions": []}
    inputs = {"surfaces": [], "operations": [operation]}
    for i, (g, size) in enumerate(zip(groups, ["5", "8", "5"], strict=True)):
        inputs["surfaces"].append(
            {
                "id": f"face{i}",
                "name": g["value"],
                "kind": "inner",
                "axis": "local",
                "nominal_mm": size,
                "lower_mm": None,
                "upper_mm": None,
                "source": "Чертёж, лист 1",
                "evidence_id": g["surface_evidence_id"],
            }
        )
        operation["transitions"].append(
            {
                "id": f"move{i}",
                "title": "Нарезать резьбу",
                "setup": "А",
                "surface_id": f"face{i}",
                "method": "tapping",
            }
        )
    commit(
        client,
        card,
        {"version": before.json()["version"], "equipment_version_id": None, "inputs": inputs},
    )


@pytest.mark.parametrize("separate", [False, True])
def test_shared_tap_keeps_per_transition_sources_and_blocks_cross_group(client, grouped, separate):
    card, groups = grouped
    make_route(client, card, groups)
    steps = preview(client, card, quantity="1")
    a, b, c = steps["items"]
    assert [item["selected_row_id"] for item in (a, b, c)] == ["r10", "r11", "r10"]
    refs = [g["evidence_id"] for g in groups]
    assert [i["candidates"][0]["drawing_evidence_id"] for i in (a, b, c)] == refs
    assert all(f"Группа {n}" in i["reason"] for n, i in enumerate((a, b, c), 1))

    def put(*picks):
        return client.put(card + PATH, json=apply(steps, *picks), headers=version(client, card))

    # A row compatible with one group may not be forced onto another via the same operation.
    assert put(choice(a, 10, "1"), choice(b, 10, "1")).status_code == 422
    if separate:
        assert put(choice(a, 10, "1")).is_success
        steps = preview(client, card, quantity="1")
        _, b, c = steps["items"]
        assert c["candidates"][0]["drawing_evidence_id"] == refs[2]
        result = put(choice(b, 11, "1"), choice(c, 10, "1"))
    else:
        result = put(choice(a, 10, "1"), choice(b, 11, "1"), choice(c, 10, "1"))
    assert result.status_code == 200, result.text
    plan = client.get(card + "/process-plan").json()
    assert len(plan["operations"][0]["tools"]) == 2
    transitions = plan["engineering"]["operations"][0]["transitions"]
    assert [t["tool"]["drawing_evidence_id"] for t in transitions] == refs
    # Direct edits have exactly the same eligibility checks as bulk assignments.
    bad = deepcopy(plan["engineering"]["inputs"])
    bad["operations"][0]["transitions"][1]["tool_row_id"] = "r10"
    response = client.put(
        card + "/process-plan/engineering",
        headers=key(client.get(card).headers["etag"]),
        json={"version": plan["version"], "equipment_version_id": None, "inputs": bad},
    )
    assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_selection"
    assert client.get(card).json()["version"] == plan["version"]


def test_group_correction_preserves_unrelated_geometry_and_all_step_titles(client, grouped):
    from app import worker

    card, groups = grouped
    make_route(client, card, groups)
    old = client.get(card).json()
    for value, expected in (("M5-6H", 3), ("M6-6H", 2)):
        current = client.get(card)
        correction = {
            "field": "thread",
            "action": "correct",
            "value": value,
            "reason": "Размер сверен по разрезу",
            "evidence_ids": [groups[0]["evidence_id"]],
        }
        response = client.post(
            card + "/decisions", json={"items": [correction]}, headers=version(client, card)
        )
        assert response.status_code == 202, response.text
        assert worker.run_once()
        plan = client.get(card + "/process-plan").json()
        data = plan["engineering"]["inputs"]
        assert len(data["surfaces"]) == expected
        assert len(data["operations"][0]["transitions"]) == 3
        assert data["operations"][0]["transitions"][1]["surface_id"] == "face1"
        assert client.get(card + "/versions/" + str(current.json()["version"])).is_success
    assert data["operations"][0]["transitions"][0]["surface_id"] is None
    assert (
        client.get(card + "/versions/" + str(old["version"])).json()["plan_edit"]
        == old["plan_edit"]
    )
