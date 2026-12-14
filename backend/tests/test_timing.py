"""Operation time, one setup per batch, and guarded totals in the route."""

import pytest
import test_operation_tools
from test_inventory import key
from test_machining import TURN
from test_operation_tools import save
from test_plan_edit import manual
from test_timing_api import request_for

draft = test_operation_tools.draft
ready = test_operation_tools.ready


def custom(category, value, unit="min", count=1):
    return {
        "manual": {
            "category": category,
            "value": value,
            "unit": unit,
            "label": "Норма " + category,
            "source": "Замер № 1",
        },
        "quantity": count,
    }


def ref(code, quantity=1):
    return {"standard_id": code, "quantity": quantity}


def prepare(client, card, *ops, batch=25):
    assert save(client, card, *ops).status_code == 200
    if batch:
        edit = client.patch(
            card, headers=key(client.get(card).headers["etag"]), json={"batch_size": batch}
        )
        assert edit.status_code == 200
    return request_for(client.get(card + "/process-plan").json())


def preview(client, card, data):
    res = client.post(card + "/process-plan/timing/preview", json=data)
    assert res.status_code == 200, res.text
    return res.json()


def test_entered_values_and_partial_totals(client, ready):
    data = prepare(client, ready, manual("turning"), manual("drilling"))
    result = preview(client, ready, data)
    first, second = [op["timing"] for op in result["operations"]]
    assert first["operative_min"] == "2"
    assert first["allowances_min"] == "0.16"
    assert first["piece_min"] == "2.16" and first["setup_min"] == "10"
    assert first["batch_min"] == "64" and first["unit_min"] == "2.56"
    assert second["piece_min"] == "1.836" and second["batch_min"] == "55.9"
    summary = result["time_summary"]
    assert not summary["example"] and summary["complete"] and summary["batch_min"] == "119.9"
    assert summary["batch_hours"] == "1.998333"
    data["operations"][1]["items"] = []
    summary = preview(client, ready, data)["time_summary"]
    assert not summary["complete"] and summary["timed_count"] == 1
    assert summary["batch_min"] == "64"
    data["operations"][0]["items"] = []
    summary = preview(client, ready, data)["time_summary"]
    assert not summary["complete"] and summary["piece_min"] is None


def test_reference_and_hand_entered_minutes(client, ready):
    data = prepare(client, ready, manual("turning"), batch=10)
    data["operations"][0]["items"] = [
        custom("basic", "2"),
        custom("auxiliary", "0.5", count=2),
        ref("book-turning-service-rest-200"),
        ref("book-turning-setup-centres-200"),
        custom("finish", "1.5"),
    ]
    result = preview(client, ready, data)["operations"][0]["timing"]
    assert result["piece_min"] == "3.195" and result["setup_min"] == "8.5"
    assert result["batch_min"] == "40.45" and result["unit_min"] == "4.045"
    assert result["components"][2]["page"] == 214
    assert result["components"][3]["page"] == 215
    assert not result["example"] and not result["from_calculation"]


@pytest.mark.parametrize(
    "kind,allowance,setup",
    [
        ("turning", "book-turning-service-rest-125", "book-turning-setup-centres-300"),
        ("drilling", "book-drilling-service-rest-12", "book-drilling-setup-table-50"),
    ],
)
def test_book_limits_must_describe_the_same_machine(client, ready, kind, allowance, setup):
    data = prepare(client, ready, manual(kind))
    data["operations"][0]["items"] = [
        custom("basic", "3"),
        custom("auxiliary", "1"),
        ref(allowance),
        ref(setup),
        custom("finish", "0"),
    ]
    assert client.post(ready + "/process-plan/timing/preview", json=data).status_code == 422


def test_only_round_final_values_not_the_machining_time(client, ready):
    data = prepare(client, ready, manual("turning") | {"calculation": TURN}, batch=1000000)
    data["operations"][0]["items"] = [
        custom("auxiliary", "0"),
        custom("service_rest", "0"),
        custom("setup_total", "5"),
    ]
    result = preview(client, ready, data)["operations"][0]["timing"]
    assert result["from_calculation"] and result["basic_min"] == "1.454545"
    assert result["batch_min"] == "1454550.454545"
    data["operations"][0]["items"].append(custom("basic", "0.1"))
    assert client.post(ready + "/process-plan/timing/preview", json=data).status_code == 422


def test_empty_batch_is_unknown_not_one(client, ready):
    data = prepare(client, ready, manual(), batch=None)
    result = preview(client, ready, data)
    for row in (result["time_summary"], result["operations"][0]["timing"]):
        assert row["batch_min"] is row["unit_min"] is row["batch_size"] is None
        assert row["piece_min"] == "1.62" and row["setup_min"] == "10"


def test_descriptive_copy_does_not_change_operation_time(api):
    from app.plan_edit import _same_timing_inputs

    original = manual("turning") | {
        "machine": None,
        "tools": [],
        "calculation": {
            "kind": "turning",
            "profile": "machining-1",
            "inputs": TURN,
            "warnings": ["Первичная проверка"],
            "time_min": "1.454545",
        },
    }
    revised = original | {"calculation": original["calculation"] | {"warnings": ["Пояснение"]}}
    assert _same_timing_inputs(original, revised)
    revised["calculation"]["profile"] = "machine-future"
    assert not _same_timing_inputs(original, revised)


@pytest.mark.parametrize(
    "bad",
    [
        custom("basic", "0"),
        custom("basic", "0.5"),
        custom("basic", "-1"),
        custom("basic", "1e2"),
        custom("auxiliary", "8", "percent"),
        custom("service", "1", "percent", 2),
        custom("service_rest", "1"),
        custom("setup_total", "9"),
        custom("rest", "101", "percent"),
        custom("auxiliary", "0.5")
        | {"manual": custom("auxiliary", "0.5")["manual"] | {"source": "Протокол измерений № 1"}},
        ref("demo-auxiliary"),
        ref("missing"),
        ref("book-drilling-setup-table-50"),
        ref("demo-finish", True),
        ref("demo-auxiliary") | custom("auxiliary", "1"),
        {"quantity": 1},
        {"quantity": 0},
    ],
)
def test_no_double_count_or_unknown_rows(client, ready, bad):
    data = prepare(client, ready, manual("turning"))
    data["operations"][0]["items"].append(bad)
    assert client.post(ready + "/process-plan/timing/preview", json=data).status_code == 422


def test_incomplete_or_forged_input_never_written(client, ready):
    data = prepare(client, ready, manual("turning"))
    before = client.get(ready)
    data["operations"][0]["items"].pop()
    for body in (data, data | {"batch_size": 5}, data | {"time_summary": {}}):
        r = client.put(
            ready + "/process-plan/timing", headers=key(before.headers["etag"]), json=body
        )
        assert r.status_code == 422
    assert client.get(ready).json() == before.json()


@pytest.mark.parametrize("old_input", ["demo-id", "manual-marker", "stored-flag"])
def test_removed_standards_do_not_enter_new_totals_or_rewrite_history(client, ready, old_input):
    from copy import deepcopy

    from app import timing

    data = prepare(client, ready, manual("turning"), manual("drilling"))
    plan = preview(client, ready, data)
    old = plan["operations"][1]["timing"]
    if old_input == "demo-id":
        old["components"][0]["standard_id"] = "demo-basic-drilling"
    elif old_input == "manual-marker":
        old["components"][0]["rule"]["source"] = "Учебный пример М-02"
    else:
        old["example"] = True
    copy = deepcopy(old)
    timing.refresh(plan, 30)
    assert old == copy | {"example": True}
    summary = plan["time_summary"]
    assert summary["timed_count"] == 1 and not summary["complete"] and summary["example"]
    assert summary["batch_min"] == "74.8"
    plan["operations"] = [plan["operations"][1]]
    timing.refresh(plan, 30)
    assert "time_summary" not in plan
    assert old["components"] == copy["components"]


def test_replacing_a_required_value_with_a_removed_standard_is_rejected(client, ready):
    data = prepare(client, ready, manual("turning"))
    data["operations"][0]["items"][0] = ref("demo-basic-turning")
    before = client.get(ready)
    for endpoint in ("preview", "save"):
        url = ready + "/process-plan/timing"
        if endpoint == "preview":
            response = client.post(url + "/preview", json=data)
        else:
            response = client.put(url, headers=key(before.headers["etag"]), json=data)
        assert response.status_code == 422
    assert client.get(ready).json() == before.json()
