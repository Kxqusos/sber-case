"""RAG source provenance and geometry, independent of the evaluation set."""

from pathlib import Path

import pytest

from app import corpus, dimensions
from app.layout import Span
from app.pdf import InvalidDocument


def words(line, x, y):
    output = []
    for token in line.split():
        size = 0.004 * len(token)
        output.append(Span(token, [x, y, size, 0.01]))
        x += size + 0.004
    return output


def test_non_evaluated_sections_are_kept_separate_from_named_requirements(tmp_path, monkeypatch):
    lines = [
        words("7. Притупить кромки.", 0.14, 0.2),
        words("8. Запрещены раковины и поры:", 0.14, 0.22),
        words("а) между Ø13 и Ø24.", 0.15, 0.24),
        words("9. На остальных участках допускаются поры.", 0.14, 0.26),
        words("Масса Масштаб", 0.52, 0.60),
        words("3,01", 0.52, 0.64),
        words("Блок 16", 0.42, 0.56),
        words("Сталь 64Г ГОСТ 1454-16", 0.39, 0.69),
        words("12 отв. М9-6Н", 0.32, 0.13),
        words("12 отв. М9-6Н", 0.63, 0.13),
    ]
    spans = [s for line in reversed(lines) for s in line]
    monkeypatch.setattr(corpus, "read_spans", lambda *_: spans)
    blocks = corpus.chunks(tmp_path / "hidden-answer.pdf", 1, kind="drawing")
    assert all("hidden-answer" not in str(item) for item in blocks)
    assert all(item["metadata"]["designation"] == "Блок 16" for item in blocks)
    title = next(item for item in blocks if item["kind"] == "title")
    assert title["metadata"]["mass"] == "3,01"
    assert title["metadata"]["material"] == "64Г"
    clauses = {item["metadata"]["clause"]: item for item in blocks if item["kind"] == "requirement"}
    assert set(clauses) == {"7", "8", "9"}
    assert "Ø13" in clauses["8"]["text"] and "остальных" not in clauses["8"]["text"]
    assert clauses["8"]["metadata"]["field"] == "prohibited_defects"
    assert clauses["9"]["metadata"]["field"] == "allowed_defects"
    arrows = [b for b in blocks if b["kind"] == "thread"]
    assert len(arrows) == 2 and arrows[0]["text"] == arrows[1]["text"]
    assert arrows[0]["address"] != arrows[1]["address"]


def test_shared_cells_and_scope_follow_printed_figures(tmp_path, monkeypatch):
    spans = [
        Span("Обозначение", [0.1, 0.1, 0.09, 0.01]),
        Span("Рис.", [0.3, 0.1, 0.06, 0.01]),
        Span("Покрытие поверхности Л", [0.5, 0.1, 0.12, 0.01]),
        Span("Вал 42-16", [0.1, 0.14, 0.08, 0.01]),
        Span("Вал 42-17", [0.1, 0.18, 0.08, 0.01]),
        Span("Рис.8", [0.3, 0.16, 0.06, 0.01]),
        Span("Хтв.50", [0.5, 0.14, 0.08, 0.01]),
        Span("нет", [0.5, 0.18, 0.08, 0.01]),
    ]
    dim = dimensions.Dimension(length=Span("35−0,1", [0.12, 0.35, 0.1, 0.02]))
    monkeypatch.setattr(dimensions, "detect", lambda *_: {"8": dim})
    monkeypatch.setattr(corpus, "read_spans", lambda *_: spans)
    blocks = corpus.chunks(tmp_path / "unrelated.pdf", 1, kind="drawing")
    left, right, length = blocks
    assert [left["execution"], right["execution"]] == ["16", "17"]
    assert left["metadata"]["coating"] == "Хтв.50" and right["metadata"]["coating"] == "нет"
    assert "Хтв.50" not in right["text"] and "нет" not in left["text"]
    assert length["kind"] == "dimension" and length["figure"] == "8"
    assert "execution" not in length and length["metadata"]["executions"] == "16,17"


def test_invalid_and_empty_sources_have_no_fabricated_answer(monkeypatch):
    monkeypatch.setattr(corpus, "read_spans", lambda *_: [])
    path = Path("placeholder.pdf")
    assert corpus.chunks(path, 1) == []
    for pages in [0, -1, None, True, 21]:
        with pytest.raises(InvalidDocument):
            corpus.chunks(path, pages)
    with pytest.raises(InvalidDocument):
        corpus.chunks(path, 1, kind="report")


@pytest.mark.parametrize(
    ("label", "execution", "members"),
    [
        ("Для исполнения вала КТ33/1-8803-14 нанести знак.", "14", None),
        ("Для исполнения 00.", "00", None),
        ("Для исполнений с -16 по -18 клеймить.", None, "16,17,18"),
        ("Исп. -81–83 и -89.", None, "81,82,83,89"),
        ("Для исполнений 007, 021, 056.", None, "007,021,056"),
        ("Для исполнения вала по отдельному заданию.", None, "?"),
        ("Для исполнения по ГОСТ 21-23.", None, "?"),
        ("Для исполнений 05–02.", None, "?"),
        ("Для исполнения 11 или исполнения 14 уточнить.", None, "?"),
        ("Кроме исполнения -27.", None, "?"),
        ("Для всех исполнений одинаково.", None, None),
        ("Маркировать клеймом по ГОСТ 118-99.", None, None),
    ],
)
def test_scoped_requirements_do_not_escape_to_other_executions(
    label, execution, members, tmp_path, monkeypatch
):
    spans = words("19. " + label, 0.12, 0.17)
    monkeypatch.setattr(corpus, "read_spans", lambda *_: spans)
    (item,) = corpus.chunks(tmp_path / "drawing.pdf", 1, kind="drawing")
    assert item["metadata"]["clause"] == "19"
    assert item.get("execution") == execution
    assert item["metadata"].get("executions") == members
