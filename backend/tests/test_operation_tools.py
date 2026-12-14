"""FR-10–13. Cutting tools use pinned stock and exact operations, without reservations."""

import pytest
import test_process_api
from test_inventory import AS_OF, key, workbook
from test_plan_edit import edit, manual
from test_review import reading

draft = test_process_api.draft
STOCK = [
    ("СВЕРЛО Ф5,0х55, шт", 3),  # Row 10
    ("СВЕРЛО Ø5, шт", 1),
    ("СВЕРЛО Ф50, шт", 10),
    ("СВЕРЛО ABC-500, шт", 10),
    ("ФРЕЗА концевая Ф12, шт", 2),
    ("РЕЗЕЦ проходной 25х16, шт", 5),
    ("МЕТЧИК DC-1 М5-6Н, шт", 2),
    ("МЕТЧИК M52 6H, шт", 5),
    ("МЕТЧИК M5 DIN371, шт", 5),
    ("МЕТЧИК М5 6Н, компл", 5),
]
SEARCH = {"operation_kind": "drilling", "kind": "drill", "quantity": "2", "unit": "pcs"}


@pytest.fixture
def ready(draft):
    from app.db import engine
    from app.inventory import import_snapshot

    with engine.begin() as db:
        test_process_api.provisional_fields(db, draft)
        import_snapshot(db, workbook(STOCK), AS_OF)
    return draft[1]


def pick(n, kind="drill", quantity="2", **extra):
    return {
        "catalog_snapshot_id": "s15",
        "row_id": f"r{n}",
        "kind": kind,
        "quantity": quantity,
        "unit": "pcs",
        **extra,
    }


def save(client, card, *steps, headers=None):
    return client.put(
        card + "/process-plan",
        headers=headers or key(client.get(card).headers["etag"]),
        json={"equipment_version_id": None, "operations": list(steps)},
    )


def search(client, card, **filters):
    data = {"version": client.get(card).json()["version"], **SEARCH, **filters}
    response = client.post(card + "/process-plan/tools/search", json=data)
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def test_search_by_class_diameter_and_paged_units(client, ready):
    before = client.get(ready)
    page = search(client, ready, diameter_mm="5.00", limit=1)
    assert page["version"] == before.json()["version"]
    assert page["catalog_snapshot_id"] == "s15" and page["as_of"] == AS_OF.isoformat()
    (first,) = page["items"]
    assert first["row_id"] == "r10" and first["status"] == "candidate"
    assert first["available"] == "3" and first["quantity"] == "2" and first["diameter_mm"] == "5"
    assert first["drawing_evidence_id"] is None
    assert page["next_offset"] == 1 and page["total"] == 3
    assert page["counts"] == {"candidate": 1, "shortage": 1, "clarify": 1}
    filtered = search(client, ready, diameter_mm="5", status="shortage")
    assert filtered["counts"] == page["counts"] and filtered["total"] == 1
    assert [i["row_number"] for i in filtered["items"]] == [11]
    rest = search(client, ready, diameter_mm="5", offset=1)
    assert rest["next_offset"] is None
    assert {t["row_number"]: t["status"] for t in rest["items"]} == {11: "shortage", 13: "clarify"}
    assert next(t for t in rest["items"] if t["row_number"] == 11)["shortage"] == "1"
    for operation, kind, filters, row in [
        ("milling", "mill", {"diameter_mm": "12"}, 14),
        ("turning", "turning_tool", {"query": "проходной"}, 15),
    ]:
        (hit,) = search(client, ready, operation_kind=operation, kind=kind, **filters)["items"]
        assert hit["row_number"] == row and hit["status"] == "candidate"
        assert hit["raw_name"] == STOCK[row - 10][0]
    assert client.get(ready).json() == before.json()


def test_search_requires_published_stock_and_project_access(client, draft):
    from app.db import engine

    with engine.begin() as db:
        test_process_api.provisional_fields(db, draft)
    root, card, _ = draft
    url = card + "/process-plan/tools/search"
    query = SEARCH | {"version": client.get(card).json()["version"]}
    assert client.post(url, json=query).status_code == 422
    assert client.post(url.replace(root, "/api/v1/projects/other"), json=query).status_code == 404
    assert (
        client.post(url, json=query, headers={"Origin": "https://other.invalid"}).status_code == 403
    )
    client.cookies.clear()
    assert client.post(url, json=query).status_code == 401


def test_bad_filters_and_stale_version(client, ready):
    url = ready + "/process-plan/tools/search"
    query = SEARCH | {"version": client.get(ready).json()["version"]}
    response = client.post(url, json=query | {"version": query["version"] + 1})
    assert response.status_code == 409 and response.json()["error"]["code"] == "version_conflict"
    for change in (
        {"quantity": "0"},
        {"quantity": "1.5"},
        {"quantity": 1},
        {"kind": "mill"},
        {"operation_kind": "inspection"},
        {"diameter_mm": "0"},
        {"diameter_mm": "5.0.5"},
        {"operation_kind": "turning", "kind": "turning_tool", "diameter_mm": "5"},
        {"limit": 51},
        {"offset": -1},
        {"catalog_snapshot_id": "foreign"},
    ):
        assert client.post(url, json=query | change).status_code == 422


def test_cannot_forge_reclassify_or_overdraw_a_stock_position(client, ready):
    before = client.get(ready)
    step = manual("drilling")
    for item in (
        pick(10, raw_name="Подмена"),
        pick(10, catalog_snapshot_id="other"),
        pick(10, unit="set"),
        pick(10, quantity="0"),
        pick(10, diameter_mm="4"),
        pick(999),
        pick(11),
        pick(13, diameter_mm="5"),
        pick(14),
        pick(14, "mill"),
    ):
        rejected = save(client, ready, step | {"tools": [item]})
        assert rejected.status_code == 422, rejected.text
    for steps in (
        [step | {"tools": [pick(10), pick(10, quantity="1")]}],
        [step | {"tools": [pick(10)]}, manual("milling") | {"tools": [pick(10)]}],
    ):
        assert save(client, ready, *steps).status_code == 422
    assert client.get(ready).json() == before.json()


def test_shortage_counts_three_operations_before_rejecting(client, ready):
    steps = [manual("drilling") | {"tools": [pick(10)]} for _ in range(3)]
    response = save(client, ready, *steps)
    assert response.status_code == 422
    assert "нужно 6 шт." in response.json()["error"]["message"]


def test_selecting_a_callout_preserves_unrelated_cutters(client, draft, ready):
    from app import worker
    from app.db import engine

    with engine.begin() as db:
        test_process_api.provisional_fields(db, draft, threads=("М5-6Н", "М5-6Н"))
    plan = client.get(ready + "/process-plan").json()
    thread = next(step for step in plan["operations"] if step["kind"] == "threading")
    assert len(thread["evidence_ids"]) == 2
    cutter = manual("turning") | {"tools": [pick(15, "turning_tool")]}
    saved = save(client, ready, cutter, edit(thread, tools=[pick(10)]))
    assert saved.status_code == 200
    choice = {
        "action": "confirm",
        "field": "thread",
        "value": "M5-6H",
        "evidence_ids": thread["evidence_ids"][:1],
    }
    response = client.post(
        ready + "/decisions", headers=key(saved.headers["etag"]), json={"items": [choice]}
    )
    assert response.status_code == 202 and worker.run_once()
    turning, updated = client.get(ready + "/process-plan").json()["operations"]
    assert turning["tools"][0]["row_number"] == 15
    assert not updated["tools"] and updated["origin"] == "automatic"
    assert updated["title"] == "Обработка резьбы"


def test_manually_reviewed_unknown_part_keeps_tap_search_and_assignment_consistent(
    client, ready, draft
):
    from sqlalchemy import text

    from app import worker
    from app.db import engine

    with engine.begin() as db:
        db.execute(
            text("UPDATE documents SET drawing_layout='{}' WHERE version_id=:v"), {"v": draft[2]}
        )
    current = client.get(ready)
    ref = next(
        f["proposed"]["evidence_ids"] for f in current.json()["fields"] if f["field"] == "thread"
    )
    choice = {"action": "confirm", "field": "thread", "value": "M5-6H", "evidence_ids": ref}
    response = client.post(
        ready + "/decisions", headers=key(current.headers["etag"]), json={"items": [choice]}
    )
    assert response.status_code == 202 and worker.run_once()
    (operation,) = client.get(ready + "/process-plan").json()["operations"]
    assert operation["kind"] == "threading" and operation["evidence_ids"] == ref
    hit = search(client, ready, kind="tap", operation_kind="threading")["items"][0]
    saved = save(client, ready, manual("threading") | {"tools": [pick(hit["row_number"], "tap")]})
    assert saved.status_code == 200
    assert saved.json()["plan_edit"]["operations"][0]["tools"] == [hit]


def test_assign_reorder_clear_replay_and_preserve_sources(client, ready):
    url = ready + "/process-plan"
    tag = key(client.get(ready).headers["etag"])
    first = manual("drilling") | {"tools": [pick(10, diameter_mm="5")]}
    second = manual("milling") | {"tools": [pick(14, "mill"), pick(10, quantity="1")]}
    saved = save(client, ready, first, second, headers=tag)
    assert saved.status_code == 200, saved.text
    data = saved.json()
    plan = client.get(url).json()
    assert plan["operations"][1]["tools"] == data["plan_edit"]["operations"][1]["tools"]
    (tool,) = plan["operations"][0]["tools"]
    assert tool["raw_name"] == STOCK[0][0] and tool["evidence_id"] == "stock-10"
    assert tool["available"] == "3" and tool["quantity"] == "2"
    evidence = ready.split("/cards/")[0] + "/evidence/stock-10"
    assert client.get(evidence).json()["address"]["row_from"] == 10
    # A legacy editor submits no tools field. Keep the assignments on stable IDs.
    reordered = save(client, ready, edit(second), edit(first))
    assert reordered.status_code == 200
    assert reordered.json()["plan_edit"]["operations"][1]["tools"] == [tool]
    assert save(client, ready, first, second, headers=key(saved.headers["etag"])).status_code == 412
    clear = save(client, ready, first | {"tools": []}, second | {"tools": []})
    assert clear.status_code == 200
    assert save(client, ready, first, second, headers=tag).json() == data
    assert all(not op["tools"] for op in client.get(url).json()["operations"])
    old = client.get(f"{ready}/versions/{data['version']}").json()
    assert old["plan_edit"] == data["plan_edit"]
    assert client.get(evidence).json()["raw_text"].endswith("\t3")


def test_tap_belongs_to_single_confirmed_callout(client, ready):
    from app import worker

    args = {"operation_kind": "threading", "kind": "tap"}
    pending = search(client, ready, **args)
    assert pending["items"] == [] and pending["warning"]
    step = next(
        o
        for o in client.get(ready + "/process-plan").json()["operations"]
        if o["kind"] == "threading"
    )
    assign = edit(step, tools=[pick(16, "tap")])
    assert save(client, ready, assign).status_code == 422
    current = client.get(ready)
    proof = next(
        f["proposed"]["evidence_ids"] for f in current.json()["fields"] if f["field"] == "thread"
    )
    confirm = {"action": "confirm", "field": "thread", "value": "M5-6H", "evidence_ids": proof}
    response = client.post(
        ready + "/decisions", headers=key(current.headers["etag"]), json={"items": [confirm]}
    )
    assert response.status_code == 202 and worker.run_once()
    rows = search(client, ready, **args)["items"]
    assert {r["row_number"]: r["status"] for r in rows} == {16: "candidate", 18: "clarify"}
    assert search(client, ready, unit="set", **args)["items"][0]["row_number"] == 19
    for n in (17, 18, 19):
        rejected = save(client, ready, edit(step, tools=[pick(n, "tap")]))
        assert rejected.status_code == 422
    wrong_size = edit(step, tools=[pick(16, "tap", diameter_mm="6")])
    assert save(client, ready, wrong_size).status_code == 422
    saved = save(client, ready, edit(step, tools=[pick(16, "tap", diameter_mm="5")]))
    assert saved.status_code == 200
    (tool,) = saved.json()["plan_edit"]["operations"][0]["tools"]
    assert tool["drawing_evidence_id"] == proof[0] and tool["evidence_id"] == "stock-16"


@pytest.mark.parametrize("event", ["field", "execution", "extract"])
def test_new_drawing_inputs_invalidate_tool_assignments(client, ready, monkeypatch, event):
    from app import vision, worker

    step = manual("turning") | {"tools": [pick(15, "turning_tool")]}
    saved = save(client, ready, step)
    assert saved.status_code == 200, saved.text
    headers = key(saved.headers["etag"])
    if event == "extract":
        monkeypatch.setattr(vision, "extract", lambda *a, **kw: [reading("mass", "4", "kg")])
        response = client.post(
            ready + "/extractions",
            headers=headers,
            json={"document_version_id": saved.json()["drawing_version_id"], "pages": [1]},
        )
        assert response.status_code == 202 and worker.run_once()
        assert client.get(response.headers["location"]).json()["status"] == "succeeded"
    else:
        changes = (
            {"execution": "04", "figure": "3"}
            if event == "execution"
            else {"fields": [{"field": "length", "unit": "mm", "raw_value": "128"}]}
        )
        assert client.patch(ready, headers=headers, json=changes).status_code == 200
    current = client.get(ready).json()["plan_edit"]
    if event == "execution":
        assert current is None
    else:
        assert current["operations"][0]["tools"] == []
    assert (
        saved.json()["plan_edit"]
        == client.get(f"{ready}/versions/{saved.json()['version']}").json()["plan_edit"]
    )
