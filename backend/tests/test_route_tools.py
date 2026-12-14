"""Route-wide preview, explicit versioned commit, and deduplication by operation."""

from copy import deepcopy

import pytest
import test_engineering_api
import test_operation_tools
from test_inventory import key
from test_operation_tools import pick, save
from test_plan_edit import manual

draft = test_operation_tools.draft
ready = test_operation_tools.ready
route = test_engineering_api.route
PATH = "/process-plan/tools/suggestions"


def drill():
    return manual("drilling") | {"title": "Сверлить Ø5", "surface": "Отверстие Ø5"}


def query(client, card, **kw):
    plan = client.get(card + "/process-plan").json()
    return {
        "version": plan["version"],
        "equipment_version_id": plan["equipment_version_id"],
        "quantity": "2",
        "unit": "pcs",
    } | kw


def preview(client, card, **kw):
    response = client.post(card + PATH, json=query(client, card, **kw))
    assert response.status_code == 200, response.text
    return response.json()


def choice(item, n, quantity="2"):
    return {
        "operation_id": item["operation_id"],
        "transition_id": item["transition_id"],
        "row_id": f"r{n}",
        "quantity": quantity,
        "unit": "pcs",
    }


def apply(data, *values):
    return {k: data[k] for k in ("version", "equipment_version_id", "catalog_snapshot_id")} | {
        "confirmed": True,
        "selections": list(values),
    }


def test_read_only_then_confirm_and_replay(client, ready):
    cutter = manual("turning") | {"tools": [pick(15, "turning_tool")]}
    assert save(client, ready, cutter, drill(), manual()).is_success
    before = client.get(ready)
    data = preview(client, ready)
    existing, hit, skip = data["items"]
    assert existing["status"] == "assigned" and skip["status"] == "skip"
    assert hit["status"] == "matched" and hit["selected_row_id"] == "r10"
    assert hit["kind"] == "drill" and hit["diameter_mm"] == "5"
    assert hit["candidates"][0]["evidence_id"] == "stock-10"
    assert not any(t["row_id"] == "r12" for t in hit["candidates"])
    assert data["models"] == []
    assert before.json() == client.get(ready).json()
    payload = apply(data, choice(hit, 10))
    headers = key(before.headers["etag"])
    result = client.put(ready + PATH, json=payload, headers=headers)
    assert result.status_code == 200, result.text
    assert result.json()["version"] == data["version"] + 1
    assert client.put(ready + PATH, json=payload, headers=headers).json() == result.json()
    assert (
        client.put(ready + PATH, json=payload, headers=key(before.headers["etag"])).status_code
        == 412
    )
    plan = client.get(ready + "/process-plan").json()
    left, right, _ = plan["operations"]
    assert [t["row_id"] for t in left["tools"]] == ["r15"]
    assert [t["row_id"] for t in right["tools"]] == ["r10"]
    assert client.get(ready + "/history").json()["items"][0]["event_type"] == "plan_saved"
    assert preview(client, ready)["items"][1]["status"] == "assigned"


def test_whole_route_budget_and_untrusted_decisions(client, ready):
    assert save(client, ready, drill(), drill()).is_success
    before = client.get(ready)
    result = preview(client, ready)
    one, two = result["items"]
    assert [one["selected_row_id"], two["selected_row_id"]] == ["r10", None]
    assert two["reason"]
    for bad in [
        apply(result, choice(one, 12)),  # Ø50 instead of Ø5
        apply(result, choice(one, 14)),  # mill
        apply(result, choice(one, 13)),  # unreadable diameter
        apply(result, choice(one, 10), choice(two, 10)),  # 4 > 3
        apply(result, choice(one, 10), choice(one, 10)),
        apply(result, choice(one, 10) | {"transition_id": "absent"}),
        apply(result, choice(one, 10)) | {"catalog_snapshot_id": "foreign"},
        apply(result, choice(one, 10)) | {"confirmed": False},
        apply(result, choice(one, 10) | {"quantity": "0"}),
    ]:
        resp = client.put(ready + PATH, json=bad, headers=key(before.headers["etag"]))
        assert resp.status_code == 422, resp.text
        assert before.json() == client.get(ready).json()
    assert client.post(ready + PATH, json=query(client, ready, version=999)).status_code == 409
    assert client.post(ready + PATH, json=query(client, ready, quantity="0")).status_code == 422
    assert (
        client.post(ready + PATH, json=query(client, ready, unit="set")).json()["items"][0][
            "status"
        ]
        == "unavailable"
    )
    assert preview(client, ready, quantity="1")["items"][0]["status"] == "choice"
    result = client.put(
        ready + PATH, json=apply(result, choice(two, 10)), headers=key(before.headers["etag"])
    )
    assert result.is_success
    updated = preview(client, ready)["items"]
    assert updated[0]["selected_row_id"] is None
    assert not any(t["status"] == "candidate" for t in updated[0]["candidates"])


@pytest.mark.parametrize("saved", [True, False])
def test_one_tool_per_operation_can_supply_two_transitions(client, route, saved):
    card, url, inputs, ops = route
    if not saved:
        ops[0]["tools"] = []
        edit = client.put(
            url,
            json={"equipment_version_id": inputs["equipment_version_id"], "operations": ops},
            headers=key(client.get(card).headers["etag"]),
        )
        assert edit.is_success
        inputs["version"] = edit.json()["version"]
    for move in inputs["inputs"]["operations"][0]["transitions"]:
        move["tool_row_id"] = None
    test_engineering_api.commit(client, card, inputs)
    prev = client.get(card)
    data = preview(client, card, quantity="1")
    a, b, _ = data["items"]
    assert a["transition_id"] == "rough" and b["transition_id"] == "finish"
    assert all(t["candidates"][0]["row_id"] == "r15" for t in [a, b])
    request = apply(data, choice(a, 15, "1"), choice(b, 15, "1"))
    conflict = deepcopy(request)
    conflict["selections"][1]["quantity"] = "2"
    assert (
        client.put(card + PATH, json=conflict, headers=key(prev.headers["etag"])).status_code == 422
    )
    res = client.put(card + PATH, json=request, headers=key(prev.headers["etag"]))
    assert res.status_code == 200, res.text
    after = client.get(url).json()
    assert len(after["operations"][0]["tools"]) == 1
    transitions = after["engineering"]["inputs"]["operations"][0]["transitions"]
    assert all(t["tool_row_id"] == "r15" for t in transitions)
    assert [t["machine_evidence_id"] for t in transitions] == [ops[0]["machine_evidence_id"]] * 2
    assert preview(client, card)["items"][0]["status"] == "assigned"


def test_calc_is_removed_only_on_changed_operation(client, ready):
    from test_calculation_api import INPUTS

    before = save(
        client,
        ready,
        manual("drilling") | {"calculation": INPUTS | {"diameter_mm": "5"}},
        manual("turning") | {"calculation": INPUTS},
    )
    assert before.status_code == 200
    data = preview(client, ready)
    assert data["warnings"] and data["items"][0]["selected_row_id"] == "r10"
    confirmed = apply(data, choice(data["items"][0], 10))
    saved = client.put(ready + PATH, json=confirmed, headers=key(before.headers["etag"]))
    assert saved.status_code == 200, saved.text
    a, b = saved.json()["plan_edit"]["operations"]
    assert not a.get("calculation")
    assert b["calculation"] == before.json()["plan_edit"]["operations"][1]["calculation"]


def test_preview_only_on_current_card_and_local_fallback(client, draft, ready, monkeypatch):
    from app import tool_ranking

    monkeypatch.delenv("MODEL_SOCKET", raising=False)
    monkeypatch.delenv("EMBEDDING_SOCKET", raising=False)
    before = save(client, ready, drill())
    args = query(client, ready, quantity="1", use_models=True)
    data = client.post(ready + PATH, json=args)
    assert data.status_code == 200
    assert data.json()["warnings"] and not data.json()["models"]
    assert (
        client.post(
            (ready + PATH).replace(draft[0], "/api/v1/projects/other"), json=args
        ).status_code
        == 404
    )

    def changed(items):
        save(client, ready, manual("turning"))
        return [], []

    monkeypatch.setattr(tool_ranking, "refine", changed)
    assert client.post(ready + PATH, json=args).status_code == 409
    assert client.get(ready).json()["version"] == before.json()["version"] + 1
    client.cookies.clear()
    assert client.post(ready + PATH, json=args).status_code == 401


def test_tap_requires_one_confirmed_callout_and_exact_marking(client, ready):
    from app import worker

    saved = save(client, ready, manual("threading") | {"title": "Нарезать резьбу М5-6Н"})
    assert saved.status_code == 200
    initial = preview(client, ready)["items"][0]
    assert initial["status"] == "clarify" and not initial["candidates"]
    ref = next(
        f["proposed"]["evidence_ids"] for f in saved.json()["fields"] if f["field"] == "thread"
    )
    confirm = {"action": "confirm", "field": "thread", "value": "M5-6H", "evidence_ids": ref}
    response = client.post(
        ready + "/decisions", headers=key(saved.headers["etag"]), json={"items": [confirm]}
    )
    assert response.status_code == 202 and worker.run_once()
    data = preview(client, ready)
    item = data["items"][0]
    assert item["selected_row_id"] == "r16"
    assert item["candidates"][0]["drawing_evidence_id"] == ref[0]
    assert not any(t["row_id"] == "r17" for t in item["candidates"])
    assert (
        client.put(
            ready + PATH,
            json=apply(data, choice(item, 17)),
            headers=key(client.get(ready).headers["etag"]),
        ).status_code
        == 422
    )
    assert client.put(
        ready + PATH,
        json=apply(data, choice(item, 16)),
        headers=key(client.get(ready).headers["etag"]),
    ).is_success


def test_unsaved_route_preserves_its_order(client, ready):
    plan = client.get(ready + "/process-plan").json()
    preview_data = preview(client, ready, quantity="1")
    assert [r["operation_id"] for r in preview_data["items"]] == [
        s["id"] for s in plan["operations"]
    ]
    turning = next(item for item in preview_data["items"] if item["kind"] == "turning_tool")
    assert turning["status"] == "clarify" and not turning["selected_row_id"]
    response = client.put(
        ready + PATH,
        json=apply(preview_data, choice(turning, 15, "1")),
        headers=key(client.get(ready).headers["etag"]),
    )
    assert response.status_code == 200, response.text
    assert [s["id"] for s in response.json()["plan_edit"]["operations"]] == [
        s["id"] for s in plan["operations"]
    ]


def test_forbidden_tool_blocks_even_a_matching_diameter_and_manual_post(client, ready):
    from test_calculation_api import INPUTS

    before = save(
        client,
        ready,
        drill()
        | {"description": "Сверло Ø5 не применять.", "calculation": INPUTS | {"diameter_mm": "5"}},
    )
    assert before.status_code == 200
    data = preview(client, ready)
    item = data["items"][0]
    assert item["status"] == "clarify" and not item["candidates"]
    result = client.put(
        ready + PATH, json=apply(data, choice(item, 10)), headers=key(before.headers["etag"])
    )
    assert result.status_code == 422


def test_reamer_fit_and_forming_tap_are_checked_before_selection(client, draft):
    import test_process_api
    from test_inventory import AS_OF, workbook

    from app import worker
    from app.db import engine
    from app.inventory import import_snapshot

    with engine.begin() as db:
        test_process_api.provisional_fields(db, draft)
        import_snapshot(
            db,
            workbook(
                [
                    ("РАЗВЕРТКА Ф8 Н8, шт", 5),
                    ("РАЗВЕРТКА Ф8, шт", 8),
                    ("МЕТЧИК бесстружечный M5x0,8 6Н, шт", 3),
                ]
            ),
            AS_OF,
        )
    card = draft[1]
    cur = client.get(card)
    ref = next(
        f["proposed"]["evidence_ids"] for f in cur.json()["fields"] if f["field"] == "thread"
    )
    confirm = {"action": "confirm", "field": "thread", "value": "M5-6H", "evidence_ids": ref}
    response = client.post(
        card + "/decisions", headers=key(cur.headers["etag"]), json={"items": [confirm]}
    )
    assert response.status_code == 202 and worker.run_once()
    before = save(
        client,
        card,
        manual("drilling") | {"title": "Развернуть отверстие Ø8H7"},
        manual("threading") | {"title": "Нарезать резьбу М5-6Н"},
    )
    data = preview(client, card)
    bore, tap = data["items"]
    assert bore["status"] == "clarify" and tap["status"] == "clarify"
    assert not any(t["status"] == "candidate" for t in bore["candidates"])
    assert tap["candidates"][0]["row_id"] == "r12"
    for n in [10, 11]:
        result = client.put(
            card + PATH, json=apply(data, choice(bore, n)), headers=key(before.headers["etag"])
        )
        assert result.status_code == 422


def test_unknown_diameter_is_refined_and_checked_at_commit(client, ready):
    step = manual("milling") | {"title": "Фрезеровать паз", "surface": "Фланец Ø42"}
    before = save(client, ready, step, drill())
    offer = preview(client, ready)
    mill, known = offer["items"]
    assert mill["can_set_diameter"] and not mill["candidates"]
    assert not known["can_set_diameter"]
    override = {"operation_id": step["id"], "transition_id": None, "diameter_mm": "12.00"}
    for invalid in [
        [override, override],
        [override | {"diameter_mm": "0"}],
        [override | {"operation_id": known["operation_id"]}],
        [override | {"transition_id": "missing"}],
    ]:
        assert (
            client.post(ready + PATH, json=query(client, ready, diameters=invalid)).status_code
            == 422
        )
    assert (
        client.put(
            ready + PATH, json=apply(offer, choice(mill, 14)), headers=key(before.headers["etag"])
        ).status_code
        == 422
    )
    data = preview(client, ready, diameters=[override])
    best = data["items"][0]
    assert best["can_set_diameter"] and best["selected_row_id"] == "r14"
    payload = apply(data, choice(best, 14))
    for size in ["5", "12.5"]:
        bad = payload | {"diameters": [override | {"diameter_mm": size}]}
        assert (
            client.put(ready + PATH, json=bad, headers=key(before.headers["etag"])).status_code
            == 422
        )
    resp = client.put(
        ready + PATH, json=payload | {"diameters": [override]}, headers=key(before.headers["etag"])
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()["plan_edit"]["operations"][0]["tools"][0]
    assert result["row_id"] == "r14" and result["diameter_mm"] == "12"


def test_finalized_route_rejects_preview_and_apply(client, route):
    card, url, inputs, ops = route
    test_engineering_api.commit(client, card, inputs)
    current = test_engineering_api.timed(client, card, url)
    version = current["version"]
    final = client.post(
        url + "/finalize",
        headers=key(client.get(card).headers["etag"]),
        json={"version": version, "designation": "МК-007", "confirmed": True},
    )
    assert final.is_success, final.text
    data = query(client, card)
    assert client.post(card + PATH, json=data).status_code == 409
    step = {"operation_id": ops[0]["id"], "transition_id": "rough"}
    payload = apply(data | {"catalog_snapshot_id": "s15"}, choice(step, 15, "1"))
    result = client.put(card + PATH, json=payload, headers=key(client.get(card).headers["etag"]))
    assert result.status_code == 409
    assert client.get(card).json()["version"] == version + 1


def test_new_tool_selection_requires_route_owner(client, ready):
    from sqlalchemy import text

    from app.db import engine

    assert save(client, ready, drill()).is_success
    data = preview(client, ready)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE cards SET author_id='another' WHERE id=:card"),
            {"card": ready.split("/")[-1]},
        )
    payload = apply(data, choice(data["items"][0], 10))
    result = client.put(ready + PATH, json=payload, headers=key(client.get(ready).headers["etag"]))
    assert result.status_code == 403
    assert client.get(ready).json()["version"] == data["version"]
