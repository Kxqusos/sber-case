"""Geometry regressions with invented parts and independently shifted captioned views."""

from pathlib import Path

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from app.dimensions import _views, detect
from app.layout import Span, read_spans
from app.render import read_region


@pytest.mark.parametrize(("offset", "size"), [(0, "318,75-0,4"), (110, "152,9+0,5")])
def test_shifted_vector_drawing_uses_printed_label_and_its_own_page(tmp_path, offset, size):
    path = tmp_path / "unknown.pdf"
    typeface = Path(__file__).parents[1] / "app" / "fonts" / "golos-regular.ttf"
    pdfmetrics.registerFont(TTFont("Drawing", str(typeface)))
    pdf = Canvas(str(path), pagesize=(960, 600))
    pdf.showPage()
    pdf.setFont("Drawing", 9)
    pdf.setLineWidth(0.35)
    pdf.drawString(285 + offset, 564, "Рис. 7")
    # A bigger value inside a nested dimension must not become the overall length.
    for width, baseline, label in ((226, 249, "990"), (426, 190, size)):
        left, right = 95 + offset, 95 + offset + width
        for x in (left, right):
            pdf.line(x, 442, x, baseline - 3)
        pdf.line(left, baseline, right, baseline)
        pdf.drawCentredString((left + right) / 2, baseline + 2, label)
    pdf.showPage()
    pdf.save()
    assert not detect(path, 1, read_spans(path, 1))
    views = detect(path, 2, read_spans(path, 2))
    assert set(views) == {"7"}
    box = views["7"].length
    assert box.text == size
    assert read_region(path, 2, box.bbox, 900)[1].strip() == size


def baseline(x, y, width, axis):
    return [
        Span("", [x, y, width, 0.001]),
        Span("", [x, axis, 0.001, y - axis + 0.004]),
        Span("", [x + width, axis, 0.001, y - axis + 0.004]),
    ]


def test_table_cells_and_partial_view_do_not_override_the_base():
    start = Span("Рис.4", [0.46, 0.06, 0.04, 0.01])
    captions = [
        start,
        Span("Рис.5", [0.24, 0.61, 0.04, 0.01]),
        Span("(Остальное", [0.285, 0.61, 0.056, 0.01]),
        Span("см.", [0.345, 0.61, 0.015, 0.01]),
        Span("рис.4)", [0.365, 0.61, 0.03, 0.01]),
    ]
    table = [Span("Рис.4", [0.83, 0.465, 0.025, 0.01]), Span("Рис.5", [0.83, 0.51, 0.025, 0.01])]
    lines = [Span("", [0.81, y, 0.08, 0.002]) for y in (0.45, 0.49, 0.54)]
    # The second view contains only a partial dimension whose extension lines point down.
    text = [
        Span("116,2", [0.29, 0.38, 0.02, 0.012]),
        Span("-0,3", [0.31, 0.383, 0.009, 0.008]),
        Span("60", [0.34, 0.68, 0.02, 0.012]),
    ]
    strokes = [
        *baseline(0.1, 0.4, 0.4, 0.22),
        Span("", [0.25, 0.70, 0.2, 0.002]),
        Span("", [0.25, 0.70, 0.001, 0.14]),
        Span("", [0.45, 0.70, 0.001, 0.14]),
    ]
    views = _views(captions + text + table, strokes + lines)
    assert views["4"].length.text == "116,2 -0,3"
    assert views["5"].length is None
    assert "Остальное см. рис.4" in views["5"].reference.text


def test_surface_word_requires_a_matching_designation_in_the_same_view():
    caption = Span("Рис.7", [0.46, 0.06, 0.04, 0.01])
    next_view = Span("Рис.8", [0.14, 0.61, 0.04, 0.01])
    note = [Span("поверхности", [0.68, 0.7, 0.07, 0.01]), Span("шлицев", [0.753, 0.7, 0.03, 0.009])]
    code = [
        Span("33xh5x3x7g", [0.4, 0.22, 0.005, 0.045], 270),
        Span("ГОСТ", [0.41, 0.244, 0.005, 0.019], 270),
        Span("1234-01", [0.41, 0.216, 0.005, 0.024], 270),
    ]
    words = [caption, next_view, *note]
    views = _views(words + code, [])
    assert views["7"].surface_note.text == "поверхности шлицев"
    assert views["7"].end.text == "33xh5x3x7g ГОСТ 1234-01"
    assert views["8"].surface_note is views["8"].end is None
    assert _views(words + code[:-1], [])["7"].end is None


def test_no_guess_if_an_axis_projection_or_label_is_ambiguous():
    title = Span("Рис.6", [0.35, 0.02, 0.03, 0.01])
    label = Span("310", [0.34, 0.68, 0.02, 0.01])
    nested = [Span("92", [0.22, 0.58, 0.01, 0.01])]
    lines = baseline(0.1, 0.7, 0.5, 0.2)
    assert _views([title, label], lines[:-1])["6"].length is None
    assert (
        _views([title, label], lines[:-1] + [Span("", [0.60, 0.4, 0.001, 0.3])])["6"].length is None
    )
    assert _views([title, label, Span("311", [0.34, 0.68, 0.02, 0.01])], lines)["6"].length is None
    assert _views([title, *nested], lines + baseline(0.1, 0.6, 0.25, 0.2))["6"].length is None
    assert not _views([title, title, label], lines)
    assert not _views([label], lines)


def test_missing_outer_stroke_cannot_promote_an_intermediate_dimension():
    intermediate = baseline(0.1, 0.6, 0.25, 0.2)
    labels = [Span("Рис.9", [0.35, 0.02, 0.03, 0.01]), Span("92", [0.22, 0.58, 0.01, 0.011])]
    assert _views(labels, intermediate)["9"].length.text == "92"
    incomplete = baseline(0.1, 0.7, 0.5, 0.2)[:-1]
    assert _views(labels, intermediate + incomplete)["9"].length is None


def test_cross_reference_outside_table_is_not_a_view_header():
    labels = [
        Span("Рис.5", [0.35, 0.02, 0.03, 0.01]),
        Span("см.", [0.22, 0.58, 0.03, 0.01]),
        Span("рис.5", [0.254, 0.58, 0.04, 0.01]),
    ]
    assert list(_views(labels, [])) == ["5"]
