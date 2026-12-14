"""Read self-contained, positioned diameter and thread callouts from a PDF text layer."""

import re
from dataclasses import dataclass
from decimal import Decimal
from statistics import median

from app.annotations import _lines, has_fit
from app.layout import Span, combine

_NUMBER = r"(?:[1-9][0-9]{0,5}|0)(?:\.[0-9]{1,6})?"
_LIMIT = rf"(?:[+-]{_NUMBER}|0(?:\.0{{1,6}})?)"
_MM = r"(?i:мм|mm)"
_LABEL = re.compile(
    rf"(?:(?:(?P<count>[1-9][0-9]{{0,4}}) *)?(?P<hole>(?i:отв\.?|отверсти[еяй]))"
    r"|(?P<outer>(?i:нар\.|наруж\.|наружный))|(?P<inner>(?i:внутр\.|внутренний)))? *"
    rf"(?:[Ø⌀ø] *(?P<size>{_NUMBER})(?: *(?P<fit>[A-Za-zНн]{{1,2}}[0-9]{{1,2}}))?"
    r"(?: *(?P<open>\()? *"
    rf"(?:± *(?P<both>{_NUMBER})|(?P<upper>{_LIMIT}) */ *(?P<lower>{_LIMIT})"
    # A CAD layer may split the digits of a single signed deviation. Keep the
    # original text only, never interpolate the digits or the other limit.
    r"|(?P<single>[+-][0-9]{1,6}(?:\. *[0-9]{1,6})?)) *(?(open)\)))?"
    rf"|[MМ] *(?P<thread>{_NUMBER})(?: *[×xхXХ] *(?P<pitch>{_NUMBER}))?"
    r" *- *(?P<class>[1-9][0-9]?[GHНefghн]))"
    rf"(?: *{_MM})?"
    rf"(?: *(?:(?P<depth>(?i:глуб\.?|глубина))|(?i:L|дл\.|длина)) *=? *"
    rf"(?P<length>{_NUMBER})(?: *{_MM})?)?"
)
_ANCHOR = re.compile(r"[Ø⌀ø]|[МM](?= *[0-9])|^[МM]$")
_SYMBOLS = str.maketrans("−–,", "--.")
_OTHER_UNITS = re.compile(
    r"\b(?:размеры?\s+(?:(?:указаны|даны|приведены)\s+)?в|единиц[аы](?:\s+измерения)?"
    r"|dimensions\s+(?:are\s+)?in|units?)\s*[:=–—-]?\s*"
    r"(?:см|сантиметр\w*|м|мкм|дм|дюйм\w*|cm|in(?:ch(?:es)?)?|feet|ft|m|µm)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Mark:
    span: Span
    kind: str
    nominal_mm: str
    lower_mm: str | None
    upper_mm: str | None
    length_mm: str | None
    count: int | None
    fit: str | None
    pitch_mm: str | None = None


def _parse(span: Span) -> Mark | None:
    raw = " ".join(span.text.split()).translate(_SYMBOLS)
    label = _LABEL.fullmatch(raw)
    if not label:
        return None
    nominal = label["size"] or label["thread"]
    length = label["length"]
    count = int(label["count"]) if label["count"] else None
    if count and count > 10_000:
        return None
    if any(v and not Decimal(v) for v in (nominal, length, label["pitch"])):
        return None

    fit = label["fit"] or label["class"]
    if label["fit"] and not has_fit(nominal + fit):
        return None
    # Agreement of the letter case and the explicit callout is necessary.
    # An unqualified Ø alone says nothing about which side to machine.
    inside = bool(label["hole"] or label["inner"])
    if fit:
        if (inside and fit.islower()) or (label["outer"] and fit.isupper()):
            return None
        inside = fit.isupper()
    elif not inside and not label["outer"]:
        return None
    if label["depth"] and not inside:
        return None
    if label["thread"]:
        kind = "tap" if inside else "thread"
    else:
        kind = "hole" if inside else "outer"

    lower = upper = None
    if both := label["both"]:
        lower, upper = "-" + both, both
    elif label["upper"]:
        lower, upper = label["lower"].lstrip("+"), label["upper"].lstrip("+")
    if lower is not None:
        if Decimal(lower) > Decimal(upper) or Decimal(nominal) + Decimal(lower) <= 0:
            return None
        if fit and ((fit[0] in "HН" and Decimal(lower)) or (fit[0] in "hн" and Decimal(upper))):
            return None
    if single := label["single"]:
        if fit and single[0] + fit[0] in {"-H", "-Н", "+h", "+н"}:
            return None
        if " " not in single and Decimal(nominal) + Decimal(single) <= 0:
            return None
    return Mark(span, kind, nominal, lower, upper, length, count, fit, label["pitch"])


def _turn(word: Span, angle: int) -> Span:
    """Rotate normalized PDF coordinates around the centre of the sheet."""
    x, y, w, h = word.bbox
    for _ in range(angle // 90):
        x, y, w, h = 1 - (y + h), x, h, w
    return Span(word.text, [x, y, w, h], (word.rotation + angle) % 360)


def other_units(spans: list[Span]) -> bool:
    """A sheet-wide non-mm declaration needs manual conversion and review."""
    for angle in {w.rotation for w in spans}:
        words = [_turn(w, -angle % 360) for w in spans if w.rotation == angle]
        for line in _lines(words, median(w.h for w in words)):
            if _OTHER_UNITS.search(" ".join(w.text for w in line)):
                return True
    return False


def _callout(words: list[Span], anchor: Span) -> Span | None:
    """Accept the entire adjacent caption or nothing. Do not mine a note for numbers."""
    line = [word for word in words if abs(word.cy - anchor.cy) < 0.8 * anchor.h]
    left = right = line.index(anchor)
    while left and line[left].x - line[left - 1].right <= 1.4 * anchor.h:
        left -= 1
    while right + 1 < len(line) and line[right + 1].x - line[right].right <= 1.4 * anchor.h:
        right += 1
    tokens = line[left : right + 1]
    if len(tokens) > 24 or sum(len(token.text) for token in tokens) > 120:
        return None
    return combine(tokens, padding=0.3)


def detect(spans: list[Span]) -> list[Mark]:
    """Distinct arrows retain distinct positions, even when their labels coincide."""
    unique = {(w.text, tuple(w.bbox), w.rotation): w for w in spans if w.h > 0 and w.w > 0}
    if sum(bool(_ANCHOR.search(w.text)) for w in unique.values()) > 256 or other_units(spans):
        return []
    marks = []
    for angle in (0, 90, 180, 270):
        words = [_turn(w, -angle % 360) for w in unique.values() if w.rotation == angle]
        words.sort(key=lambda word: word.x)
        for word in words:
            if _ANCHOR.search(word.text) and (label := _callout(words, word)):
                mark = _parse(_turn(label, angle))
                if mark:
                    marks.append(mark)
    return sorted(marks, key=lambda mark: (mark.span.y, mark.span.x))
