"""Route work, time studies and educational release share an immutable passport revision."""

import json

import pytest
import test_operation_tools
from sqlalchemy import text
from test_inventory import key
from test_operation_tools import pick, save
from test_plan_edit import manual, register
from test_timing import custom

draft = test_operation_tools.draft
ready = test_operation_tools.ready


def version(client, card):
    return key(client.get(card).headers["etag"])


def hand(tid):
    return {
        "id": tid,
        "method": "manual",
        "setup": "А",
        "title": "Проверить размеры",
        "manual_min": "0.5",
        "manual_source": "Ведомость, с. 11",
    }


def cut(tid, diameter, speed, machine):
    return {
        "id": tid,
        "method": "turning",
        "setup": "А",
        "title": "Обточить шейку",
        "surface_id": "face",
        "machine_evidence_id": machine,
        "tool_row_id": "r15",
        "allowance": {
            "per_side_mm": "1",
            "lower_mm": "0",
            "upper_mm": "0",
            "source": "Карта 3, с. 1",
        },
        "mode": {
            "diameter_mm": str(diameter),
            "length_mm": "100",
            "approach_mm": "0",
            "overrun_mm": "0",
            "count": 1,
            "speed_m_min": "100",
            "selected_rpm": str(speed),
            "feed_mm_rev": "0.2",
            "source": "Паспорт 13, с. 1",
        },
    }


@pytest.fixture
def route(client, ready, monkeypatch):
    from app.db import engine

    before = client.get(ready).json()
    fields = before["fields"]
    for field in fields:
        field["accepted"] = field["proposed"]
        field["confirmed"] = True
    eid = fields[0]["accepted"]["evidence_ids"][0]
    with engine.begin() as db:
        db.execute(
            text("UPDATE cards SET fields=:fields,batch_size=25 WHERE id=:card"),
            {"fields": json.dumps(fields), "card": before["id"]},
        )
    reg = register(monkeypatch)
    url = ready + "/process-plan"
    machine = next(
        m["evidence_id"]
        for op in client.get(url).json()["operations"]
        if op["kind"] == "turning"
        for m in op["machines"]
        if m["status"] == "candidate"
    )
    ops = [
        manual("turning")
        | {
            "title": "Обточить",
            "tools": [pick(15, "turning_tool", quantity="1")],
            "machine_evidence_id": machine,
        },
        manual(),
    ]
    saved = client.put(
        url, json={"equipment_version_id": reg, "operations": ops}, headers=version(client, ready)
    )
    assert saved.status_code == 200, saved.text
    data = {
        "version": saved.json()["version"],
        "equipment_version_id": reg,
        "inputs": {
            "blank": {
                "shape": "round",
                "material": "Сталь",
                "length_mm": "125",
                "density_kg_m3": "7850",
                "source": "Таблица 1",
            },
            "surfaces": [
                {
                    "id": "face",
                    "name": "Шейка",
                    "kind": "outer",
                    "axis": "diameter",
                    "nominal_mm": "40",
                    "lower_mm": "0",
                    "upper_mm": "0",
                    "source": "Чертёж, лист 1",
                    "evidence_id": eid,
                }
            ],
            "operations": [
                {
                    "id": ops[0]["id"],
                    "shop": "2",
                    "station": "10",
                    "code": "4100",
                    "transitions": [
                        cut("rough", 44, 500, machine),
                        cut("finish", 42, 625, machine),
                    ],
                },
                {
                    "id": ops[1]["id"],
                    "shop": "2",
                    "station": "11",
                    "code": "0200",
                    "transitions": [hand("check")],
                },
            ],
        },
    }
    return ready, url, data, ops


def commit(client, card, data):
    result = client.put(
        card + "/process-plan/engineering", json=data, headers=version(client, card)
    )
    assert result.status_code == 200, result.text
    return result.json()


def timed(client, card, url):
    plan = client.get(url).json()
    data = {
        "version": plan["version"],
        "equipment_version_id": plan["equipment_version_id"],
        "operations": [
            {
                "id": s["id"],
                "items": [
                    custom("auxiliary", "0.5"),
                    custom("service_rest", "10", "percent"),
                    custom("setup_total", "7"),
                ],
            }
            for s in plan["operations"]
        ],
    }
    response = client.put(url + "/timing", json=data, headers=version(client, card))
    assert response.status_code == 200, response.text
    return response.json()


def test_reverse_chain_binds_current_resources_and_does_not_double_count(client, route):
    card, url, data, _ops = route
    before = client.get(card)
    preview = client.post(url + "/engineering/preview", json=data)
    assert preview.status_code == 200, preview.text
    result = preview.json()
    assert result["surfaces"][0]["initial_mm"] == "44"
    assert result["blank"]["dimensions"]["diameter_mm"] == "44"
    assert [t["allowance"]["after_mm"] for t in result["operations"][0]["transitions"]] == [
        "42",
        "40",
    ]
    assert result["operations"][0]["basic_min"] == "1.8"
    for t in result["operations"][0]["transitions"]:
        assert t["machine"]["row_number"] == "61" and t["tool"]["row_id"] == "r15"
    assert client.get(card).json() == before.json()
    h = version(client, card)
    response = client.put(url + "/engineering", json=data, headers=h)
    assert response.status_code == 200
    assert client.put(url + "/engineering", json=data, headers=h).json() == response.json()
    assert (
        client.put(url + "/engineering", json=data, headers=key(before.headers["etag"])).status_code
        == 412
    )
    assert client.post(url + "/engineering/preview", json=data).status_code == 409
    plan = client.get(url).json()
    assert plan["engineering"] == result
    assert plan["operations"][0]["transition_time_min"] == "1.8"
    assert not plan["route_check"]["complete"]
    updated = timed(client, card, url)
    assert updated["plan_edit"]["operations"][0]["timing"]["basic_min"] == "1.8"
    assert updated["plan_edit"]["time_summary"]["batch_min"] == "104.75"
    assert updated["plan_edit"]["engineering"] == result
    data["version"] = updated["version"]
    data["inputs"]["operations"][0]["transitions"][0]["mode"]["selected_rpm"] = "400"
    changed = commit(client, card, data)["plan_edit"]
    assert "timing" not in changed["operations"][0]
    assert "timing" in changed["operations"][1]
    assert changed["operations"][0]["transition_time_min"] == "2.05"
    assert (
        client.get(card + "/versions/" + str(updated["version"])).json()["plan_edit"]
        == updated["plan_edit"]
    )


@pytest.mark.parametrize(
    "change",
    [
        {"tool_row_id": "r10"},
        {"machine_evidence_id": "unknown"},
        {"surface_id": "other"},
        {"time_min": "2"},
        {"method": "milling"},
        {"id": "finish"},
    ],
)
def test_wrong_or_forged_transition_rejected_atomically(client, route, change):
    card, url, data, _ = route
    before = client.get(card)
    data["inputs"]["operations"][0]["transitions"][0].update(change)
    assert (
        client.put(url + "/engineering", headers=version(client, card), json=data).status_code
        == 422
    )
    assert client.get(card).json() == before.json()


def test_surface_must_use_current_drawing_and_version(client, route):
    card, url, data, _ = route
    data["inputs"]["surfaces"][0]["evidence_id"] = data["inputs"]["operations"][0]["transitions"][
        0
    ]["machine_evidence_id"]
    assert client.post(url + "/engineering/preview", json=data).status_code == 422
    assert (
        client.post(
            url.replace(card.split("/")[4], "other") + "/engineering/preview", json=data
        ).status_code
        == 404
    )
    client.cookies.clear()
    assert client.post(url + "/engineering/preview", json=data).status_code == 401
    assert (
        client.get(url + "/route-card.pdf", params={"version": data["version"]}).status_code == 401
    )


def test_incomplete_plan_is_a_draft_and_never_uses_an_arbitrary_basic_time(client, route):
    card, url, data, _ = route
    transition = data["inputs"]["operations"][0]["transitions"][0]
    transition.pop("mode")
    transition.pop("tool_row_id")
    saved = commit(client, card, data)
    plan = client.get(url).json()
    assert not plan["route_check"]["complete"] and plan["route_check"]["issues"]
    assert not plan["engineering"]["complete"]
    assert plan["operations"][0].get("transition_time_min") is None
    assert (
        client.post(
            url + "/finalize",
            headers=version(client, card),
            json={"version": saved["version"], "designation": "МК-01", "confirmed": True},
        ).status_code
        == 409
    )
    assert not client.get(card).json()["plan_edit"].get("finalization")


@pytest.mark.parametrize("length", ["50", "452"])
def test_review_checks_the_actual_stock_length(client, route, length):
    card, url, data, _ = route
    data["inputs"]["blank"]["length_mm"] = length
    commit(client, card, data)
    timed(client, card, url)
    check = client.get(url).json()["route_check"]
    assert not check["complete"]
    assert any("заготовк" in i["message"] for i in check["issues"])


def test_control_alone_is_not_a_complete_manufacturing_route(client, route):
    card, url, data, ops = route
    saved = save(client, card, ops[-1])
    assert saved.status_code == 200
    data["version"] = saved.json()["version"]
    data["inputs"] = {
        "blank": None,
        "surfaces": [],
        "operations": data["inputs"]["operations"][-1:],
    }
    commit(client, card, data)
    timed(client, card, url)
    check = client.get(url).json()["route_check"]
    assert not check["complete"] and any("обработк" in i["message"] for i in check["issues"])


def test_reorder_rebuilds_chains_but_never_leaks_them_to_a_model(client, route, monkeypatch):
    from app import plan_model

    card, url, data, ops = route
    commit(client, card, data)
    timed(client, card, url)
    plan = client.get(url).json()

    def propose(source):
        assert not {"engineering", "route_check", "time_summary", "finalization"}.intersection(
            source
        )
        assert "transition_basis" not in str(source)
        assert "Паспорт 13" not in str(source)
        return plan_model.fallback(source)

    monkeypatch.setattr(plan_model, "propose", propose)
    assert client.post(url + "/proposal", json={"version": plan["version"]}).status_code == 200
    changes = {"operations": ops[::-1], "equipment_version_id": data["equipment_version_id"]}
    updated = client.put(url, json=changes, headers=version(client, card))
    assert updated.status_code == 200, updated.text
    reordered = client.get(url).json()
    assert [op["id"] for op in reordered["engineering"]["operations"]] == [
        op["id"] for op in ops[::-1]
    ]
    assert reordered["time_summary"]["complete"] and not reordered["route_check"]["complete"]
    changes["operations"][1]["tools"] = []
    result = client.put(url, json=changes, headers=version(client, card)).json()["plan_edit"]
    assert all(t["tool"] is None for t in result["engineering"]["operations"][1]["transitions"])
    assert "timing" not in result["operations"][1] and result["operations"][0]["timing"]


def test_stock_must_account_for_confirmed_mass(client, route):
    from app.db import engine

    card, url, data, _ = route
    fields = client.get(card).json()["fields"]
    fields.append(
        {
            "field": "mass",
            "confirmed": True,
            "accepted": {
                "value": "3.59",
                "unit": "kg",
                "evidence_ids": [data["inputs"]["surfaces"][0]["evidence_id"]],
            },
        }
    )
    with engine.begin() as db:
        db.execute(
            text("UPDATE cards SET fields=:fields WHERE id=:card"),
            {"fields": json.dumps(fields), "card": card.split("/")[-1]},
        )
    commit(client, card, data)
    timed(client, card, url)
    check = client.get(url).json()["route_check"]
    assert not check["complete"]
    assert any("масса" in i["message"].lower() for i in check["issues"])


def test_example_cannot_be_frozen_or_bypass_automatic_time(client, route):
    card, url, data, _ = route
    data["inputs"]["blank"]["source"] = "Учебный пример · условные данные"
    commit(client, card, data)
    current = timed(client, card, url)
    result = client.get(url).json()
    assert any(
        "замените условные значения" in p["message"] for p in result["route_check"]["issues"]
    )
    assert (
        client.post(
            url + "/finalize",
            headers=version(client, card),
            json={"version": current["version"], "designation": "МК-01", "confirmed": True},
        ).status_code
        == 409
    )
    payload = {
        "version": current["version"],
        "equipment_version_id": data["equipment_version_id"],
        "operations": [
            {"id": s["id"], "items": s["timing"]["items"]} for s in result["operations"]
        ],
    }
    payload["operations"][0]["items"].append(custom("basic", "1"))
    assert client.post(url + "/timing/preview", json=payload).status_code == 422


def test_new_stock_tool_types_can_be_pinned_to_operations(client, draft):
    import test_process_api
    from test_inventory import AS_OF, workbook

    from app.db import engine
    from app.inventory import import_snapshot

    with engine.begin() as db:
        test_process_api.provisional_fields(db, draft)
        import_snapshot(
            db,
            workbook(
                [
                    ("РАЗВЕРТКА Ф12, шт", 3),
                    ("ЗЕНКЕР Ø12, шт", 2),
                    ("ЗЕНКОВКА Ф12, шт", 2),
                    ("ШЛИФ КРУГ Ф12, шт", 5),
                    ("КРУГ СТАЛЬНОЙ Ø12, шт", 10),
                ]
            ),
            AS_OF,
        )
    _, card, _ = draft
    for kind, operation_kind, expected in [
        ("reamer", "drilling", ["r10"]),
        ("countersink", "drilling", ["r11", "r12"]),
        ("wheel", "finishing", ["r13"]),
    ]:
        matches = test_operation_tools.search(
            client, card, kind=kind, operation_kind=operation_kind, diameter_mm="12"
        )
        assert [row["row_id"] for row in matches["items"]] == expected
        step = manual(operation_kind) | {
            "tools": [pick(int(expected[0][1:]), kind, diameter_mm="12")]
        }
        assert save(client, card, step).status_code == 200


def test_draft_estimate_uses_the_linked_surface_and_stays_out_of_production_times(client, route):
    card, url, data, _ = route
    inputs = data["inputs"]
    inputs["blank"]["density_kg_m3"] = None
    face = inputs["surfaces"][0]
    face.update(lower_mm=None, upper_mm=None, nominal_mm="53.25")
    op = inputs["operations"][0]
    op["transitions"] = op["transitions"][:1]
    move = op["transitions"][0]
    move.update(
        allowance=None,
        mode=None,
        estimate={"length_mm": "23.5", "count": 2, "source": "Контрольный эскиз, с. 2"},
    )
    saved = commit(client, card, data)
    work = client.get(url).json()
    assert work["engineering"] == saved["plan_edit"]["engineering"]
    assert not work["route_check"]["complete"]
    assert work["engineering"]["blank"]["mass_kg"] is None
    assert work["engineering"]["surfaces"][0]["initial_mm"] is None
    row = work["engineering"]["operations"][0]
    assert row["basic_min"] is None and row["transitions"][0]["time_min"] is None
    assert row["transitions"][0]["estimate"]["time_min"] == "0.425468"


def test_lathe_boring_reference_not_offered_for_a_milling_centre(client, ready):
    step = manual("milling")
    saved = save(client, ready, step).json()
    payload = {
        "version": saved["version"],
        "equipment_version_id": None,
        "inputs": {
            "surfaces": [
                {
                    "id": "bore",
                    "name": "Посадка",
                    "kind": "inner",
                    "axis": "local",
                    "nominal_mm": "21",
                    "lower_mm": None,
                    "upper_mm": None,
                    "source": "Сечение А",
                }
            ],
            "operations": [
                {
                    "id": step["id"],
                    "shop": "",
                    "station": "",
                    "code": "",
                    "transitions": [
                        {
                            "id": "a",
                            "method": "boring",
                            "title": "Расточить",
                            "surface_id": "bore",
                            "setup": "А",
                            "estimate": {"length_mm": "8", "count": 1, "source": "Эскиз 7"},
                        }
                    ],
                }
            ],
        },
    }
    assert client.post(ready + "/process-plan/engineering/preview", json=payload).status_code == 422


def test_educational_route_is_locked_until_explicitly_reopened(client, route):
    card, url, data, _ = route
    commit(client, card, data)
    current = timed(client, card, url)
    plan = client.get(url).json()
    assert plan["route_check"] == {"complete": True, "issues": []}
    body = {"version": current["version"], "designation": "МК-007", "confirmed": True}
    h = version(client, card)
    assert (
        client.post(
            url + "/finalize", headers=key(h["If-Match"]), json=body | {"confirmed": False}
        ).status_code
        == 422
    )
    result = client.post(url + "/finalize", headers=h, json=body)
    assert result.status_code == 200, result.text
    final = result.json()
    assert final["plan_edit"]["finalization"]["version"] == final["version"]
    assert "edit" not in final["available_actions"]
    assert client.post(url + "/finalize", headers=h, json=body).json() == final
    assert (
        client.patch(card, headers=version(client, card), json={"batch_size": 9}).status_code == 409
    )
    assert (
        client.get(url + "/route-card.pdf", params={"version": body["version"]}).status_code == 409
    )
    doc = client.get(url + "/route-card.pdf", params={"version": final["version"]})
    assert doc.status_code == 200 and doc.content.startswith(b"%PDF")
    assert "no-store" in doc.headers["cache-control"]
    assert (
        client.post(
            url + "/reopen",
            headers=version(client, card),
            json={"version": final["version"], "reason": "Замена резца"},
        ).status_code
        == 200
    )
    after = client.get(card).json()
    assert "edit" in after["available_actions"] and not after["plan_edit"].get("finalization")
    assert (
        client.get(card + "/versions/" + str(final["version"])).json()["plan_edit"]
        == final["plan_edit"]
    )
