"""Numerical checks with synthetic inputs, independent of production norms."""

from decimal import Decimal

import pytest
from pydantic import ValidationError


@pytest.fixture
def calc():
    from app import machining

    return machining


SPEED = {"name": "По материалу", "target": "speed", "value": "0.9", "source": "Пример № 1"}
TURN = {
    "diameter_mm": "50",
    "length_mm": "96",
    "approach_mm": "2",
    "overrun_mm": "2",
    "count": 2,
    "feed_mm_rev": "0.25",
    "base_speed_m_min": "100",
    "factors": [SPEED],
    "selected_rpm": "550",
    "machine_source": "Условная ступень, пример № 1",
    "geometry_source": "Эскиз, учебный пример № 1",
    "regime_source": "Режим, учебный пример № 1",
}
DRILL = TURN | {
    "diameter_mm": "10",
    "length_mm": "18",
    "overrun_mm": "0",
    "count": 4,
    "feed_mm_rev": "0.1",
    "base_speed_m_min": "25",
    "factors": [SPEED | {"value": "0.8"}],
    "selected_rpm": "600",
}


@pytest.mark.parametrize(
    "kind,data,rpm,v,feed,time,page",
    [
        ("turning", TURN, "550", "86.393798", "137.5", "1.454545", 235),
        ("drilling", DRILL, "600", "18.849556", "60", "1.333333", 238),
    ],
)
def test_constant_motion(calc, kind, data, rpm, v, feed, time, page):
    result = calc.calculate(kind, calc.MachiningInput(**data))
    assert result["inputs"]["factors"] == data["factors"]
    assert result["rpm"] == rpm and result["speed_m_min"] == v
    assert result["feed_mm_min"] == feed and result["time_min"] == time
    assert {93, 101, page} <= set(result["pages"])
    assert result["lines"][-1]["value"] == time
    assert all(line["formula"] and line["substitution"] for line in result["lines"])
    assert "π" in str(result["lines"])
    assert "Тшт" in str(result["warnings"])


def test_no_implicit_loading_or_rounded_intermediate_values(calc):
    data = DRILL | {"selected_rpm": None, "machine_source": None, "factors": []}
    result = calc.calculate("drilling", calc.MachiningInput(**data))
    assert result["rpm"] == "795.774715"
    assert result["speed_m_min"] == "25"
    assert result["time_min"] == "1.00531"
    assert any("паспорт" in note.lower() for note in result["warnings"])
    small = data | {"base_speed_m_min": "0.000001", "diameter_mm": "999999"}
    result = calc.calculate("drilling", calc.MachiningInput(**small))
    assert Decimal(result["rpm"]) > 0
    assert abs(Decimal(result["time_min"]) - Decimal("2513271609597.7117")) < Decimal("0.001")


@pytest.mark.parametrize(
    "kind,data,coefficient,minutes",
    [("turning", TURN, "0.17", "0.816"), ("drilling", DRILL, "0.52", "0.0936")],
)
def test_handbook_estimate_is_for_one_pass_without_extensions(
    calc, kind, data, coefficient, minutes
):
    result = calc.calculate(kind, calc.MachiningInput(**data))
    assert result["estimate"]["value"] == minutes
    assert coefficient in result["estimate"]["substitution"].replace(",", ".")
    assert 146 in result["pages"]
    changed = data | {"overrun_mm": "10", "count": 20}
    other = calc.calculate(kind, calc.MachiningInput(**changed))
    assert result["estimate"] == other["estimate"]
    assert result["time_min"] != other["time_min"]


def test_feed_correction_and_selected_feed_are_applied_once(calc):
    feed = {"name": "Глубина", "target": "feed", "value": "0.8", "source": "Таблица 4"}
    data = DRILL | {"factors": [*DRILL["factors"], feed]}
    result = calc.calculate("drilling", calc.MachiningInput(**data))
    assert result["feed_mm_min"] == "48"
    assert result["time_min"] == "1.666667"
    lower = calc.MachiningInput(**data, selected_feed_mm_rev="0.05")
    assert calc.calculate("drilling", lower)["time_min"] == "2.666667"


@pytest.mark.parametrize(
    "change",
    [
        {"diameter_mm": "0"},
        {"length_mm": "0.0"},
        {"base_speed_m_min": "0"},
        {"count": 0},
        {"count": True},
        {"count": 10_001},
        {"count": 2.5},
        {"feed_mm_rev": "0"},
        {"feed_mm_rev": "NaN"},
        {"diameter_mm": "1e9"},
        {"overrun_mm": "-1"},
        {"approach_mm": "1,23"},
        {"selected_rpm": "0"},
        {"feed_mm_rev": 0.1},
        {"time_min": 11},
        {"regime_source": "   "},
        {"geometry_source": "X"},
        {"factors": [SPEED | {"value": "0"}]},
        {"factors": [SPEED | {"source": ""}]},
        {"factors": [SPEED | {"value": "Infinity"}]},
        {"factors": [SPEED | {"target": "load"}]},
    ],
)
def test_bad_input(calc, change):
    with pytest.raises(ValidationError):
        calc.MachiningInput(**(TURN | change))


@pytest.mark.parametrize(
    "kind,change",
    [
        ("milling", {}),
        ("turning", {"selected_rpm": "573"}),
        ("turning", {"selected_feed_mm_rev": "0.250001"}),
        ("turning", {"machine_source": None}),
        ("turning", {"factors": [SPEED | {"target": "feed"}]}),
        ("drilling", {"factors": [SPEED, SPEED | {"name": "ПО МАТЕРИАЛУ"}]}),
        ("turning", {"factors": [SPEED | {"name": str(i)} for i in range(3)]}),
        ("drilling", {"factors": [SPEED | {"name": str(i)} for i in range(4)]}),
    ],
)
def test_unsupported_or_misleading_settings(calc, kind, change):
    with pytest.raises(calc.CalculationError):
        calc.calculate(kind, calc.MachiningInput(**(TURN | change)))
