"""Positioned thread groups must refer to the same source in the passport and route."""

from pathlib import Path

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from test_annotations import line

from app import annotations, drawing, surface_marks
from app.layout import Span
from app.surface_marks import thread_callout


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
@pytest.mark.parametrize("offset", [-18, 18])
def test_stacked_quantity_attaches_to_its_own_rotated_mark(tmp_path, angle, offset):
    pdfmetrics.registerFont(
        TTFont("ThreadLayout", str(Path(__file__).parents[1] / "app/fonts/golos-regular.ttf"))
    )
    path = tmp_path / "layout.pdf"
    pdf = Canvas(str(path), pagesize=(720, 500))
    pdf.setFont("ThreadLayout", 12)
    for x, quantity in ((150, 5), (500, 7)):
        pdf.saveState()
        pdf.translate(x, 250)
        pdf.rotate(angle)
        pdf.drawString(0, 0, "М16×1,5-6Н")
        pdf.drawString(0, offset, f"{quantity} отв.")
        pdf.restoreState()
    pdf.save()

    sheet = drawing.analyze(path, 1)
    notes = sorted(sheet.notes["thread"], key=lambda n: n.x)
    surfaces = sorted(sheet.surfaces("00", "1"), key=lambda m: m["bbox"][0])
    assert len(notes) == len(surfaces) == 2
    for n, mark, quantity in zip(notes, surfaces, (5, 7), strict=True):
        assert mark["kind"] == "tap" and mark["count"] == quantity
        assert mark["nominal_mm"] == "16" and mark["pitch_mm"] == "1.5"
        assert mark["length_mm"] is None
        assert mark["bbox"] == n.bbox and mark["raw_text"] == n.text
        assert thread_callout(n.text) == ("М16×1,5-6Н", quantity)
        assert n.text.startswith(str(quantity)) == (offset > 0)
    assert notes[0].right < notes[1].x


def test_grouped_and_standalone_marks_survive_together():
    left = line("3 отв. M16-6H", 0.1, 0.1)
    right = line("3 отв. M16-6H", 0.6, 0.1)
    upper = line("М12-7Н", 0.3, 0.05)
    words = right + left + upper + left
    notes = annotations.detect(words)["thread"]
    marks = surface_marks.detect(list(reversed(words)))
    assert len(notes) == len(marks) == 3
    assert [m.count for m in marks] == [None, 3, 3]
    assert sorted(n.bbox for n in notes) == sorted(m.span.bbox for m in marks)
    assert notes[0].right < notes[1].x and notes[0].text == notes[1].text


@pytest.mark.parametrize(
    "label,expected,count",
    [
        ("5×М16-6Н", "М16-6Н", 5),
        ("4 x M9×1,25-7H", "M9×1,25-7H", 4),
        ("2 отв.М14-7Н", "М14-7Н", 2),
        ("M16-6H 3 отв.", "M16-6H", 3),
        ("М 16 х 1,5 - 6Н 3 отверстия", "М16х1,5-6Н", 3),
        ("3 отв. М12-6Н глуб. 15", "М12-6Н", 3),
        ("M16×2-6H", "M16×2-6H", None),
    ],
)
def test_explicit_multiplicity_is_not_thread_pitch(label, expected, count):
    assert thread_callout(label) == (expected, count)
    (mark,) = surface_marks.detect(line(label, 0.1, 0.4))
    assert mark.kind == "tap" and mark.count == count
    assert mark.span.text == label


@pytest.mark.parametrize(
    "label",
    [
        "5×М16",
        "2×М16-6g",
        "Нар. М16-6H",
        "3 отв. М16-6Н 8 отв.",
        "2x M8-6H 3 отв.",
        "M16-6H или М16-7Н",
        "Р6М5-6Н",
        "Не обрабатывать М16-6Н",
        "М16-6Н 0 отв.",
        "М16-6Н 10001 отв.",
        "М16х0-6Н",
        "2× М16-6Н глуб. 0",
    ],
)
def test_unqualified_or_conflicting_labels_are_not_thread_groups(label):
    assert thread_callout(label) is None
    assert "thread" not in annotations.detect(line(label, 0.3, 0.1))


def test_shared_count_is_not_applied_to_two_nearby_marks():
    words = line("М16-6Н", 0.25, 0.10) + line("5 отв.", 0.25, 0.12)
    words += line("М12-7Н", 0.25, 0.14)
    marks = surface_marks.detect(words)
    assert [m.count for m in marks] == [None, None]
    assert [m.span.text for m in marks] == ["М16-6Н", "М12-7Н"]


@pytest.mark.parametrize(
    "neighbors",
    [
        line("3 отв.", 0.20, 0.18) + line("2 отв.", 0.20, 0.22),
        line("3 отв.", 0.28, 0.22),
        line("3 отв.", 0.20, 0.25),
        line("3 отв.", 0.20, 0.224) + line("30", 0.20, 0.212),
        line("См. 3 отв.", 0.18, 0.22),
        line("3", 0.20, 0.22),
        [Span("3 отв.", [0.20, 0.22, 0.02, 0.01], 180)],
    ],
)
def test_competing_or_unrelated_quantities_stay_unassigned(neighbors):
    (mark,) = surface_marks.detect(line("М16-6Н", 0.20, 0.2) + neighbors)
    assert mark.count is None and mark.span.text == "М16-6Н"


def test_conflicting_second_count_never_generates_an_estimate():
    words = line("2 отв. М16-6Н глуб. 12", 0.2, 0.2) + line("4 отв.", 0.2, 0.22)
    assert not surface_marks.detect(words)
