"""Automatic tool screening must follow the actual, current machining step."""

from copy import deepcopy

import pytest

from app.tool_needs import needs


def operation(kind, text="", **data):
    return {"id": "op", "kind": kind, "title": text, "tools": [], **data}


def route(kind, *moves, surface=None, **data):
    return {
        "operations": [operation(kind, **data)],
        "engineering": {
            "inputs": {
                "surfaces": [surface] if surface else [],
                "operations": [{"id": "op", "transitions": list(moves)}],
            }
        },
    }


def move(method, title="", **data):
    return {"id": "a", "method": method, "title": title, "surface_id": "surface", **data}


def field(value="M5-6H", **data):
    return {"thread": {"value": value, "confirmed": True, "evidence_ids": ["anchor"], **data}}


HOLE = {"id": "surface", "kind": "inner", "nominal_mm": "8", "name": "Отверстие Ø8"}


@pytest.mark.parametrize(
    ("kind", "text", "expected", "size"),
    [
        ("turning", "Проточить шейку Ø45", "turning_tool", None),
        ("turning", "Расточить отверстие Ø25", "turning_tool", None),
        ("drilling", "Сверлить 7 отверстий Ø8,5 мм", "drill", "8.5"),
        ("drilling", "Сверление Ø11 по окружности Ø125", "drill", None),
        ("drilling", "Отверстие Ø8H7 под развёртывание", "drill", None),
        ("drilling", "Отверстия на Ø160 мм под M10-6H", "drill", None),
        ("drilling", "Зенковать отверстие Ø6", "countersink", None),
        ("drilling", "Развернуть отверстие Ø8H7", "reamer", "8"),
        ("milling", "Фрезеровать плоскость Ø125", "mill", None),
        ("milling", "Фрезеровать паз фрезой Ø5", "mill", "5"),
        ("finishing", "Шлифовать шейку Ø42", "wheel", None),
    ],
)
def test_operation_kind_and_positive_size_evidence(kind, text, expected, size):
    (need,) = needs(route(kind, title=text), {})
    assert (need.operation_id, need.transition_id) == ("op", None)
    assert (need.kind, need.diameter_mm, need.status) == (expected, size, None)
    assert need.query and need.reason


def test_existing_picks_and_non_cutting_steps_are_untouched():
    steps = [
        operation("inspection", "Проверка Ø8"),
        operation("preparation", "Заготовка"),
        operation("casting", "Отливка"),
        operation("finishing", "Азотирование"),
        operation("finishing", "Покрытие поверхности"),
        operation("drilling", "Отверстие Ø6", tools=[{"row_id": "r17", "kind": "drill"}]),
    ]
    plan = {"operations": [{**step, "id": str(i)} for i, step in enumerate(steps)]}
    before = deepcopy(plan)
    assert [n.status for n in needs(plan, {})] == ["skip"] * 5 + ["assigned"]
    assert before == plan


def test_transition_order_and_specific_tool_requirements():
    plan = route(
        "milling",
        move("milling", mode={"diameter_mm": "37.50"}),
        move("drilling", id="b"),
        move("countersinking", id="c", mode={"diameter_mm": "12"}),
        move("reaming", id="d"),
        move("manual", id="e"),
        move("boring", id="f", tool_row_id="r10"),
        surface=HOLE,
        tools=[{"row_id": "r10", "kind": "turning_tool"}],
    )
    before = deepcopy(plan)
    results = needs(plan, {})
    assert before == plan
    assert [(n.transition_id, n.kind, n.diameter_mm, n.status) for n in results] == [
        ("a", "mill", "37.5", None),
        ("b", "drill", None, None),
        ("c", "countersink", "12", None),
        ("d", "reamer", "8", None),
        ("e", None, None, "skip"),
        ("f", "turning_tool", None, "assigned"),
    ]


def test_use_drill_mode_but_never_turning_workpiece_diameter():
    calc = {"inputs": {"diameter_mm": "14.00"}}
    (need,) = needs(route("drilling", calculation=calc), {})
    assert need.diameter_mm == "14"
    (need,) = needs(route("turning", calculation=calc), {})
    assert need.diameter_mm is None
    (need,) = needs(route("turning", move("thread_turning", mode=calc["inputs"])), {})
    assert (need.kind, need.diameter_mm) == ("turning_tool", None)


def test_nominal_hole_and_thread_preparation_are_distinct():
    plan = route("drilling", move("drilling", "Сверлить"), surface=HOLE)
    assert needs(plan, {})[0].diameter_mm == "8"
    for title in ("Сверлить под резьбу", "Подготовить под М8-6Н", "Под развёртку"):
        plan = route("drilling", move("drilling", title), surface=HOLE)
        assert needs(plan, {})[0].diameter_mm is None
    thread = {**HOLE, "name": "Внутренняя резьба M8-6H"}
    plan = route("drilling", move("drilling"), surface=thread)
    assert needs(plan, {})[0].diameter_mm is None
    plan = route("drilling", move("drilling", mode={"diameter_mm": "6.8"}), surface=thread)
    assert needs(plan, {})[0].diameter_mm == "6.8"


def test_invalid_or_ambiguous_size_never_becomes_tool_diameter():
    for text in ("Сверло Ø0", "Сверло Ø6–8", "Сверло Ø6 см", "Сверло Ø10 или Ø12"):
        (n,) = needs(route("drilling", title=text), {})
        assert n.diameter_mm is None
    (n,) = needs(route("drilling", move("drilling", "Сверло Ø6", mode={"diameter_mm": "8"})), {})
    assert n.status == "clarify"


def test_single_current_hole_callout_can_be_used_before_transitions_are_saved():
    plan = route("drilling", origin="automatic", evidence_ids=["x"])
    mark = {"operation_id": "op", "kind": "hole", "evidence_id": "x", "nominal_mm": "9.50"}
    plan["surface_targets"] = [mark]
    assert needs(plan, {})[0].diameter_mm == "9.5"
    plan["surface_targets"].append({**mark, "nominal_mm": "10"})
    assert needs(plan, {})[0].diameter_mm is None
    plan["surface_targets"] = [mark]
    plan["operations"][0]["origin"] = "edited"
    assert needs(plan, {})[0].diameter_mm is None


@pytest.mark.parametrize(
    "fields",
    [
        {},
        field(confirmed=False),
        field(evidence_ids=["anchor", "other"]),
        field("M52-6H"),
        field("М5-6h"),
        field("М5-7Н"),
        field("M5×0.75-6H"),
    ],
)
def test_tap_requires_one_confirmed_matching_callout(fields):
    plan = route("threading", move("tapping", "Нарезать резьбу М5×0,8-6Н"))
    assert needs(plan, fields)[0].status == "clarify"


def test_external_thread_is_not_an_internal_tap():
    for text in ("Нарезать наружную резьбу М5", "Нарезать M5×0,8-6g"):
        (need,) = needs(route("threading", title=text), field())
        assert need.kind == "turning_tool" and need.diameter_mm is None
    plan = route("threading", move("tapping", "М5-6h"))
    assert needs(plan, field())[0].status == "clarify"


def test_tap_is_bound_to_matching_transition_and_unambiguous_mode():
    surface = {**HOLE, "name": "Внутренняя резьба M8-6H", "evidence_id": "anchor"}
    plan = route("threading", move("tapping", "Нарезать М8-6Н"), surface=surface)
    (need,) = needs(plan, field("М8-6Н"))
    assert (need.kind, need.marking, need.status) == ("tap", "М8-6Н", None)
    assert needs(plan, field("М8-6Н", evidence_ids=["wrong"]))[0].status == "clarify"
    assert needs(route("threading", move("tapping")), field())[0].status == "clarify"
    plan = route("threading", move("tapping", "Нарезать М8-6Н", mode={"diameter_mm": "5"}))
    assert needs(plan, field("М8-6Н"))[0].status == "clarify"
    (need,) = needs(route("threading", evidence_ids=["anchor"]), field())
    assert need.status is None and need.kind == "tap"


def test_semantically_identical_automatic_mark_has_a_separate_evidence_id():
    surface = {**HOLE, "name": "Внутренняя резьба М8-6Н", "evidence_id": "surface-source"}
    plan = route("threading", move("tapping", "Нарезать М8-6Н"), surface=surface)
    target = {
        "operation_id": "op",
        "evidence_id": "surface-source",
        "kind": "tap",
        "nominal_mm": "8",
        "fit": "6H",
        "pitch_mm": None,
    }
    plan["surface_targets"] = [target]
    assert needs(plan, field("М8-6Н"))[0].status is None
    plan["surface_targets"] = [target, {**target, "evidence_id": "unrelated"}]
    assert needs(plan, field("М8-6Н"))[0].status == "clarify"
    plan["surface_targets"] = [{**target, "pitch_mm": "0.5"}]
    assert needs(plan, field("М8-6Н"))[0].status == "clarify"


def test_repeated_same_diameter_in_a_surface_and_its_callout():
    plan = route("drilling", move("drilling", "Сверлить · 4 отв. Ø8,00 глуб. 12"), surface=HOLE)
    assert needs(plan, {})[0].diameter_mm == "8"
    assert (
        needs({"operations": [operation("drilling", "Сверлить Ø5", surface="Отверстие Ø5")]}, {})[
            0
        ].diameter_mm
        == "5"
    )


def test_never_equate_the_diameter_of_a_precision_bore_to_a_drill():
    assert needs(route("drilling", title="Сверлить отверстие Ø8H7"), {})[0].diameter_mm is None
    plan = route("drilling", move("drilling", "Сверлить"), surface={**HOLE, "name": "Ø8H7"})
    assert needs(plan, {})[0].diameter_mm is None


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("milling", "Фрезу Ø6 не применять"),
        ("threading", "Не применять метчик М5-6Н"),
        ("drilling", "Не сверлить Ø5"),
    ],
)
def test_direct_prohibition_is_not_a_positive_requirement(kind, text):
    (req,) = needs(route(kind, title=text), field())
    assert req.status == "clarify"
