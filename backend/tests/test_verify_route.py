"""Black-box checks against synthetic JSON, without importing the application."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify-route.py"


def run(tmp_path, *plans):
    files = []
    for i, data in enumerate(plans):
        path = tmp_path / f"sample-{i}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        files.append(path)
    proc = subprocess.run(
        [sys.executable, "-I", "-S", str(SCRIPT), *files],
        capture_output=True,
        check=False,
        text=True,
        cwd=tmp_path,
    )
    assert not proc.stderr
    return proc.returncode, json.loads(proc.stdout)


def plan():
    rules = [
        {"category": category, "value": value, "unit": unit, "source": "Замер из примера"}
        for category, value, unit in (
            ("auxiliary", "0.36", "min"),
            ("service_rest", "10", "percent"),
            ("setup_total", "5", "min"),
        )
    ]
    totals = {
        "batch_size": 25,
        "piece_min": "1.1",
        "setup_min": "5",
        "unit_min": "1.3",
        "batch_min": "32.5",
    }
    timing = dict(
        basic_min="0.64",
        auxiliary_min="0.36",
        allowances_min="0.1",
        operative_min="1",
        items=[{"manual": r, "quantity": 1} for r in rules],
        components=[
            {"rule": r, "minutes": n, "quantity": 1}
            for r, n in zip(rules, ("0.36", "0.1", "5"), strict=True)
        ],
        **totals,
    )
    turn = {
        "id": "turn",
        "transitions": [
            {
                "id": "t1",
                "method": "turning",
                "surface_id": "shaft",
                "allowance": {"per_side_mm": "1", "lower_mm": "-0.12", "upper_mm": "0.12"},
                "mode": {
                    "diameter_mm": "40",
                    "length_mm": "30",
                    "approach_mm": "1",
                    "overrun_mm": "1",
                    "speed_m_min": "100",
                    "selected_rpm": "500",
                    "feed_mm_rev": "0.2",
                    "count": 2,
                },
            }
        ],
    }
    drill = {
        "id": "drill",
        "transitions": [
            {
                "id": "t2",
                "method": "drilling",
                "surface_id": "hole",
                "estimate": {"length_mm": "25", "count": 4, "source": "Синтетический пример"},
            }
        ],
    }
    mode = {"rpm": "500", "speed_m_min": "62.831853", "feed_mm_min": "100", "time_min": "0.64"}
    turning = {
        "id": "t1",
        "mode": mode,
        "time_min": "0.64",
        "allowance": {
            "before_mm": "40",
            "after_mm": "38",
            "minimum_mm": "0.95",
            "maximum_mm": "1.05",
        },
    }
    drilling = {
        "id": "t2",
        "time_min": None,
        "estimate": {"page": 146, "time_min": "0.52", "line": {"value": "0.52"}},
    }
    inputs = {
        "operations": [turn, drill],
        "surfaces": [
            {
                "id": "shaft",
                "kind": "outer",
                "axis": "diameter",
                "nominal_mm": "38",
                "lower_mm": "-0.02",
                "upper_mm": "0.02",
            },
            {
                "id": "hole",
                "kind": "inner",
                "axis": "local",
                "nominal_mm": "10",
                "lower_mm": None,
                "upper_mm": None,
            },
        ],
        "blank": {"shape": "round", "length_mm": "100", "density_kg_m3": None},
    }
    return {
        "batch_size": 25,
        "operations": [
            {
                "id": "turn",
                "timing": timing,
                "transition_time_min": "0.64",
                "transition_basis": turn,
            },
            {"id": "drill", "transition_time_min": None, "transition_basis": drill},
        ],
        "engineering": {
            "inputs": inputs,
            "operations": [
                {"id": "turn", "basic_min": "0.64", "transitions": [turning]},
                {"id": "drill", "basic_min": None, "transitions": [drilling]},
            ],
            "surfaces": [
                {"id": "shaft", "initial_mm": "40", "final_mm": "38", "total_per_side_mm": "1"},
                {"id": "hole", "initial_mm": None, "final_mm": "10", "total_per_side_mm": None},
            ],
            "blank": {
                "dimensions": {"diameter_mm": "40", "length_mm": "100"},
                "volume_cm3": "125.663706",
                "mass_kg": None,
            },
        },
        "time_summary": dict(
            operation_count=2, timed_count=1, complete=False, batch_hours="0.541667", **totals
        ),
    }


def test_offline_verification_distinguishes_estimates_and_partial_coverage(tmp_path):
    status, (report, empty) = run(tmp_path, plan(), {"operations": []})
    assert status == 0, report
    assert report["numeric_checks"] >= 20
    assert report["surfaces"] == report["transitions"] == report["operations"] == 2
    assert report["estimates"] == 1 and report["estimate_sum_min"] == "0.52"
    assert report["coverage"]["unknown_transition_times"] == 1
    assert report["coverage"]["untimed_operations"] == 1
    assert report["coverage"]["limits"] == 1
    assert not empty["errors"] and empty["estimate_sum_min"] is None


def test_analytic_prior_limits_and_solid_drilling_without_a_mode(tmp_path):
    p = plan()
    study = p["engineering"]
    # Zmin = (450 + 0 + hypot(300,400)) / 1000 = 0.95
    inputs = study["inputs"]
    inputs["operations"][0]["transitions"][0]["allowance"].update(
        per_side_mm=None,
        analytic={
            "rz_um": "450",
            "defect_um": "0",
            "deviation_um": "300",
            "setup_um": "400",
            "method": "rotation",
        },
    )
    inputs["surfaces"][1].update(lower_mm="0", upper_mm="0.02")
    inputs["operations"][1]["transitions"][0]["allowance"] = {
        "lower_mm": "0",
        "upper_mm": "0",
        "per_side_mm": "5",
    }
    study["surfaces"][1].update(initial_mm="0", total_per_side_mm="5")
    study["operations"][1]["transitions"][0]["allowance"] = {
        "before_mm": "0",
        "after_mm": "10",
        "minimum_mm": "5",
        "maximum_mm": "5.01",
    }
    status, (report,) = run(tmp_path, p)
    assert status == 0, report
    assert report["coverage"]["allowances"] == report["coverage"]["limits"] == 2
    assert report["coverage"]["unknown_transition_times"] == 1


@pytest.mark.parametrize(
    "method,kind,d,minutes,page",
    [
        ("turning", "outer", 40, "0.68", 146),
        ("drilling", "inner", 10, "0.52", 146),
        ("boring", "inner", 20, "0.36", 146),
        ("reaming", "inner", 20, "1.72", 146),
        ("tapping", "inner", 12, "0.48", 147),
        ("thread_turning", "outer", 48, "91.2", 147),
    ],
)
def test_estimated_groups_never_contribute_to_batch_totals(
    tmp_path, method, kind, d, minutes, page
):
    p = plan()
    study = p["engineering"]
    study["inputs"]["operations"][1]["transitions"][0]["method"] = method
    study["inputs"]["surfaces"][1].update(kind=kind, nominal_mm=str(d))
    study["surfaces"][1]["final_mm"] = str(d)
    study["operations"][1]["transitions"][0]["estimate"] = {
        "time_min": minutes,
        "line": {"value": minutes},
        "page": page,
    }
    status, (report,) = run(tmp_path, p)
    assert status == 0 and report["estimate_sum_min"] == minutes


@pytest.mark.parametrize(
    "change,expected",
    [
        (lambda p: p["time_summary"].update(batch_min="45.5"), "batch_min"),
        (
            lambda p: p["operations"][1]["transition_basis"]["transitions"][0].update(
                surface_id="unknown"
            ),
            "surface_id",
        ),
        (
            lambda p: p["engineering"]["operations"][0]["transitions"][0]["allowance"].update(
                minimum_mm="0.85"
            ),
            "minimum_mm",
        ),
        (
            lambda p: p["engineering"]["operations"][1]["transitions"][0]["estimate"].update(
                time_min="0.13"
            ),
            "estimate",
        ),
        (
            lambda p: p["engineering"]["operations"][0]["transitions"][0]["mode"].update(rpm="600"),
            "rpm",
        ),
        (lambda p: p["engineering"]["blank"].update(mass_kg="0"), "mass_kg"),
        (
            lambda p: p["engineering"]["surfaces"][1].update(total_per_side_mm="0"),
            "total_per_side_mm",
        ),
    ],
)
def test_bad_files_fail_without_hiding_results_for_other_files(tmp_path, change, expected):
    edited = plan()
    change(edited)
    status, (bad, good) = run(tmp_path, edited, plan())
    assert status == 1 and not good["errors"]
    assert any(expected in problem for problem in bad["errors"]), bad
