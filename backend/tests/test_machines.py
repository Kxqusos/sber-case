"""Shortlisting must preserve physical references and the meaning of each dimension."""

from decimal import Decimal

import pytest

from app.machines import equipment_conflicts, match_machines


def row(n, spec="", *, name="Токарный станок", model="X", table="5", **meta):
    return {
        "kind": "equipment_row",
        "evidence_id": f"e{n}",
        "document_version_id": "doc",
        "page": 11,
        "metadata": {
            "row_number": str(n),
            "table": table,
            "machine": name,
            "model": model,
            **meta,
        },
        "text": f"{n} | {name} | {model} | {spec}",
    }


def test_grinding_only_on_explicitly_named_machines():
    rows = [
        row(1, name="Круглошлифовальный станок"),
        row(2, name="Печь"),
        row(3, name="Полировальный"),
    ]
    (hit,) = match_machines(rows, "finishing")
    assert hit["status"] == "candidate" and hit["row_number"] == "1"


def test_conflicting_limits_override_length_screen_and_keep_both_original_rows():
    a = row(52, "Макс Ø обработки-630мм Макс длина обработки 15мм", max_length_mm="15")
    b = row(
        53,
        "Макс. диаметр обработки - Ø630 Макс. длина обработки – 1 500мм",
        model=" x ",
        max_length_mm="1 500",
    )
    c = row(3, "Наибольшая обрабатываемая деталь Ø260 мм длиной до 179,6 мм.", model="C")
    rows = [b, c, a]
    matches = match_machines(rows, "turning", Decimal("179.6"))
    assert matches[:2] == equipment_conflicts(rows)
    assert [r["row_number"] for r in matches] == ["52", "53", "3"]
    assert [r["status"] for r in matches] == ["conflict", "conflict", "candidate"]
    assert [r["diameter_mm"] for r in matches] == ["630", "630", None]
    assert [r["max_length_mm"] for r in matches] == ["15", "1500", "179.6"]
    assert [r["spec"] for r in matches] == [i["text"] for i in [a, b, c]]
    assert matches[0]["evidence_id"] == a["evidence_id"]
    assert matches[0]["page"] == 11
    assert matches[0]["table"] == "5"


def test_index_conflict_cannot_be_overruled_by_partial_input():
    a = row(1, "Макс длина обработки 350мм", conflict="true", conflict_rows="1,8")
    assert match_machines([a], "turning", Decimal(150))[0]["status"] == "conflict"
    assert equipment_conflicts([a])[0]["status"] == "conflict"


def test_equal_limits_and_unrelated_versions_or_tables_are_not_conflicts():
    rows = [
        row(1, max_length_mm="130,0"),
        row(2, max_length_mm="130.00"),
        row(3, table="6", max_length_mm="140"),
        dict(row(4, max_length_mm="180"), document_version_id="another"),
    ]
    assert equipment_conflicts(rows) == []
    assert all(r["status"] == "unknown" for r in match_machines(rows, "turning"))


@pytest.mark.parametrize("value", ["", "–", "1 00", "0", "Infinity", "12 см", "-1", "1e10"])
def test_invalid_metadata_does_not_create_candidates(value):
    match = match_machines([row(1, max_length_mm=value)], "turning", Decimal(5))[0]
    assert match["max_length_mm"] is None and match["status"] == "unknown"


def test_diameter_conflicts_are_grouped_without_merging_unrelated_rows():
    rows = [
        row(1, "Макс. диаметр обработки Ø400 мм.", model="A"),
        row(2, "Макс. диаметр обработки Ø400 мм.", model="B"),
        row(3, "Макс. диаметр обработки Ø410 мм.", model="A", name="Обрабатывающий центр"),
        row(4, "Макс. диаметр обработки Ø420 мм.", model="B"),
    ]
    assert [r["row_number"] for r in equipment_conflicts(rows)] == ["1", "3", "2", "4"]
    assert match_machines(rows, "turning") == equipment_conflicts(list(reversed(rows)))


@pytest.mark.parametrize(
    "spec",
    [
        "Максимальная обрабатываемая длина 180 мм.",
        "Макс, длина точения, мм 180.",
        "Максимальная длина обработки — 180,00 мм",
        "Наибольшая обрабатываемая деталь: Ø190 мм. длиной до 180 мм.",
    ],
)
def test_exceeds_is_only_a_comparison_against_a_listed_dimension(spec):
    result = match_machines([row(1, spec)], "turning", Decimal("180.01"))[0]
    assert result["status"] == "exceeds" and result["max_length_mm"] == "180"
    assert "180,01" in result["reason"]


@pytest.mark.parametrize(
    "spec",
    [
        "Наибольшая длина от торца шпинделя до поверхности стола – 670 мм.",
        "Стол Ø300 мм. Максимальный описанный диаметр заготовки 500 мм.",
        "Ø 310 × 800 мм. Расстояние между центрами 600 мм.",
        "Макс длина обработки 300 мм либо макс длина обработки 900 мм.",
        "Макс. диаметр обработки 12 см. Макс. длина обработки 18 дм.",
        "Макс. диаметр обработки Ø50 мм. Макс. диаметр обработки Ø70 мм.",
    ],
)
def test_ambiguous_limit_and_unrelated_dimensions_are_not_comparable(spec):
    item = match_machines([row(1, spec)], "turning", Decimal(180))[0]
    assert (item["status"], item["max_length_mm"], item["diameter_mm"]) == ("unknown", None, None)


def test_milling_and_threading_use_explicit_names_only():
    rows = [
        row(1, "Токарный", name="Вертикально-фрезерный центр"),
        row(2, name="Заточной фрезерный"),
        row(3, name="Зубофрезерный"),
        row(4, name="Резьбошлифовальный"),
        row(5, name="Сверлильный"),
        row(6, name="Резьбонарезной станок"),
        row(7, name="Токарно-винторезный станок"),
        dict(row(8), kind="equipment_header"),
        row(9, name="Фрезерный", model="—"),
    ]
    assert [x["row_number"] for x in match_machines(rows, "turning")] == ["7"]
    assert [x["row_number"] for x in match_machines(rows, "threading")] == ["6"]
    matches = match_machines(rows, "milling")
    assert [(x["row_number"], x["status"]) for x in matches] == [
        ("1", "candidate"),
        ("9", "unknown"),
    ]
    assert matches[1]["model"] is None
    assert match_machines(rows, "unknown") == []


def test_drilling_requires_a_drilling_machine_and_still_needs_capacity_checks():
    rows = [
        row(1, name="Радиально-сверлильный станок"),
        row(2, name="Заточной станок для сверлильного инструмента"),
        row(3, name="Токарный станок"),
    ]
    (drill,) = match_machines(rows, "drilling")
    assert drill["row_number"] == "1" and drill["status"] == "candidate"
    assert "диаметров" in drill["reason"]


def test_foundry_limits_cannot_be_used_as_part_weight_or_as_machine_capacity():
    source = {
        "kind": "equipment_paragraph",
        "metadata": {"min_casting_kg": "5", "max_casting_kg": "2500"},
        "text": "Масса отливок от 5кг до 2500кг.",
        "page": 3,
        "evidence_id": "foundry",
        "document_version_id": "doc",
    }
    matches = match_machines([source, row(1, name="Печь")], "casting", Decimal("4.1"))
    assert len(matches) == 1
    item = matches[0]
    assert item["status"] == "unknown"
    assert item["spec"] == source["text"] and item["evidence_id"] == "foundry"
    assert item["machine"] and item["model"] is item["max_length_mm"] is item["row_number"] is None
    assert "отливки" in item["reason"]
