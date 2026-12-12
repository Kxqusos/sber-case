"""Geometry and grounding checks for FR-06..09 and native drawing text."""

import pytest

from app.annotations import detect
from app.layout import Span


def line(text, x, y, height=0.01):
    words = []
    for token in text.split():
        width = len(token) * height * 0.45
        words.append(Span(token, [x, y, width, height]))
        x += width + 0.23 * height
    return words


def stamp():
    return [
        *line("Масса Масштаб", 0.52, 0.60),
        *line("7,34", 0.52, 0.64),
        *line("1:2", 0.55, 0.64),
        *line("Листов", 0.52, 0.67),
        *line("Кронштейн 578", 0.42, 0.56),
        *line("Сталь 42ХД ГОСТ 1234-56", 0.39, 0.69),
        *line("1. Материал-заменитель: ВЧ-39 ГОСТ 1234-56.", 0.21, 0.18),
    ]


def moved(items, scale, dx, dy):
    return [
        Span(w.text, [w.x * scale + dx, w.y * scale + dy, w.w * scale, w.h * scale], w.rotation)
        for w in reversed(items)
    ]


@pytest.mark.parametrize("scale,dx,dy", [(1.0, 0.0, 0.0), (0.5, 0.19, 0.42), (1.2, 0.15, 0.01)])
def test_stamp_moves_with_anchors_and_keeps_substitutes_separate(scale, dx, dy):
    words = moved(stamp(), scale, dx, dy)
    fields = detect(words + words)
    assert fields["designation"][0].text == "Кронштейн 578"
    assert fields["material"][0].text == "42ХД"
    assert len(fields["mass"]) == 1
    mass = fields["mass"][0]
    assert mass.text == "7,34"
    assert mass.cx == pytest.approx((0.52 + 0.009) * scale + dx)
    assert mass.cy == pytest.approx(0.645 * scale + dy)
    assert "ВЧ-39" in fields["substitutes"][0].text


def test_replacement_is_never_an_alternative_source_for_the_missing_primary_grade():
    words = [w for w in stamp() if w.text != "42ХД"]
    assert "material" not in detect(words)
    assert "material" not in detect(line("1. Материал заменитель ВЧ35 ГОСТ 1234", 0.3, 0.4))


def test_ambiguous_mass_and_unrelated_numeric_cells_do_not_supply_a_value():
    assert "mass" not in detect(stamp() + line("19", 0.52, 0.62))
    assert "mass" not in detect(line("Масса", 0.2, 0.3) + line("45", 0.2, 0.32))
    assert not detect([])


def test_different_marks_and_identical_callouts_have_distinct_anchors():
    first = line("9 отв. М6-5Н", 0.32, 0.13)
    second = line("9 отв. М6-5Н", 0.63, 0.13)
    stacked = line("M24х1,5-7H", 0.13, 0.5) + line("3 отв.", 0.13, 0.521)
    unrelated = line("М12-5Н Р6М5-6Н М42х1-6g", 0.18, 0.83)
    marks = detect(first + first + unrelated + stacked + second)["thread"]
    assert [mark.text for mark in marks] == ["9 отв. М6-5Н", "9 отв. М6-5Н", "M24х1,5-7H 3 отв."]
    assert marks[0].right < marks[1].x
    assert marks[2].bottom > stacked[-1].bottom


def test_external_thread_steel_grade_and_unrelated_view_are_not_hole_groups():
    data = line("М5-6g М42х1-6h Р6М5-6Н 12 отв.", 0.1, 0.22)
    data.append(Span("M16-5H", [0.2, 0.47, 0.01, 0.05], 270))
    assert "thread" not in detect(data)
    assert detect(line("М24×1,5-7Н", 0.4, 0.2))["thread"][0].text == "М24×1,5-7Н"


def test_reordered_subclauses_and_exception_stay_in_separate_paragraphs():
    lines = [
        line("14. Точность отливки 9-5-8 см 0,7 ГОСТ 113.", 0.27, 0.28),
        line("15. Не допускаются раковины и поры:", 0.27, 0.30),
        line("а) на плоскости А;", 0.29, 0.32),
        line("б) между Ø22 и Ø88.", 0.29, 0.34),
        line("16. На остальных участках допускаются", 0.27, 0.36),
        line("несквозные раковины до 0,1 мм.", 0.27, 0.38),
        line("17. Притупить кромки.", 0.27, 0.40),
        line("Не относится к этому блоку.", 0.71, 0.34),
    ]
    fields = detect(moved([w for row in lines for w in row], 0.6, 0.0, 0.04))
    assert fields["casting_accuracy"][0].text.endswith("см 0,7 ГОСТ 113.")
    ban, allowed = fields["prohibited_defects"][0], fields["allowed_defects"][0]
    assert ban.text.endswith("а) на плоскости А; б) между Ø22 и Ø88.")
    assert allowed.text.startswith("16.") and allowed.text.endswith("0,1 мм.")
    assert ban.bottom < allowed.y


def test_percent_and_nitriding_follow_their_own_numbers_instead_of_fixed_indices():
    data = [
        *line("1. 20...30 HRC", 0.3, 0.11),
        *line("2. Азотировать 9 сфер Ø44,7Н6.", 0.3, 0.13),
        *line("3. Пятно контакта", 0.3, 0.15),
        *line("должно быть ≥ 73%.", 0.3, 0.17),
        *line("4. Проверить 12%.", 0.3, 0.19),
    ]
    fields = detect(data)
    assert [s.text for s in fields["nitriding"]] == ["2. Азотировать 9 сфер Ø44,7Н6."]
    assert [s.text for s in fields["contact_patch"]] == ["3. Пятно контакта должно быть ≥ 73%."]
