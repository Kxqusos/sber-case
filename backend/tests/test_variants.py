"""AT-06. Read labels by their position and never copy an adjacent coating."""

from pathlib import Path

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from app.layout import Span, read_spans
from app.render import read_region
from app.variants import detect


def word(text, x, y, width=0.035):
    return Span(text, [x - width / 2, y - 0.005, width, 0.01])


def execution_table():
    # A fictional four-column table, with a merged figure and two types of size cell.
    return [
        word("Обозначение", 0.12, 0.10, 0.09),
        word("Размер", 0.24, 0.10, 0.05),
        word("Ø", 0.28, 0.10, 0.01),
        word("Д", 0.30, 0.10, 0.01),
        word("Покрытие", 0.37, 0.10, 0.048),
        word("поверхности", 0.42, 0.10, 0.046),
        word("Л", 0.45, 0.10, 0.01),
        word("Рис.", 0.54, 0.10),
        word("Узел", 0.105, 0.14),
        word("78", 0.145, 0.14),
        word("Узел 78-01", 0.12, 0.18),
        word("Узел 78-02", 0.12, 0.22),
        word("Узел 78-03", 0.12, 0.26),
        word("11f6", 0.26, 0.15),
        word("ГОСТ", 0.235, 0.17),
        word("123-99", 0.285, 0.17),
        word("32h7", 0.26, 0.24),
        word("нет", 0.40, 0.14),
        word("П12", 0.40, 0.18),
        word("П4", 0.40, 0.22),
        word("Хтв.50", 0.40, 0.26),
        word("Рис.7", 0.54, 0.16),
        word("Рис.", 0.525, 0.24),
        word("8", 0.565, 0.24),
    ]


@pytest.mark.parametrize("factor,dx,dy", [(1.0, 0.0, 0.0), (0.53, 0.4, 0.24), (1.3, 0.1, 0.4)])
def test_shifted_table_preserves_distinct_coatings_of_the_same_figure(factor, dx, dy):
    words = [
        Span(w.text, [w.x * factor + dx, w.y * factor + dy, w.w * factor, w.h * factor])
        for w in reversed(execution_table())
    ]
    rows = detect(words)
    assert [r.execution for r in rows] == ["00", "01", "02", "03"]
    assert [r.figure for r in rows] == ["7", "7", "8", "8"]
    assert rows[0].designation == "Узел 78"
    assert rows[0].diameter.text == "11f6 ГОСТ 123-99"
    assert rows[2].diameter == rows[3].diameter
    assert rows[3].diameter.text == "32h7"
    assert [r.coating.text for r in rows] == ["нет", "П12", "П4", "Хтв.50"]
    expected = next(w for w in words if w.text == "Хтв.50")
    assert rows[3].coating.x < expected.x < expected.right < rows[3].coating.right
    assert rows[3].row.y <= expected.y < expected.bottom <= rows[3].row.bottom
    assert rows[2].row.bottom < expected.y


def test_two_columns_without_coating_or_diameter():
    words = [
        word("Обозначение", 0.5, 0.54),
        word("Рис", 0.7, 0.54),
        word("Винт 94", 0.5, 0.57),
        word("5", 0.7, 0.57),
        word("Винт 94-13", 0.5, 0.60),
        word("3", 0.7, 0.60),
    ]
    assert [(r.execution, r.figure, r.diameter, r.coating) for r in detect(words)] == [
        ("00", "5", None, None),
        ("13", "3", None, None),
    ]


def test_missing_coating_stays_unknown():
    rows = detect([w for w in execution_table() if w.text not in {"нет", "П4", "Хтв.50"}])
    assert [r.coating.text if r.coating else None for r in rows] == [None, "П12", None, None]


@pytest.mark.parametrize(
    "size,finish,has_size,has_finish",
    [
        ("Размер Б", "Покрытие поверхности К", False, False),
        ("Размер Ø Д", "Покрытие поверхности К", True, False),
        ("Размер Ø Б", "Покрытие поверхности Л", False, True),
        ("Размер", "Покрытие", False, False),
        ("Размер Д", "Покрытие Л", False, False),
        ("Масса", "Обработка", False, False),
    ],
)
def test_unknown_headers_do_not_relabel_data_or_shift_neighbours(
    size, finish, has_size, has_finish
):
    table = execution_table()
    table[1:7] = [word(size, 0.26, 0.10), word(finish, 0.40, 0.10)]
    rows = detect(table)
    assert [r.figure for r in rows] == ["7", "7", "8", "8"]
    for row in rows:
        assert (row.diameter is not None) is has_size
        assert (row.coating is not None) is has_finish


def test_wrong_letters_in_split_headers_cannot_bind_either_field():
    rows = detect(
        [Span({"Д": "Б", "Л": "К"}.get(w.text, w.text), w.bbox) for w in execution_table()]
    )
    assert len(rows) == 4
    assert all(r.diameter is None and r.coating is None for r in rows)


def test_incomplete_or_conflicting_table_is_not_a_source_of_figures():
    table = execution_table()
    assert detect([]) == []
    assert detect([w for w in table if w.text != "Обозначение"]) == []
    assert detect([w for w in table if w.text != "Рис.7"]) == []
    assert detect(table + [word("Рис.9", 0.54, 0.14)]) == []
    assert detect(table + [word("Узел 78-02", 0.12, 0.30)]) == []
    assert detect([Span(w.text, w.bbox, 90) for w in table]) == []


def test_native_text_and_rendered_cell_agree(tmp_path):
    """Run through PDFium on an unrelated designation with an alternative column order."""
    path = tmp_path / "drawing.pdf"
    fonts = Path(__file__).parents[1] / "app" / "fonts"
    pdfmetrics.registerFont(TTFont("TableTest", str(fonts / "golos-regular.ttf")))
    pdf = Canvas(str(path), pagesize=(660, 450))
    pdf.setFont("TableTest", 10)
    for x, label in enumerate(["Обозначение", "Рис.", "Размер Ø Д", "Покрытие поверхности Л"]):
        pdf.drawCentredString(100 + x * 140, 400, label)
    # Do not rely on text stream order or default to a particular base execution.
    pdf.drawCentredString(520, 344, "Никель")
    pdf.drawCentredString(100, 344, "Фланец 9-17")
    pdf.drawCentredString(100, 372, "Фланец 9-12")
    pdf.drawCentredString(380, 358, "45g8")
    pdf.drawCentredString(240, 358, "Рис. 3")
    pdf.drawCentredString(520, 372, "нет")
    pdf.save()

    left, right = detect(read_spans(path, 1))
    assert (left.execution, right.execution) == ("12", "17")
    assert left.figure == right.figure == "3"
    assert left.diameter == right.diameter
    for cell in (left.diameter, left.coating, right.coating):
        _, text = read_region(path, 1, cell.bbox, 512)
        assert text.strip() == cell.text
