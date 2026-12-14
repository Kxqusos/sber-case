"""Synthetic dimensions and modes, deliberately independent of any stock or production data."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app import engineering_math as em

SOURCE = "Условный учебный пример Э-01"
SURFACE = {
    "id": "s1",
    "name": "Шейка вала",
    "kind": "outer",
    "axis": "diameter",
    "nominal_mm": "46",
    "lower_mm": "-0.02",
    "upper_mm": "0.02",
    "source": SOURCE,
}
BLANK = {
    "shape": "round",
    "material": "Учебный материал",
    "density_kg_m3": "7850",
    "length_mm": "100",
    "source": SOURCE,
}
CUT = {
    "diameter_mm": "10",
    "length_mm": "18",
    "approach_mm": "1",
    "overrun_mm": "1",
    "count": 3,
    "speed_m_min": "25",
    "selected_rpm": "600",
    "source": SOURCE,
}
ALLOWANCE = {"per_side_mm": "0.5", "lower_mm": "-0.1", "upper_mm": "0.1", "source": SOURCE}
STEP = {
    "id": "t1",
    "title": "Обработать поверхность",
    "setup": "А",
    "surface_id": "s1",
    "method": "turning",
    "allowance": ALLOWANCE,
    "mode": CUT | {"feed_mm_rev": "0.2"},
}
MANUAL = {
    "id": "check",
    "title": "Контроль",
    "setup": "Б",
    "method": "manual",
    "manual_min": "1.25",
    "manual_source": SOURCE,
}
OP = {"id": "auto-turning", "shop": "01", "station": "02", "code": "01", "transitions": [STEP]}
STUDY = {"blank": BLANK, "surfaces": [SURFACE], "operations": [OP]}
ESTIMATE = {"length_mm": "12.5", "count": 2, "source": "Эскиз, учебная длина"}


def study(*steps, surface=SURFACE, blank=BLANK):
    return em.calculate(
        em.EngineeringInput(
            blank=blank,
            surfaces=[surface] if surface else [],
            operations=[OP | {"transitions": list(steps)}],
        )
    )


@pytest.mark.parametrize(
    "method,mode,feed,minutes",
    [
        *[
            (method, {"feed_mm_rev": "0.2"}, "120", "0.5")
            for method in ("turning", "drilling", "boring", "reaming", "countersinking")
        ],
        ("milling", {"teeth": 4, "feed_mm_tooth": "0.05"}, "120", "0.5"),
        ("thread_turning", {"pitch_mm": "1.25", "starts": 2}, "1500", "0.04"),
        ("tapping", {"pitch_mm": "1", "return_rpm": "300"}, "600", "0.3"),
        ("grinding", {"speed_m_min": "1800", "table_feed_mm_min": "500"}, "500", "0.12"),
    ],
)
def test_method_trace_and_return_stroke(method, mode, feed, minutes):
    step = STEP | {"method": method, "mode": CUT | mode}
    if method in ("drilling", "boring", "reaming", "countersinking", "tapping"):
        surface = SURFACE | {"kind": "inner", "axis": "local"}
    else:
        surface = SURFACE
    result = study(step, surface=surface, blank=BLANK | {"diameter_mm": "55"})
    assert result["complete"] and not result["issues"]
    row = result["operations"][0]
    (transition,) = row["transitions"]
    cut = transition["mode"]
    assert row["basic_min"] == transition["time_min"] == cut["time_min"] == minutes
    assert cut["feed_mm_min"] == feed and cut["rpm"] == "600"
    assert cut["speed_m_min"] == "18.849556"
    assert all(line["formula"] and line["substitution"] for line in cut["lines"])
    assert cut["lines"][-1]["value"] == minutes
    assert em.duration(result["inputs"]["operations"][0]) == Decimal(minutes)
    if method == "tapping":
        assert result["inputs"]["operations"][0]["transitions"][0]["mode"]["starts"] == 1


def test_sum_is_not_rounded_per_transition_and_manual_only_needs_time_source():
    mode = CUT | {
        "feed_mm_rev": "1",
        "selected_rpm": "3",
        "length_mm": "1",
        "approach_mm": "0",
        "overrun_mm": "0",
        "count": 1,
    }
    steps = [STEP | {"id": f"t{i}", "mode": mode} for i in range(3)]
    result = study(*steps, MANUAL)
    assert result["operations"][0]["basic_min"] == "2.25"
    assert result["operations"][0]["transitions"][0]["time_min"] == "0.333333"
    assert abs(em.duration(OP | {"transitions": steps}) - Decimal(1)) < Decimal("1e-60")
    manual = study(MANUAL, surface=None, blank=None)
    assert manual["complete"] and manual["operations"][0]["basic_min"] == "1.25"


def test_reverse_chain_across_operations_and_round_blank_mass():
    rough = STEP | {
        "id": "rough",
        "allowance": ALLOWANCE
        | {
            "per_side_mm": "1.5",
            "lower_mm": "-0.2",
            "upper_mm": "0.2",
        },
    }
    result = em.calculate(
        em.EngineeringInput(
            blank=BLANK,
            surfaces=[SURFACE],
            operations=[OP | {"transitions": [rough]}, OP | {"id": "auto-finishing"}],
        )
    )
    first, last = (row["transitions"][0]["allowance"] for row in result["operations"])
    assert first["before_mm"] == "50" and first["after_mm"] == last["before_mm"] == "47"
    assert first["minimum_mm"] == "1.45" and first["maximum_mm"] == "1.55"
    assert last["minimum_mm"] == "0.46" and last["maximum_mm"] == "0.54"
    (surface,) = result["surfaces"]
    assert surface["total_per_side_mm"] == "2" and surface["final_mm"] == "46"
    assert surface["initial_mm"] == result["blank"]["dimensions"]["diameter_mm"] == "50"
    assert result["blank"]["volume_cm3"] == "196.349541"
    assert result["blank"]["mass_kg"] == "1.541344"


def test_bore_same_limit_chain_and_tube():
    # Ordered teaching example with explicit deviations of the preceding diameters.
    hole = SURFACE | {
        "kind": "inner",
        "axis": "bore",
        "nominal_mm": "50",
        "lower_mm": "0",
        "upper_mm": "0.06",
    }
    first = STEP | {
        "id": "start",
        "method": "boring",
        "allowance": ALLOWANCE
        | {
            "per_side_mm": "0.935",
            "lower_mm": "-0.21",
            "upper_mm": "0.19",
        },
    }
    last = STEP | {
        "method": "reaming",
        "allowance": ALLOWANCE
        | {
            "per_side_mm": "0.115",
            "lower_mm": "0",
            "upper_mm": "0.16",
        },
    }
    # Use the lower limit as the intermediate nominal, preserving 49.77…49.93 mm.
    result = study(first, last, surface=hole, blank=BLANK | {"shape": "tube", "diameter_mm": "60"})
    stages = result["operations"][0]["transitions"]
    assert [(s["allowance"]["minimum_mm"], s["allowance"]["maximum_mm"]) for s in stages] == [
        ("0.92", "1.04"),
        ("0.065", "0.115"),
    ]
    assert result["blank"]["dimensions"]["bore_mm"] == "47.9"
    assert Decimal(result["blank"]["volume_cm3"]) > 0


def test_solid_drilling_is_the_only_exception_for_zero_starting_diameter():
    hole = SURFACE | {"kind": "inner", "axis": "bore", "nominal_mm": "10"}
    drilling = STEP | {
        "method": "drilling",
        "allowance": ALLOWANCE
        | {
            "per_side_mm": "5",
            "lower_mm": "0",
            "upper_mm": "0",
        },
    }
    result = study(drilling, surface=hole, blank=BLANK | {"diameter_mm": "30"})
    allowance = result["operations"][0]["transitions"][0]["allowance"]
    assert allowance["before_mm"] == "0" and allowance["after_mm"] == "10"
    assert allowance["minimum_mm"] == "4.99" and allowance["maximum_mm"] == "5.01"
    for bad in ({"method": "boring"}, {"allowance": drilling["allowance"] | {"upper_mm": "0.1"}}):
        with pytest.raises(ValueError):
            study(drilling | bad, surface=hole)


def test_block_one_sided_plane_and_explicit_volume():
    plane = SURFACE | {"kind": "plane", "axis": "height", "nominal_mm": "10"}
    block = BLANK | {"shape": "block", "width_mm": "20"}
    result = study(STEP, surface=plane, blank=block)
    assert result["blank"]["dimensions"]["height_mm"] == "10.5"
    assert result["blank"]["volume_cm3"] == "21" and result["blank"]["mass_kg"] == "0.16485"
    for shape in ("forging", "casting"):
        result = study(STEP, blank=BLANK | {"shape": shape, "volume_cm3": "125"})
        assert result["blank"]["mass_kg"] == "0.98125"
    with pytest.raises(ValueError):
        study(STEP, surface=plane, blank=block | {"height_mm": "10"})


@pytest.mark.parametrize(
    "method,kind,axis,minimum,initial",
    [
        ("rotation", "outer", "diameter", "0.035", "46.15"),
        ("rotation", "inner", "local", "0.035", "45.85"),
        ("centres", "outer", "diameter", "0.033", "46.146"),
        ("plane", "plane", "local", "0.037", "46.117"),
    ],
)
def test_analytic_minimum_accounts_for_size_limits(method, kind, axis, minimum, initial):
    basis = {
        "rz_um": "20",
        "defect_um": "10",
        "deviation_um": "3",
        "setup_um": "0" if method == "centres" else "4",
        "method": method,
    }
    allowance = ALLOWANCE | {"per_side_mm": None, "analytic": basis}
    result = study(STEP | {"allowance": allowance}, surface=SURFACE | {"kind": kind, "axis": axis})
    row = result["operations"][0]["transitions"][0]["allowance"]
    assert row["minimum_mm"] == minimum and row["before_mm"] == initial
    assert any("Rz" in line["formula"] for line in row["lines"])


def test_analytic_rounding_and_exclusive_input():
    basis = {
        "rz_um": "1",
        "defect_um": "0",
        "deviation_um": "1",
        "setup_um": "1",
        "method": "rotation",
    }
    allowance = ALLOWANCE | {"per_side_mm": None, "analytic": basis}
    row = study(STEP | {"allowance": allowance})["operations"][0]["transitions"][0]["allowance"]
    assert row["minimum_mm"] == "0.002415"
    for bad in (
        {"per_side_mm": "1"},
        {"analytic": None},
        {"analytic": basis | {"method": "centres"}},
        {"analytic": basis | {"method": "plane"}},
    ):
        with pytest.raises(ValueError):
            study(STEP | {"allowance": allowance | bad})


@pytest.mark.parametrize(
    "steps", [[], [STEP | {"mode": None}], [STEP, MANUAL | {"manual_source": None}]]
)
def test_draft_does_not_invent_partial_duration(steps):
    result = study(*steps, blank=None)
    assert not result["complete"] and result["issues"]
    assert result["operations"][0]["basic_min"] is None
    with pytest.raises(ValueError):
        em.duration(result["inputs"]["operations"][0])


def test_missing_dimensions_and_missing_allowance_are_reported():
    result = study(STEP | {"allowance": None, "surface_id": None}, surface=None)
    assert not result["complete"] and result["blank"]["mass_kg"] is None
    assert any(issue["transition_id"] == "t1" for issue in result["issues"])
    assert result["operations"][0]["basic_min"] == "0.5"


def test_unknown_limits_and_density_remain_unknown_in_the_draft():
    surface = SURFACE | {"lower_mm": None, "upper_mm": None}
    blank = BLANK | {"diameter_mm": "50", "density_kg_m3": None}
    result = study(STEP | {"allowance": None}, surface=surface, blank=blank)
    assert not result["complete"]
    assert result["blank"]["volume_cm3"] == "196.349541"
    assert result["blank"]["mass_kg"] is None
    assert any("плотност" in issue["message"].lower() for issue in result["issues"])
    assert any(i["surface_id"] == "s1" and "отклонен" in i["message"] for i in result["issues"])
    (row,) = result["surfaces"]
    assert row["final_mm"] == "46"
    assert row["initial_mm"] is row["total_per_side_mm"] is None
    assert not row["lines"]
    with pytest.raises(ValueError):
        study(STEP, surface=surface, blank=blank)
    for field in ("lower_mm", "upper_mm"):
        with pytest.raises(ValidationError):
            em.SurfaceInput(**(SURFACE | {field: None}))
        with pytest.raises(ValidationError):
            em.SurfaceInput(**{k: v for k, v in SURFACE.items() if k != field})
    for density in ("0", "-1", ""):
        with pytest.raises(ValidationError):
            em.BlankInput(**(blank | {"density_kg_m3": density}))


def test_incomplete_chain_does_not_skip_a_missing_allowance():
    gap = STEP | {"id": "missing", "allowance": None}
    result = study(STEP, gap, STEP | {"id": "last"})
    first, middle, last = result["operations"][0]["transitions"]
    assert last["allowance"]["before_mm"] == "47"
    assert first["allowance"] is middle["allowance"] is None
    assert result["blank"]["dimensions"]["diameter_mm"] is None
    assert result["blank"]["mass_kg"] is None
    assert result["surfaces"][0]["initial_mm"] is None
    assert result["surfaces"][0]["total_per_side_mm"] is None
    assert not result["surfaces"][0]["lines"]


@pytest.mark.parametrize(
    "method,kind,diameter,coefficient,page,minutes",
    [
        ("turning", "outer", "40", "0,17", 146, "0.17"),
        ("drilling", "inner", "10", "0,52", 146, "0.13"),
        ("boring", "inner", "20", "0,18", 146, "0.09"),
        ("reaming", "inner", "20", "0,86", 146, "0.43"),
        ("tapping", "inner", "10", "0,4", 147, "0.1"),
        ("tapping", "inner", "24", "0,4", 147, "0.24"),
        ("thread_turning", "outer", "32", "19", 147, "15.2"),
        ("thread_turning", "outer", "120", "19", 147, "57"),
    ],
)
def test_reference_estimate_is_for_all_surfaces_but_never_supplies_basic_time(
    method, kind, diameter, coefficient, page, minutes
):
    surface = SURFACE | {
        "kind": kind,
        "axis": "local",
        "nominal_mm": diameter,
        "lower_mm": None,
        "upper_mm": None,
    }
    step = STEP | {"method": method, "mode": None, "allowance": None, "estimate": ESTIMATE}
    result = study(step, MANUAL, surface=surface)
    assert not result["complete"]
    assert any(
        "режим" in i["message"] and i["transition_id"] == step["id"] for i in result["issues"]
    )
    op = result["operations"][0]
    row, manual = op["transitions"]
    assert op["basic_min"] is row["time_min"] is row["mode"] is None
    assert manual["time_min"] == "1.25"
    est = row["estimate"]
    assert est["time_min"] == est["line"]["value"] == minutes
    assert est["page"] == page and est["line"]["unit"] == "мин"
    assert est["line"]["substitution"].startswith(f"{coefficient} × {diameter} × 12,5 × 2")
    assert result["surfaces"][0]["initial_mm"] is result["surfaces"][0]["total_per_side_mm"] is None
    saved = result["inputs"]["operations"][0]
    assert saved["transitions"][0]["estimate"] == ESTIMATE
    with pytest.raises(ValueError):
        em.duration(saved)


@pytest.mark.parametrize(
    "method,kind,d",
    [
        ("tapping", "inner", "9.999999"),
        ("tapping", "inner", "24.000001"),
        ("thread_turning", "outer", "31.99"),
        ("thread_turning", "outer", "120.01"),
        ("turning", "plane", "25"),
        ("drilling", "outer", "25"),
        ("reaming", "outer", "20"),
        ("boring", "outer", "20"),
        ("tapping", "outer", "12"),
        ("thread_turning", "inner", "48"),
    ],
)
def test_estimate_rejects_wrong_diameter_or_surface(method, kind, d):
    step = STEP | {"method": method, "mode": None, "allowance": None, "estimate": ESTIMATE}
    with pytest.raises(ValueError):
        study(step, surface=SURFACE | {"kind": kind, "axis": "local", "nominal_mm": d})


def test_estimate_needs_a_source_and_excludes_explicit_mode_and_unsupported_methods():
    data = STEP | {"mode": None, "allowance": None, "estimate": ESTIMATE}
    for change in (
        {"surface_id": None},
        {"mode": STEP["mode"]},
        *({"method": m} for m in ("manual", "milling", "countersinking", "grinding")),
        *(
            {"estimate": ESTIMATE | {name: v}}
            for name, v in (
                ("length_mm", "0"),
                ("count", 0),
                ("count", 10001),
                ("count", True),
                ("source", "  "),
            )
        ),
    ):
        with pytest.raises(ValidationError):
            em.TransitionInput(**(data | change))


def test_preserve_legacy_transition_basis_when_no_estimate_is_used():
    result = study(STEP | {"estimate": None})
    stored = result["inputs"]["operations"][0]
    assert "estimate" not in stored["transitions"][0]
    assert em.duration(stored) == Decimal("0.5")


@pytest.mark.parametrize(
    "change",
    [
        {"mode": CUT | {"feed_mm_rev": "0"}},
        {"mode": CUT | {"teeth": 1}},
        {"mode": CUT | {"feed_mm_rev": "0.1", "selected_rpm": "800"}},
        {"mode": CUT | {"feed_mm_rev": "1e2"}},
        {"mode": CUT | {"count": True}},
        {"mode": CUT | {"count": 10001}},
        {"mode": CUT | {"teeth": 501}},
        {"method": "manual"},
        {"manual_min": "1"},
        {"surface_id": "unknown"},
        {"id": "сбой"},
        {"id": "bad-id "},
        {"mode": CUT | {"extra": "4"}},
        {"allowance": ALLOWANCE | {"upper_mm": "-0.2"}},
        {"allowance": ALLOWANCE | {"per_side_mm": "0.001"}},
    ],
)
def test_invalid_transitions_are_rejected(change):
    with pytest.raises(ValueError):
        study(STEP | change)


def test_duplicate_ids_limits_and_invalid_blank_dimensions():
    for bad in (
        {"surfaces": [SURFACE, SURFACE]},
        {"operations": [OP, OP]},
        {"operations": [OP | {"transitions": [STEP, STEP]}]},
        {"operations": []},
        {"surfaces": [SURFACE | {"axis": "bore"}]},
        {"surfaces": [SURFACE | {"nominal_mm": "0.01"}]},
    ):
        with pytest.raises(ValidationError):
            em.EngineeringInput.model_validate(STUDY | bad)
    with pytest.raises(ValueError):
        study(STEP, blank=BLANK | {"diameter_mm": "46"})
    with pytest.raises(ValueError):
        study(STEP, blank=BLANK | {"shape": "tube", "bore_mm": "50"})
    with pytest.raises(ValidationError):
        em.EngineeringRequest(version=True, equipment_version_id=None, inputs=STUDY)
    assert (
        em.EngineeringRequest(
            version=2, equipment_version_id=None, inputs=STUDY
        ).equipment_version_id
        is None
    )
