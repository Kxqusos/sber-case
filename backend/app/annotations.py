"""Find title cells, numbered technical requirements and threaded hole callouts."""

import re
from collections import defaultdict

from app.layout import Span, combine

_ITEM = re.compile(r"[1-9]\d{0,2}[.)](?![.\d])")
_GRADE = re.compile(r"(?=.*\d)[\w-]+")
_METAL = {"сталь", "чугун", "сплав"}
_THREAD = re.compile(r"[MМ]\d+(?:[.,]\d+)?(?:[×хxХX]\d+(?:[.,]\d+)?)?[-−–]\d{1,2}[HНG]")
_HOLES = re.compile(r"\d+отв(?:ерсти[яйе])?\.?$", re.IGNORECASE)
_FIT = re.compile(
    r"(?P<size>(?:[1-9]\d{0,5}|0)(?:[.,]\d{1,6})?)"
    r"(?:[a-hjkmnprstuvxyzA-HJKMNPRSTUVXYZНн]|js|JS|cd|CD|ef|EF|fg|FG|z[abc]|Z[ABC])(?:[1-9]|1[0-8])"
)


def has_fit(label: str) -> bool:
    """A complete tolerance designation. Preserve case, which distinguishes H7 from h7."""
    fit = _FIT.fullmatch(label)
    return bool(fit and fit["size"].strip("0.,"))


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


def _lines(words: list[Span], height: float):
    """Reconstruct reading order within a single block, across CAD paint layers."""
    rows: list[list[Span]] = []
    for word in sorted(words, key=lambda s: s.cy):
        if not rows or word.cy - rows[-1][0].cy > height * 0.75:
            rows.append([])
        rows[-1].append(word)
    for row in rows:
        yield sorted(row, key=lambda s: s.x)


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


def _threads(words: list[Span]) -> list[Span]:
    grouped, singles = [], []
    for mark in [s for s in words if _THREAD.fullmatch(s.text)][:128]:
        # Different arrows may carry identical text. Accept a count only
        # alongside the marking or left-aligned below its leader.
        neighbors = sorted(
            (
                w
                for w in words
                if 0 < mark.x - w.x < 6 * mark.h and abs(w.cy - mark.cy) < mark.h / 2
            ),
            key=lambda w: w.x,
        )
        prefix = []
        if neighbors and mark.x - neighbors[-1].right <= mark.h:
            for count in (1, 2):
                previous = neighbors[-count:]
                if _HOLES.fullmatch("".join(w.text for w in previous)):
                    prefix = previous
                    break
        if prefix:
            grouped.append(combine([*prefix, mark], padding=0.55))
            continue
        below = [
            w
            for w in words
            if mark.x - mark.h * 0.4 <= w.x < mark.right
            and 1.1 * mark.h < w.cy - mark.cy < 2.8 * mark.h
        ]
        aligned = sorted(below, key=lambda s: s.x)
        if (
            aligned
            and abs(aligned[0].x - mark.x) < mark.h * 0.4
            and abs(aligned[-1].cy - aligned[0].cy) < mark.h / 2
            and _HOLES.fullmatch("".join(w.text for w in aligned))
        ):
            grouped.append(combine([mark, *aligned], padding=0.4))
        else:
            singles.append(combine([mark], padding=0.5))
    return sorted(grouped or singles, key=lambda s: (not s.text[0].isdigit(), s.x, s.y))


def detect(spans: list[Span]) -> dict[str, list[Span]]:
    """Suggest actual source fragments. Missing or competing evidence stays explicit."""
    words = list({(s.text, tuple(s.bbox)): s for s in spans if s.rotation == 0}.values())
    found = defaultdict(list)
    _title(words, found)
    for clause in requirements(words):
        field = _clause_type(clause.text)
        if field:
            found[field].append(clause)
    if threads := _threads(words):
        found["thread"] = threads
    return dict(found)
