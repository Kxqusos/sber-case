"""Read self-contained, positioned diameter and thread callouts from a PDF text layer."""

import re
from dataclasses import dataclass
from decimal import Decimal
from statistics import median

from app.layout import Span, combine

_FIT = re.compile(
    r"(?P<size>(?:[1-9]\d{0,5}|0)(?:[.,]\d{1,6})?)"
    r"(?:[a-hjkmnprstuvxyzA-HJKMNPRSTUVXYZНн]|js|JS|cd|CD|ef|EF|fg|FG|z[abc]|Z[ABC])(?:[1-9]|1[0-8])"
)


def has_fit(label: str) -> bool:
    """A complete tolerance designation. Preserve case, which distinguishes H7 from h7."""
    fit = _FIT.fullmatch(label)
    return bool(fit and fit["size"].strip("0.,"))


def _lines(words: list[Span], height: float):
    """Reconstruct reading order within a single block, across CAD paint layers."""
    rows: list[list[Span]] = []
    for word in sorted(words, key=lambda s: s.cy):
        if not rows or word.cy - rows[-1][0].cy > height * 0.75:
            rows.append([])
        rows[-1].append(word)
    for row in rows:
        yield sorted(row, key=lambda s: s.x)


_NUMBER = r"(?:[1-9][0-9]{0,5}|0)(?:\.[0-9]{1,6})?"
_LIMIT = rf"(?:[+-]{_NUMBER}|0(?:\.0{{1,6}})?)"
_MM = r"(?i:мм|mm)"
_HOLES = r"(?i:отв\.?|отверсти[еяй]\.?)"
_QUANTITY = r"[1-9][0-9]{0,4}"
_COUNT_LINE = re.compile(rf"{_QUANTITY} *{_HOLES}(?: +[Ll] *= *{_NUMBER}(?: *{_MM})?)?")
_COUNT_TOKEN = re.compile(rf"(?:{_QUANTITY})?{_HOLES}")
_LABEL = re.compile(
    rf"(?:(?:(?P<count>{_QUANTITY}) *)?(?P<hole>{_HOLES})"
    rf"|(?P<multiple>{_QUANTITY}) *[×xхXХ](?= *[МM])"
    r"|(?P<outer>(?i:нар\.|наруж\.|наружный))|(?P<inner>(?i:внутр\.|внутренний)))? *"
    rf"(?:[Ø⌀ø] *(?P<size>{_NUMBER})(?: *(?P<fit>[A-Za-zНн]{{1,2}}[0-9]{{1,2}}))?"
    r"(?: *(?P<open>\()? *"
    rf"(?:± *(?P<both>{_NUMBER})|(?P<upper>{_LIMIT}) */ *(?P<lower>{_LIMIT})"
    # A CAD layer may split the digits of a single signed deviation. Keep the
    # original text only, never interpolate the digits or the other limit.
    r"|(?P<single>[+-][0-9]{1,6}(?:\. *[0-9]{1,6})?)) *(?(open)\)))?"
    rf"|(?P<mark>[MМ] *(?P<thread>{_NUMBER})(?: *[×xхXХ] *(?P<pitch>{_NUMBER}))?"
    r" *- *(?P<class>[1-9][0-9]?[GHНefghн])))"
    rf"(?: *{_MM})?"
    rf"(?: +(?P<stacked>{_QUANTITY}) *{_HOLES}(?= +[Ll] *=))?"
    rf"(?: *(?:(?P<depth>(?i:глуб\.?|глубина))|(?i:L|дл\.|длина)) *=? *"
    rf"(?P<length>{_NUMBER})(?: *{_MM})?)?"
    rf"(?: +(?P<after>{_QUANTITY}) *{_HOLES})?"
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


def _parts(text: str) -> tuple[re.Match[str], int | None] | None:
    if not isinstance(text, str) or not text or len(text) > 160:
        return None
    label = _LABEL.fullmatch(" ".join(text.split()).translate(_SYMBOLS))
    if not label:
        return None
    if label["after"] and label["stacked"]:
        return None
    if (label["after"] or label["stacked"]) and (
        not label["thread"] or label["hole"] or label["multiple"]
    ):
        return None
    quantity = label["count"] or label["after"] or label["multiple"] or label["stacked"]
    count = int(quantity) if quantity else None
    if count and count > 10_000:
        return None
    if any(label[k] and not Decimal(label[k]) for k in ("size", "thread", "length", "pitch")):
        return None
    if label["thread"]:
        internal = label["class"].isupper()
        if (not internal and (count or label["hole"] or label["inner"] or label["depth"])) or (
            internal and label["outer"]
        ):
            return None
    return label, count


def thread_callout(text: str) -> tuple[str, int | None] | None:
    """Read an isolated internal marking and its explicit hole count, never tool demand."""
    parts = _parts(text)
    if not parts:
        return None
    label, count = parts
    if not label["thread"] or not label["class"].isupper():
        return None
    # Keep the original decimal separator, alphabet and pitch symbol.
    start, end = label.span("mark")
    return " ".join(text.split())[start:end].replace(" ", ""), count


def _parse(span: Span) -> Mark | None:
    parts = _parts(span.text)
    if not parts:
        return None
    label, count = parts
    nominal = label["size"] or label["thread"]
    length = label["length"]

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


def _callout(words: list[Span], anchor: Span) -> list[Span]:
    """Accept the entire adjacent caption or nothing. Do not mine a note for numbers."""
    line = [word for word in words if abs(word.cy - anchor.cy) < 0.8 * anchor.h]
    left = right = line.index(anchor)
    while left and line[left].x - line[left - 1].right <= 1.4 * anchor.h:
        left -= 1
    while right + 1 < len(line) and line[right + 1].x - line[right].right <= 1.4 * anchor.h:
        right += 1
    tokens = line[left : right + 1]
    if len(tokens) > 24 or sum(len(token.text) for token in tokens) > 120:
        return []
    return tokens


def _aligned(mark: Span, count: Span) -> bool:
    """Compare local text coordinates, after undoing the rotation of the inscription."""
    return (
        0.6 * mark.h <= count.h <= 1.6 * mark.h
        and 1.1 * mark.h < abs(count.cy - mark.cy) < 2.8 * mark.h
        and min(abs(mark.x - count.x), abs(mark.cx - count.cx)) <= 0.4 * mark.h
    )


def _stacked(words: list[Span], labels: list[Span]) -> dict[int, list[Span]]:
    """Join only a mutually unique, isolated count above or below the leader."""
    anchors = [w for w in words if _COUNT_TOKEN.fullmatch(w.text)]
    if not labels or len(anchors) > 256:
        return {}
    candidates: dict[int, list[list[Span]]] = {}
    for anchor in anchors:
        tokens = _callout(words, anchor)
        if not tokens:
            continue
        count = combine(tokens)
        if not _COUNT_LINE.fullmatch(count.text):
            continue
        nearby = [i for i, label in enumerate(labels) if _aligned(label, count)]
        if len(nearby) != 1:
            continue
        i = nearby[0]
        label = labels[i]
        upper, lower = sorted((label, count), key=lambda s: s.y)
        # A separate dimension or a note between the lines breaks the association.
        if any(
            upper.bottom <= w.cy <= lower.y
            and w.x < max(count.right, label.right)
            and w.right > min(count.x, label.x)
            for w in words
        ):
            continue
        candidates.setdefault(i, []).append(tokens)
    return {i: rows[0] for i, rows in candidates.items() if len(rows) == 1}


def _captions(words: list[Span], angle: int) -> list[Mark]:
    groups = [row for word in words if _ANCHOR.search(word.text) and (row := _callout(words, word))]
    labels = [combine(tokens) for tokens in groups]
    counts = _stacked(words, labels)
    result = []
    for i, tokens in enumerate(groups):
        label = labels[i]
        # Preserve the passport's crop margins for previously indexed callouts.
        padding = 0.3
        if tap := thread_callout(label.text):
            padding = 0.55 if tap[1] else 0.5
        if tap and (count := counts.get(i)):
            # A second quantity is a conflict, not a basis for an automatic estimate.
            if tap[1] is not None:
                continue
            tokens = count + tokens if count[0].cy < label.cy else tokens + count
            padding = 0.4
        if mark := _parse(_turn(combine(tokens, padding=padding), angle)):
            result.append(mark)
    return result


def detect(spans: list[Span]) -> list[Mark]:
    """Distinct arrows retain distinct positions, even when their labels coincide."""
    unique = {(w.text, tuple(w.bbox), w.rotation): w for w in spans if w.h > 0 and w.w > 0}
    if sum(bool(_ANCHOR.search(w.text)) for w in unique.values()) > 256 or other_units(spans):
        return []
    marks = []
    for angle in (0, 90, 180, 270):
        words = [_turn(w, -angle % 360) for w in unique.values() if w.rotation == angle]
        words.sort(key=lambda word: word.x)
        marks.extend(_captions(words, angle))
    return sorted(marks, key=lambda mark: (mark.span.y, mark.span.x))
