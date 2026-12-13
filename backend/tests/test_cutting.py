"""FR-10–13. Cutting tools are read individually from the original, versioned rows."""

from copy import deepcopy

import pytest

from app import cutting, stock


def row(label, *, number=47, unit="pcs", available="4"):
    return {
        "row_number": number,
        "raw_name": label + (", шт" if unit == "pcs" else ", компл"),
        "unit": unit,
        "available": available,
        "attributes": stock.attributes(label),
    }


def test_operation_kind_is_never_inferred_from_its_text():
    assert cutting.allowed_kinds("turning") == ("turning_tool", "drill", "reamer", "countersink")
    assert cutting.allowed_kinds("milling") == (
        "mill",
        "drill",
        "reamer",
        "countersink",
        "tap",
        "turning_tool",
    )
    assert cutting.allowed_kinds("threading") == ("tap", "drill", "turning_tool", "countersink")
    assert cutting.allowed_kinds("drilling") == ("drill", "reamer", "countersink", "tap")
    assert cutting.allowed_kinds("finishing") == ("wheel",)
    for name in ("casting", "inspection", "preparation", "drill", ""):
        assert not cutting.allowed_kinds(name)


@pytest.mark.parametrize(
    ("label", "kind"),
    [
        ("Развёртка машинная Ø10", "reamer"),
        ("Зенкер Ø10", "countersink"),
        ("Зенковка D10", "countersink"),
        ("Круг шлифовальный Ø10", "wheel"),
    ],
)
def test_additional_tool_families_require_a_real_name(label, kind):
    assert cutting.classify(row(label), kind, "pcs", "1", diameter_mm="10")["status"] == "candidate"
    assert cutting.classify(row(label), kind, "pcs", "1", diameter_mm="20") is None
    assert cutting.classify(row("Круг стальной Ø10"), kind, "pcs", "1") is None


@pytest.mark.parametrize(
    ("label", "diameter"),
    [
        ("СВЕРЛО Ф5,00х60", "5"),
        ("Сверло Ø 5.5 × 55", "5.5"),
        ("сверло ⌀5,01х11х57", "5.01"),
        ("СВЕРЛО d 09,5х92х127", "9.5"),
        ("Сверло ф0,25мм HSS", "0.25"),
        ("Сверло D=12L81 Z4", "12"),
        ("Сверло D5,5*28*66*SD6", "5.5"),
        ("Сверло Ф12 Ø12,0", "12"),
    ],
)
def test_explicit_diameter_and_original_row(label, diameter):
    source = row(label)
    before = deepcopy(source)
    result = cutting.classify(source, "drill", "pcs", "4", diameter_mm=diameter.replace(".", ","))
    assert result["diameter_mm"] == diameter and result["status"] == "candidate"
    assert result["shortage"] == "0" and result["notes"]
    # Saving a candidate read without filters revalidates the parsed diameter.
    # Both paths must retain exactly the same inventory facts and notes.
    assert cutting.classify(source, "drill", "pcs", "4") == result
    assert cutting.classify(source, "drill", "pcs", "4", diameter_mm="99") is None
    assert before == source


@pytest.mark.parametrize(
    "spec",
    [
        "10885.0250",
        "303 DS-5.0-20-A06",
        "XD10.5Z04",
        "R520 5.0",
        "10×20×120",
        "D938-A12C-1200",
        "D2104040",
        "D2241*6",
        "D19,0-D19,9",
        "D19 – D20",
        "D17-26-W16",
        "Ф8 / Ø10",
        "Ф8 Ф9",
        "Ф5 см",
        "Ф5/8",
        "Ø0",
        "хвостовик Ø8",
        "арт. D555",
    ],
)
def test_article_ranges_and_unrelated_dimensions_need_manual_verification(spec):
    result = cutting.classify(row("ФРЕЗА " + spec), "mill", "pcs", "1", diameter_mm="8")
    assert result["diameter_mm"] is None
    assert result["status"] == "clarify" and result["shortage"] is None


def test_exact_kind_and_screening_without_diameter():
    for label in ("ФРЕЗЕРНАЯ ГОЛОВКА Ф5", "РЕЗЬБОФРЕЗА Ф5", "СВЕРЛО Ф5", "НАБОР ФРЕЗА Ф5"):
        assert cutting.classify(row(label), "mill", "pcs", "1") is None
    result = cutting.classify(row("ФРЕЗА MEB 190-032R03"), "mill", "pcs", "1")
    assert result["diameter_mm"] is None and result["status"] == "candidate"
    assert any("диаметр" in note for note in result["notes"])
    cutter = row("РЕЗЕЦ ПРЯМОЙ 25х16 Т15К6")
    assert cutting.classify(cutter, "turning_tool", "pcs", "1")["diameter_mm"] is None
    assert cutting.classify(cutter, "turning_tool", "pcs", "1", diameter_mm="25") is None
    assert cutting.classify(cutter, "insert", "pcs", "1") is None


def test_each_quantity_is_checked_per_physical_row_and_unit():
    def match(source):
        return cutting.classify(source, "mill", "pcs", "2", diameter_mm="12")

    label = "Фреза концевая d12×24"
    first = match(row(label, number=12, available="1"))
    second = match(row(label, number=13, available="4"))
    assert first["status"] == "shortage" and first["shortage"] == "1"
    assert second["status"] == "candidate" and second["shortage"] == "0"
    assert match(row(label, available="0"))["shortage"] == "2"
    assert match(row(label, available="2.01"))["status"] == "clarify"
    assert match(row(label, unit="set")) is None
    assert cutting.classify(row(label, unit="set"), "mill", "set", "2")["status"] == "candidate"


@pytest.mark.parametrize("quantity", ["0", "1.2", "", None, "-5", "2e4", "010", 1, True, "1" * 16])
def test_bad_quantity_cannot_select_a_tool(quantity):
    assert cutting.classify(row("СВЕРЛО Ф14"), "drill", "pcs", quantity) is None


@pytest.mark.parametrize("diameter", ["0", "-5", "1e1", "", "1.000000", "NaN", "100000", True])
def test_bad_diameter_cannot_select_a_tool(diameter):
    assert cutting.classify(row("СВЕРЛО Ф14"), "drill", "pcs", "1", diameter_mm=diameter) is None


def test_search_normalizes_codes_sizes_and_exact_rows_without_matching_longer_sizes():
    source = row("СВЕРЛО к/хв Ф5,00х20 Р6М5", number=1087)

    def search(query):
        return cutting.classify(source, "drill", "pcs", "1", query=query)

    for query in (
        "Ø5.0",
        "Ф 5,0 × 20",
        "D5x20",
        "Сверло Р6М5",
        "1087",
        "строка 1087",
        "№1087",
        "#1087",
    ):
        assert search(query), query
    for query in ("Ø50", "К/ХВ Ф5,5", "10", "№5", "фреза", ".*"):
        assert search(query) is None, query
    source = row("СВЕРЛО Ф50")
    assert search("Ф5") is None
    source = row("СВЕРЛО Ф5,1")
    assert search("Ø5") is None
    assert cutting.classify(
        row("РЕЗЕЦ ОТОГНУТЫЙ 25х16 Т15К6"), "turning_tool", "pcs", "1", query="Т15K6 25 X 16"
    )


def test_tap_needs_the_exact_thread_and_tolerance_and_keeps_special_notes():
    def tap(name, **kwargs):
        return cutting.classify(
            row("МЕТЧИК " + name, available="1"),
            "tap",
            "pcs",
            "2",
            marking="7 отв. М5-6Н",
            **kwargs,
        )

    assert tap("M5 6H")["status"] == "shortage"
    assert tap("М5 6Н")["shortage"] == "1"
    assert tap("М5 6Н", diameter_mm="10") is None
    assert tap("М5 6Н", diameter_mm="5.0")["diameter_mm"] == "5"
    unknown = tap("M5 DIN371")
    assert unknown["status"] == "clarify" and "6H" in unknown["notes"][0]
    assert "Бесстружечный" in " ".join(tap("бесстружечный M5х0,8 6Н")["notes"])
    for other in ("M52 6H", "M56 6Н", "Р6М5 6Н", "M5 7H", "M5 М8 6Н", "М5 6h", "M5-6н"):
        assert tap(other) is None
    for missing in (None, "", "M5", "M5-6h", "M5х1,25-6Н"):
        assert cutting.classify(row("МЕТЧИК M5х0,8 6H"), "tap", "pcs", "1", marking=missing) is None
    assert (
        cutting.classify(row("МЕТЧИК M5 6Н"), "tap", "pcs", "1", marking="M5х0,8-6H")["status"]
        == "clarify"
    )
