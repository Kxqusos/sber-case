"""Find title cells, numbered technical requirements and threaded hole callouts."""

import re
from collections import defaultdict

from app import surface_marks
from app.layout import Span, combine
from app.surface_marks import _lines, has_fit

_ITEM = re.compile(r"[1-9]\d{0,2}[.)](?![.\d])")
_GRADE = re.compile(r"(?=.*\d)[\w-]+")
_METAL = {"сталь", "чугун", "сплав"}


def isolated_diameter(words: list[Span]) -> Span | None:
    """Use a unique, isolated dimension with a fit. Ignore a diameter embedded in a note."""
    candidates = []
    marks = [word for word in words if word.text.startswith(("Ø", "⌀")) and has_fit(word.text[1:])]
    if len(marks) > 128:
        return None
    for word in marks:
        if any(
            neighbor != word
            and neighbor.rotation == word.rotation
            and abs(neighbor.cy - word.cy) < word.h * 0.6
            and neighbor.x < word.right + word.h
            and neighbor.right > word.x - word.h
            for neighbor in words
        ):
            continue
        candidates.append(word)
        if len(candidates) > 1:
            return None
    return combine(candidates, padding=0.25) if candidates else None


def _title(words: list[Span], found):
    # The mass and scale column titles identify the main stamp. All distances
    # are measured from those titles, in units of their own font size.
    labels = [word for word in words if word.text.casefold() == "масса"]
    scales = [word for word in words if word.text.casefold() == "масштаб"]
    for mass in labels[:16]:
        if not any(
            abs(scale.cy - mass.cy) < mass.h and 0 < scale.cx - mass.cx < 3 * mass.w
            for scale in scales
        ):
            continue
        candidates = [
            w
            for w in words
            if mass.x <= w.cx <= mass.right
            and mass.bottom < w.cy < mass.cy + 5.5 * mass.h
            and re.fullmatch(r"\d+(?:[.,]\d+)?", w.text)
        ]
        if len(candidates) == 1:
            found["mass"].append(combine(candidates, padding=0.46))

        above = [
            w
            for w in words
            if mass.x - 7 * mass.w < w.cx < mass.right
            and mass.cy - 6 * mass.h < w.cy < mass.y
            and w.h >= mass.h * 0.95
        ]
        for line in reversed(list(_lines(above, mass.h))):
            title = combine(line, padding=0.3)
            if re.search(r"[а-яёa-z]", title.text, re.IGNORECASE) and re.search(r"\d", title.text):
                found["designation"].append(title)
                break

        below = [
            w
            for w in words
            if mass.x - 10 * mass.w < w.cx < mass.x and mass.cy < w.cy < mass.cy + 15 * mass.h
        ]
        for line in _lines(below, mass.h):
            for i, word in enumerate(line):
                if i and word.text.upper() in {"ГОСТ", "ТУ", "ОСТ"}:
                    # Prefer the exact grade in the material cell over a list
                    # of substitutes elsewhere. Keep adjacent cells outside.
                    grade = line[i - 1]
                    if (
                        _GRADE.fullmatch(grade.text)
                        and (
                            not grade.text.isdigit()
                            or i > 1
                            and line[i - 2].text.casefold() in _METAL
                        )
                        and word.x - grade.right < grade.h
                        and not any("заменит" in w.text.lower() for w in line)
                    ):
                        found["material"].append(combine([grade], padding=0.05))


def _clause_type(text: str) -> str | None:
    text = text.casefold()
    if "%" in text and ("прилеган" in text or "пятно контакта" in text):
        return "contact_patch"
    if "азотир" in text:
        return "nitriding"
    if "материал" in text and "заменит" in text:
        return "substitutes"
    if re.search(r"точность\s+отлив", text):
        return "casting_accuracy"
    if "раковин" in text or "поры" in text:
        if re.search(r"не\s+допуска|запрещ", text):
            return "prohibited_defects"
        if re.search(r"допуска|разреш", text):
            return "allowed_defects"
    if re.match(r"\d+[.)]\s*покрытие\b", text):
        return "coating"
    return None


def requirements(words: list[Span]) -> list[Span]:
    # A paragraph starts at an item number. Indented а), б), в) stay in the
    # same block. A new numbered line at the left margin ends the current item.
    clauses = []
    numbers = [word for word in words if _ITEM.match(word.text)]
    for item in numbers[:128]:
        unit = item.h
        block = [
            w
            for w in words
            if w.x >= item.x - 0.5 * unit and item.cy - 0.68 * unit <= w.cy <= item.cy + 24 * unit
        ]
        # A superscript may sit above the first line's baseline. Attach it
        # only to its own line, never to the preceding paragraph.
        first_line = [w for w in block if w.cy <= item.cy + 0.5 * unit]
        other = [w for w in block if w.cy > item.cy + 0.5 * unit]
        paragraph = []
        last_y = item.cy
        for line in [sorted(first_line, key=lambda w: w.x), *_lines(other, unit)]:
            first = line[0]
            if (
                first.x - item.x > 4 * unit
                or first.cy - last_y > 2.8 * unit
                or (paragraph and _ITEM.match(first.text))
            ):
                break
            for word in line:
                if word.x - first.right > 2.5 * unit:
                    break
                paragraph.append(word)
                first = word
            last_y = line[0].cy
        if paragraph and paragraph[0] == item:
            clauses.append(combine(paragraph, padding=0.13))
    return clauses


def detect(
    spans: list[Span], *, marks: list[surface_marks.Mark] | None = None
) -> dict[str, list[Span]]:
    """Suggest actual source fragments. Missing or competing evidence stays explicit."""
    words = list({(s.text, tuple(s.bbox)): s for s in spans if s.rotation == 0}.values())
    found = defaultdict(list)
    _title(words, found)
    for clause in requirements(words):
        field = _clause_type(clause.text)
        if field:
            found[field].append(clause)
    # Use the same evidence rectangle in the passport and in route proposals.
    # A rotated standalone thread may belong to another view. Retain rotated
    # hole groups only when a count explicitly associates them with a leader.
    marks = surface_marks.detect(spans) if marks is None else marks
    threads = [
        m.span for m in marks if m.kind == "tap" and (m.span.rotation == 0 or m.count is not None)
    ]
    if threads:
        found["thread"] = sorted(threads, key=lambda s: (not s.text[0].isdigit(), s.x, s.y))
    return dict(found)
