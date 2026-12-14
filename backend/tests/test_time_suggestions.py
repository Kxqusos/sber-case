"""Operation-specific timing suggestions must remain provisional and use real sources."""

import test_engineering_api
import test_operation_tools
from test_calculation_api import INPUTS
from test_operation_tools import save
from test_plan_edit import manual
from test_time_standards import BODY, RULE, create
from test_timing_api import record

draft = test_operation_tools.draft
ready = test_operation_tools.ready
route = test_engineering_api.route
PATH = "/process-plan/timing/suggestions"
TURN = {"mounting": "centres", "tool_count": 2, "center_height_mm": "150"}
DRILL = {
    "mounting": "table_unclamped",
    "tool_count": 1,
    "max_drilling_mm": "12",
    "vertical_or_radial": True,
    "mechanical_feed": True,
}


def request_body(client, card, **kw):
    plan = client.get(card + "/process-plan").json()
    return {
        "version": plan["version"],
        "equipment_version_id": plan["equipment_version_id"],
        "operation_id": plan["operations"][0]["id"],
    } | kw


def suggest(client, card, **kw):
    response = client.post(card + PATH, json=request_body(client, card, **kw))
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def ids(data):
    return [s["standard"]["id"] for s in data["suggestions"]]


def missing(data):
    return {entry["field"] for entry in data["missing"]}


def test_all_fifteen_handbook_rows_and_exact_inclusive_boundaries(client, ready):
    found = set()
    for kind, samples, spec, setups in [
        (
            "turning",
            [("125", 125), ("125.01", 200), ("200", 200), ("300", 300)],
            TURN,
            ("centres", "chuck"),
        ),
        (
            "drilling",
            [("12", 12), ("12.1", 50), ("50", 50), ("75", 75)],
            DRILL,
            ("table_unclamped",),
        ),
    ]:
        assert save(client, ready, manual(kind)).is_success
        before = client.get(ready).json()
        key = "center_height_mm" if kind == "turning" else "max_drilling_mm"
        for value, bound in samples:
            for mounting in setups:
                data = suggest(client, ready, conditions=spec | {key: value, "mounting": mounting})
                code = mounting if kind == "turning" else "table"
                assert ids(data) == [
                    f"book-{kind}-service-rest-{bound}",
                    f"book-{kind}-setup-{code}-{bound}",
                ]
                assert missing(data) == {"basic", "auxiliary", "finish"}
                assert data["basic_min"] is None
                assert all(
                    s["quantity"] == 1 and s["reason"] and s["standard"]["page"] in (214, 215, 216)
                    for s in data["suggestions"]
                )
                found.update(ids(data))
        beyond = suggest(client, ready, conditions=spec | {key: "300.01"})
        assert not ids(beyond) and key in missing(beyond)
        assert client.get(ready).json() == before
    assert len(found) == 15


def test_machine_capacity_and_mounting_need_independent_evidence(client, ready):
    assert save(client, ready, manual("drilling") | {"calculation": INPUTS}).is_success
    result = suggest(client, ready)
    assert result["basic_source"] == "calculation" and float(result["basic_min"]) > 0
    assert not ids(result)
    assert result["conditions"]["max_drilling_mm"] is None
    assert {
        "mechanical_feed",
        "vertical_or_radial",
        "max_drilling_mm",
        "tool_count",
        "mounting",
    } <= missing(result)
    assert ids(suggest(client, ready, conditions=DRILL | {"mechanical_feed": False})) == [
        "book-drilling-setup-table-12"
    ]
    assert ids(suggest(client, ready, conditions=DRILL | {"vertical_or_radial": False})) == [
        "book-drilling-setup-table-12"
    ]
    for changed in ({"mounting": "other"}, {"tool_count": 6}, {"mounting": "centres"}):
        assert ids(suggest(client, ready, conditions=DRILL | changed)) == [
            "book-drilling-service-rest-12"
        ]
    assert len(ids(suggest(client, ready, conditions=DRILL | {"tool_count": 5}))) == 2
    inapplicable = suggest(
        client, ready, conditions={"mechanical_feed": False, "mounting": "other"}
    )
    assert inapplicable["basic_source"] == "calculation"
    assert missing(inapplicable) == {"auxiliary", "service_rest", "setup", "finish"}
    assert save(client, ready, manual("turning")).is_success
    assert ids(suggest(client, ready, conditions=TURN | {"tool_count": 3})) == [
        "book-turning-service-rest-200"
    ]


def test_read_only_conditions_ignore_workpiece_and_ambiguous_values(client):
    from app.time_suggestions import Conditions, _conditions

    machine = {
        "model": "X",
        "page": 2,
        "row_number": "14",
        "diameter_mm": "200",
        "machine": "Токарный станок",
        "spec": "Макс. диаметр обработки 200 мм. Длина 350 мм.",
    }
    step = {
        "kind": "turning",
        "machine": machine,
        "id": "a",
        "tools": [
            {"row_id": "r2", "unit": "pcs", "quantity": "1"},
            {"row_id": "r8", "unit": "pcs", "quantity": "1"},
        ],
    }
    values, _, _ = _conditions({}, step, Conditions())
    assert values["center_height_mm"] is None and values["tool_count"] == 2
    step["tools"][0]["quantity"] = "2"
    for spec in (
        "Высота центров 140 мм, высота центров 150 мм",
        "Высота центров 140 мм или 150 мм",
        "Высота центров 20 см",
        "Высота центров 100–180 мм",
    ):
        machine["spec"] = spec
        values, _, _ = _conditions({}, step, Conditions())
        assert values["center_height_mm"] is None and values["tool_count"] is None
    machine["spec"] = "Высота центров, мм 175"
    values, derived, _ = _conditions({}, step, Conditions())
    assert values["center_height_mm"] == "175" and "строка 14" in derived[0]["reason"]
    values, _, warnings = _conditions({}, step, Conditions(center_height_mm="180"))
    assert warnings and values["center_height_mm"] is None
    step["kind"] = "drilling"
    machine.update(machine="Радиально-сверлильный", spec="Наибольший диаметр сверления 42,5 мм.")
    values, derived, _ = _conditions({}, step, Conditions())
    assert values["max_drilling_mm"] == "42.5" and values["vertical_or_radial"] is True
    assert values["mechanical_feed"] is None
    assert {d["field"] for d in derived} == {"vertical_or_radial", "max_drilling_mm"}


def test_project_versions_scope_ambiguous_choices_and_unsaved_input(client, ready, draft):
    url = draft[0] + "/time-standards"
    assert save(client, ready, manual("turning")).is_success
    old = create(client, url, BODY)
    current = create(
        client, url, BODY | {"previous_id": old["id"], "rule": RULE | {"value": "0.75"}}
    )
    create(client, url, BODY | {"kind": "milling"})
    total = create(client, url, BODY | {"rule": RULE | {"category": "setup_total"}})
    first = suggest(client, ready, conditions=TURN)
    assert set(ids(first)) == {current["id"], total["id"], "book-turning-service-rest-200"}
    assert "версия 2" in first["suggestions"][0]["reason"]
    assert not ids(
        suggest(
            client, ready, conditions=TURN, occupied=["auxiliary", "service", "setup", "finish"]
        )
    )
    create(client, url, BODY | {"kind": None})
    ambiguous = suggest(client, ready)
    assert "auxiliary" in missing(ambiguous) and current["id"] not in ids(ambiguous)
    record(client, ready)
    saved = suggest(client, ready, conditions=TURN)
    assert saved["basic_source"] == "saved" and not ids(saved) and not missing(saved)
    cleared = suggest(client, ready, conditions=TURN, occupied=[])
    assert cleared["basic_min"] is None and total["id"] in ids(cleared)
    assert "basic" in missing(cleared)


def test_offered_versions_feed_the_existing_calculation_and_require_explicit_save(
    client, ready, draft
):
    endpoint = draft[0] + "/time-standards"
    create(client, endpoint, BODY)
    create(
        client,
        endpoint,
        BODY | {"rule": RULE | {"category": "finish", "label": "Снять оснастку", "value": "2"}},
    )
    assert save(client, ready, manual("turning") | {"calculation": INPUTS}).is_success
    before = client.get(ready).json()
    result = suggest(client, ready, conditions=TURN)
    assert not result["missing"]
    assert result["basic_source"] == "calculation"
    assert len(result["suggestions"]) == 4
    items = [
        {"standard_id": s["standard"]["id"], "quantity": s["quantity"]}
        for s in result["suggestions"]
    ]
    request = {
        "version": result["version"],
        "equipment_version_id": result["equipment_version_id"],
        "operations": [{"id": result["operation_id"], "items": items}],
    }
    response = client.post(ready + "/process-plan/timing/preview", json=request)
    assert response.status_code == 200, response.text
    value = response.json()["operations"][0]["timing"]
    assert value["basic_min"] == result["basic_min"]
    assert value["setup_min"] == "9"
    assert client.get(ready).json() == before
    saved = record(client, ready, request).json()
    assert saved["plan_edit"]["operations"][0]["timing"] == value


def test_incomplete_transition_never_uses_estimate_or_an_unrelated_basic_standard(
    client, route, draft
):
    card, url, inputs, _ = route
    for move in inputs["inputs"]["operations"][0]["transitions"]:
        move["setup"] = "В центрах"
    test_engineering_api.commit(client, card, inputs)
    data = suggest(client, card)
    assert data["basic_source"] == "transitions" and data["basic_min"]
    assert data["conditions"]["mounting"] == "centres"
    assert data["conditions"]["tool_count"] == 1
    create(client, draft[0] + "/time-standards", BODY | {"rule": RULE | {"category": "basic"}})
    inputs["version"] = client.get(url).json()["version"]
    move = inputs["inputs"]["operations"][0]["transitions"][0]
    move.pop("mode")
    move["estimate"] = {"length_mm": "10", "count": 1, "source": "Чертёж, лист 1"}
    test_engineering_api.commit(client, card, inputs)
    data = suggest(client, card)
    assert data["basic_source"] is None and data["basic_min"] is None
    assert "basic" in missing(data)
    assert all(v["standard"]["rule"]["category"] != "basic" for v in data["suggestions"])


def test_reject_stale_unknown_or_forged_conditions(client, ready, draft):
    assert save(client, ready, manual("drilling")).is_success
    before = client.get(ready).json()
    data = request_body(client, ready)
    for overrides in [
        {"occupied": ["auxiliary", "auxiliary"]},
        {"conditions": {"tool_count": 0}},
        {"conditions": {"mechanical_feed": "true"}},
        {"conditions": {"max_drilling_mm": "0"}},
        {"conditions": {"max_drilling_mm": "-8"}},
        {"conditions": {"diameter_mm": "10"}},
        {"operation_id": manual()["id"]},
        {"basic_min": "1"},
    ]:
        assert client.post(ready + PATH, json=data | overrides).status_code == 422
    for overrides in [{"version": 9999}, {"equipment_version_id": "other"}]:
        assert client.post(ready + PATH, json=data | overrides).status_code == 409
    foreign = ready.replace(draft[0], "/api/v1/projects/other")
    assert client.post(foreign + PATH, json=data).status_code == 404
    assert client.get(ready).json() == before
    client.cookies.clear()
    assert client.post(ready + PATH, json=data).status_code == 401
