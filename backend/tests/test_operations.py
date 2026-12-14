"""The suggested sequence cannot assign a machine or silently reuse a different drawing."""

import pytest
from test_machines import row

from app.operations import build_operations


def reading(value, ref="drawing", confirmed=False, **details):
    return {"value": value, "confirmed": confirmed, "evidence_ids": [ref], **details}


@pytest.mark.parametrize("confirmed, status", [(False, "unknown"), (True, "candidate")])
def test_only_confirmed_length_screens_candidates_and_does_not_hide_conflicts(confirmed, status):
    entries = [row(i, model=f"M{i}", max_length_mm="420") for i in range(1, 21)]
    entries.extend([row(52, max_length_mm="15"), row(53, max_length_mm="1500")])
    fields = {
        "length": reading("179.6", confirmed=confirmed, unit="mm", lower="-0.2"),
        "shaft_end": reading("шлицевой", "end"),
        "thread": reading("M5-6H", evidence_ids=["first", "second"]),
        "contact_patch": reading("80", unit="%", scope="8 сфер Ø23,5H6"),
    }
    plan = build_operations("shaft", fields, entries)
    assert [o["number"] for o in plan] == ["005", "010", "015", "020", "025"]
    assert all(o["evidence_ids"] for o in plan)
    assert "нижнее отклонение −0,2 мм" in plan[1]["reason"]
    assert [m["status"] for m in plan[1]["machines"]] == ["conflict"] * 2 + [status] * 20
    assert not plan[2]["machines"] and not plan[3]["machines"]
    assert plan[3]["evidence_ids"] == ["first", "second"]
    assert plan[-1]["surface"] == "8 сфер Ø23,5H6"


def test_partial_view_does_not_borrow_length_or_assign_coating():
    fields = {
        "diameter": reading("25k5"),
        "coating": reading("нет"),
        "contact_patch": reading("80", unit="%"),
    }
    plan = build_operations("shaft", fields, [row(19, max_length_mm="420")])
    assert [op["kind"] for op in plan] == ["turning", "inspection"]
    assert plan[0]["machines"][0]["status"] == "unknown"
    assert "длину по выбранному рисунку" in " ".join(plan[0]["needs"])
    assert "сфер" not in str(plan)
    fields["coating"] = reading("Хтв.24", "coating")
    coating = build_operations("shaft", fields, [])[1]
    assert coating["kind"] == "finishing" and coating["evidence_ids"] == ["coating"]


def test_housing_uses_separate_evidence_for_prohibitions_and_exceptions():
    fields = {
        "mass": reading("4.1", unit="kg"),
        "casting_accuracy": reading("3. Точность отливки 11-0-0-10"),
        "prohibited_defects": reading("9. В канавке поры не допускаются.", "forbidden"),
        "allowed_defects": reading("10. На остальных участках допускаются поры.", "other"),
    }
    plan = build_operations("housing", fields, [])
    assert [op["kind"] for op in plan] == ["casting", "milling", "inspection", "inspection"]
    assert "массу отливки" in " ".join(plan[0]["needs"])
    assert [op["evidence_ids"] for op in plan[-2:]] == [["forbidden"], ["other"]]
    generic = build_operations("unknown", fields, [])
    assert [o["kind"] for o in generic] == ["casting", "inspection", "inspection"]
    assert "корпус" not in str(generic).lower()
    assert generic[1]["evidence_ids"] == ["forbidden"]
    assert build_operations("housing", {}, []) == []


def test_generic_route_requires_observable_features():
    assert build_operations("unknown", {"length": reading("75", unit="mm")}, []) == []
    assert (
        build_operations(
            "unknown", {"diameter": reading("75"), "shaft_end": reading("шлицевой")}, []
        )
        == []
    )
    assert build_operations("unknown", {"material": reading("случайный текст")}, []) == []
    assert build_operations("unknown", {"thread": reading("M8-6H", evidence_ids=[])}, []) == []
    assert build_operations("unknown", {"coating": reading("нет")}, []) == []
    (step,) = build_operations("unknown", {"diameter": reading("62H7")}, [])
    assert "62H7" in step["reason"] and "уточнить" in " ".join(step["needs"]).lower()
    assert not step["machines"]
