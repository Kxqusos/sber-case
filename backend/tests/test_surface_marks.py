"""Drawing callouts are independent candidates with evidence local to each inscription."""

import pytest
from test_annotations import line, moved
from test_generic_drawing import sheet

from app.layout import Span, read_spans
from app.surface_marks import detect, other_units


@pytest.mark.parametrize(
    "label,kind,nominal,fit,length,count",
    [
        ("Ø37H7", "hole", "37", "H7", None, None),
        ("Ø62,5h8", "outer", "62.5", "h8", None, None),
        ("Ø45h6 L=30", "outer", "45", "h6", "30", None),
        ("4 отв. Ø10 глуб. 12,5", "hole", "10", None, "12.5", 4),
        ("2 отв. М12x1,75-6H глуб. 20", "tap", "12", "6H", "20", 2),
        ("М42х1-6g L=12", "thread", "42", "6g", "12", None),
    ],
)
def test_native_pdf_captures_independent_callouts(
    tmp_path, label, kind, nominal, fit, length, count
):
    path = tmp_path / "drawing.pdf"
    path.write_bytes(sheet(diameter=label, alternative="Ø88k6"))
    first, second, third = detect(read_spans(path, 1))
    assert first.span.text == label
    assert (first.kind, first.nominal_mm, first.fit) == (kind, nominal, fit)
    assert (first.length_mm, first.count) == (length, count)
    assert first.lower_mm is first.upper_mm is None
    assert second.span.text == "Ø88k6" and second.kind == "outer"
    assert third.span.text == "4 отв. M8x1,25-6H"
    assert (third.kind, third.nominal_mm, third.count, third.length_mm) == ("tap", "8", 4, None)
    assert first.span.bottom < second.span.y < third.span.y


@pytest.mark.parametrize(
    "label,kind,lower,upper",
    [
        ("2 отв. ⌀14±0,05 мм глубина 25 мм", "hole", "-0.05", "0.05"),
        ("Наружный Ø14 −0,1/−0,3 мм", "outer", "-0.3", "-0.1"),
        ("Ø14H7 (+0,018 / 0)", "hole", "0", "0.018"),
        ("Ø14h6 (0/−0,011) L = 55", "outer", "-0.011", "0"),
        ("Ø14 H7", "hole", None, None),
        ("Ø14H7+0,010", "hole", None, None),
        ("Ø14JS8", "hole", None, None),
        ("3 отв. M14×1,5-6Н", "tap", None, None),
        ("Нар. Ø14 мм", "outer", None, None),
        ("2 отв. Ø14 ММ", "hole", None, None),
    ],
)
def test_only_explicit_limits_are_read(label, kind, lower, upper):
    (mark,) = detect(line(label, 0.1, 0.1))
    assert mark.kind == kind and mark.nominal_mm == "14"
    assert (mark.lower_mm, mark.upper_mm) == (lower, upper)


@pytest.mark.parametrize(
    "label",
    [
        "Ø48",
        "Ø0H7",
        "M24",
        "М10x0-6Н",
        "Р6М5-6Н",
        "Ø14H7/h6",
        "Ø40h7(-45)",
        "Ø40H7(-0,010)",
        "Ø42k6 Ø37H7",
        "Ø42k6 25",
        "Ø1 2H7",
        "1. Обработать 2 отв. Ø14 глуб. 12",
        "Не обрабатывать Ø42h6",
        "Ø12H7 in",
        "3 отв. Ø14 глуб. 2 см",
        "3 отв. Ø14 глуб. 2 или 5",
        "3 отв. Ø14 глуб. 0",
        "Ø45h6 глуб. 3",
        "3 отв. Ø45h6",
        "3 отв. М42х1-6g",
        "0 отв. Ø10",
        "10001 отв. Ø10",
        "Нар. Ø14+0,1/+0,5",
        "Отв. Ø10 ±11",
        "Ø14H7(+0,04/−0,01)",
        "Ø14h6±0,05",
    ],
)
def test_unqualified_inconsistent_and_ambiguous_inscriptions_are_skipped(label):
    assert detect(line(label, 0.1, 0.1)) == []


def test_layout_order_duplicate_layers_and_unrelated_lengths():
    first = line("2 отв. Ø14", 0.1, 0.1)
    other = line("2 отв. Ø14", 0.6, 0.1)
    words = first + other + first + line("глуб. 21", 0.1, 0.15) + line("L=22", 0.8, 0.1)
    words += [Span("Ø45h6", [0.2, 0.2, 0.01, 0.04], 270)]
    left, right, vertical = detect(moved(words, 0.5, 0.15, 0.2))
    assert left.span.text == right.span.text == "2 отв. Ø14"
    assert left.span.right < right.span.x
    assert left.length_mm is right.length_mm is None
    assert vertical.span.rotation == 270 and vertical.span.text == "Ø45h6"


@pytest.mark.parametrize(
    "label,angle,kind,size",
    [
        ("Ø54h7(-0,021)", 270, "outer", "54"),
        ("Ø9H10(+0,058)", 90, "hole", "9"),
        ("Ø11,2H8(+0,027)", 180, "hole", "11.2"),
        ("Ø76H8", 270, "hole", "76"),
    ],
)
def test_rotated_dimensions_keep_original_region_and_unknown_limit(label, angle, kind, size):
    word = Span(label, [0.12, 0.45, 0.01, 0.08], angle)
    (mark,) = detect([word])
    assert mark.kind == kind and mark.nominal_mm == size
    assert mark.lower_mm is mark.upper_mm is None
    assert mark.span.rotation == angle
    assert mark.span.x <= word.x and mark.span.right >= word.right
    assert mark.span.y <= word.y and mark.span.bottom >= word.bottom


def test_split_rotated_tolerance_keeps_the_fragment_without_reconstructing_missing_digits():
    words = [
        Span("Ø74H8", [0.4, 0.4, 0.009, 0.02], 270),
        Span("(+0,", [0.405, 0.393, 0.004, 0.007], 270),
        Span("52)", [0.407, 0.385, 0.003, 0.007], 270),
    ]
    (mark,) = detect(words[::-1])
    assert mark.span.text == "Ø74H8 (+0, 52)" and mark.span.y < 0.385
    assert mark.lower_mm is mark.upper_mm is None
    assert mark.nominal_mm == "74" and mark.fit == "H8"


@pytest.mark.parametrize(
    "note",
    ["Все размеры в дюймах", "Единицы измерения: см", "Dimensions are in inches", "UNITS: IN"],
)
def test_explicit_foreign_units_on_another_line_disable_numeric_candidates(note):
    words = line("4 отв. Ø10 глуб. 12,5", 0.1, 0.1) + line(note, 0.2, 0.6)
    assert other_units(words[::-1])
    assert not detect(words)


def test_mm_note_and_unrelated_see_reference_are_preserved():
    words = line("Ø8H7", 0.3, 0.3) + line("Все размеры в мм. Остальное см. рис. 1", 0.2, 0.6)
    assert not other_units(words)
    assert detect(words)[0].nominal_mm == "8"


def test_variant_and_view_exclude_unrelated_thread_and_size():
    from app import drawing, vision
    from app.dimensions import Dimension
    from app.variants import Variant

    first = Span("Рис. 1", [0.1, 0.1, 0.08, 0.01])
    second = Span("Рис. 2", [0.1, 0.5, 0.08, 0.01])
    thread = Span("2 отв. M12-6H", [0.15, 0.2, 0.12, 0.01])
    size = Span("Ø63h6", [0.3, 0.6, 0.06, 0.01])
    cell = Span("27k5", [0.2, 0.9, 0.06, 0.01])
    variants = [
        Variant("00", "1", "Деталь", cell),
        Variant("02", "2", "Деталь-02", cell, diameter=cell),
    ]
    views = {"1": Dimension(reference=first), "2": Dimension(reference=second)}
    sheet_source = drawing.Drawing(
        1, {"thread": [thread]}, variants, views, [first, second, thread, size, cell]
    )
    assert [r["nominal_mm"] for r in sheet_source.surfaces("00", "1")] == ["12"]
    assert [r["nominal_mm"] for r in sheet_source.surfaces("02", "2")] == ["27", "63"]
    assert not sheet_source.surfaces("02", "1")
    assert [r["field"] for r in vision._layout(None, sheet_source, "02", "2", None)] == ["diameter"]
    views["2"] = Dimension(reference=Span("Рис. 2 (Остальное см. рис. 1)", second.bbox))
    _, referenced = vision._layout(None, sheet_source, "02", "2", None)
    assert referenced["issue"] == "referenced_view" and referenced["value"] == "M12-6H"
    assert [r["nominal_mm"] for r in sheet_source.surfaces("02", "2")] == ["27", "63"]
    sheet_source.spans += line("Все размеры в дюймах", 0.32, 0.04)
    assert not sheet_source.surfaces("02", "2")
