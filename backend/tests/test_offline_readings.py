"""Reading native drawing marks without OCR or model attribution."""

from pathlib import Path

import pytest
from test_drawing import drawing_pdf

from app import drawing, vision
from app.dimensions import Dimension
from app.layout import Span
from app.variants import Variant

PAGE = {"page": 1, "bbox": [0, 0, 1, 1]}


def mark(text, y=0.1):
    return Span(text, [0.15, y, 0.12, 0.04])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("MODEL_SOCKET", raising=False)
    monkeypatch.setattr(
        vision, "read_region", lambda *a, **kw: pytest.fail("Unexpected pixel scan")
    )
    monkeypatch.setattr(vision, "_infer", lambda *a, **kw: pytest.fail("Unexpected model call"))


def extract(sheet, monkeypatch, execution="00", figure="1"):
    monkeypatch.setattr(drawing, "analyze", lambda *args: sheet)
    values = vision.extract(Path("unused.pdf"), execution=execution, figure=figure, regions=[PAGE])
    assert all(v["source"] == "import" and "model_version" not in v for v in values)
    return {v["field"]: v for v in values}


def test_offline_full_drawing_uses_selected_view_and_keeps_each_arrow(monkeypatch):
    sheet = drawing.Drawing(
        1,
        {
            "designation": [mark("Вал 36")],
            "material": [mark("30ХГСА")],
            "mass": [mark("4,21")],
            "thread": [mark("6 отв. М8х1,25-6Н", 0.15), mark("M8x1.25-6H 2 отв.", 0.32)],
            "contact_patch": [
                mark("4. Проверить прилегание 3-х сфер Ø14,2Н7. Пятно контакта 76%.")
            ],
            "nitriding": [mark("7. Азотировать указанные поверхности.")],
        },
        [
            Variant("00", "1", "Вал 36", mark("Вал 36 рис. 1")),
            Variant("01", "2", "Вал 36-01", mark("Вал 36-01 рис. 2")),
        ],
        {
            "1": Dimension(
                length=mark("217,3 +0,1 −0,4"),
                end=mark("Профиль"),
                surface_note=mark("поверхности шлицев"),
            ),
            "2": Dimension(length=mark("251,2−0,5"), reference=mark("Рис. 2")),
        },
    )
    fields = extract(sheet, monkeypatch)
    assert fields["material"]["value"] == "30ХГСА"
    assert fields["mass"]["value"] == "4.21" and fields["mass"]["unit"] == "kg"
    length = fields["length"]
    assert (length["value"], length["upper"], length["lower"], length["unit"]) == (
        "217.3",
        "0.1",
        "-0.4",
        "mm",
    )
    assert length["other_value"] == "251.2" and length["related"][-1]["figure"] == "2"
    assert (
        fields["contact_patch"]["value"] == "76"
        and fields["contact_patch"]["scope"] == "3 сферы Ø14,2H7"
    )
    assert fields["shaft_end"]["value"] == "шлицевой"
    assert fields["nitriding"]["value"] == sheet.notes["nitriding"][0].text
    thread = fields["thread"]
    assert thread["value"] == "M8X1.25-6H" and thread["raw_text"].startswith("6 отв.")
    assert thread["related"][0]["raw_text"].endswith("2 отв.")
    assert thread["bbox"] != thread["related"][0]["bbox"]
    alternate = extract(sheet, monkeypatch, "01", "2")
    assert alternate["length"]["value"] == "251.2" and alternate["shaft_end"]["value"] is None
    with pytest.raises(vision.VisionError, match="invalid_evidence"):
        extract(sheet, monkeypatch, "01", "1")


def test_offline_execution_cells_are_read_from_actual_synthetic_pdf(tmp_path):
    doc = tmp_path / "random.pdf"
    doc.write_bytes(drawing_pdf())
    for execution, coating in (("09", "нет"), ("11", "Никель")):
        readings = vision.extract(doc, execution=execution, figure="6", regions=[PAGE])
        assert all(r["source"] == "import" and "model_version" not in r for r in readings)
        assert {r["field"]: r["value"] for r in readings} == {
            "diameter": "49h8",
            "coating": coating,
        }


def test_unknown_callout_and_conflicting_stamp_are_preserved_for_review(monkeypatch):
    sheet = drawing.Drawing(
        1,
        {
            "designation": [mark("Корпус 53")],
            "material": [mark("ВЧ50")],
            "thread": [mark("3 отв. M16-6H"), mark("M18-7H 2 отв.", 0.51)],
            "mass": [mark("19"), mark("21")],
        },
        [],
        {},
    )
    fields = extract(sheet, monkeypatch)
    assert fields["material"]["value"] == "ВЧ50"
    assert fields["thread"]["value"] is None and fields["thread"]["issue"] == "choose_callout"
    assert fields["mass"]["value"] is None and fields["mass"]["related"][0]["raw_text"] == "21"


@pytest.mark.parametrize(
    ("key", "raw"),
    [
        ("mass", "1,5 4,3"),
        ("mass", "25 г"),
        ("mass", "-3"),
        ("material", "См. примечание"),
        ("material", "Сталь A33 или A34"),
        ("thread", "Р6М5-6Н"),
        ("thread", "M6-6h"),
        ("thread", "M8x1"),
        ("thread", "5 отв. М6-6Н 2 отв."),
        ("contact_patch", "Пятно контакта 40% или 55%"),
        ("contact_patch", "Прилегание 75 – 80%"),
        ("contact_patch", "Пятно контакта 105%"),
        ("contact_patch", "Влажность 76%"),
        ("length", "42,8×0,5"),
        ("length", "42 ±0,1"),
        ("length", "42 см"),
        ("length", "42 16"),
        ("shaft_end", "Без шлицев"),
        ("shaft_end", "Наружная поверхность"),
    ],
)
def test_ambiguous_or_unrelated_values_are_not_guessed(key, raw):
    item = vision._text_mark(1, mark(raw), key)
    assert item["value"] is None and item["raw_text"] == raw and item["source"] == "import"


@pytest.mark.parametrize(
    "regions",
    [
        [{**PAGE, "page": 2}],
        [PAGE, PAGE],
        [{**PAGE, "id": "x"}],
        [{"page": 1, "bbox": [0, 0, 0.5, 0.5]}],
        [],
    ],
)
def test_manual_or_multiple_regions_still_require_model(regions, monkeypatch):
    monkeypatch.setattr(drawing, "analyze", lambda *_: pytest.fail("Unrequested full page"))
    with pytest.raises(vision.VisionError, match="^model_unavailable$"):
        vision.extract(Path("unused"), execution="00", figure="1", regions=regions)


@pytest.mark.parametrize(
    "notes", [{}, {"thread": [mark("M8-6H")]}, {"designation": [mark("Вал 42")]}]
)
def test_blank_or_unrecognized_sheet_uses_manual_path(monkeypatch, notes):
    with pytest.raises(vision.VisionError, match="^model_unavailable$"):
        extract(drawing.Drawing(1, notes, [], {}), monkeypatch)


def test_configured_model_does_not_silently_switch_to_offline(monkeypatch):
    sheet = drawing.Drawing(1, {"designation": [mark("Корпус 53")], "mass": [mark("15")]}, [], {})
    monkeypatch.setenv("MODEL_SOCKET", "/test.sock")

    def timeout(*_args):
        raise TimeoutError

    monkeypatch.setattr(vision, "_scan", timeout)
    with pytest.raises(vision.VisionError, match="^model_timeout$"):
        extract(sheet, monkeypatch)
