"""Read execution tables geometrically, independently of the PDF stream order."""

import itertools
import re
from bisect import bisect_left
from dataclasses import dataclass
from statistics import median

from app.layout import Span, combine


@dataclass(frozen=True)
class Variant:
    execution: str
    figure: str
    designation: str
    row: Span
    diameter: Span | None = None
    coating: Span | None = None


_FIGURE = re.compile(r"(?:рис(?:унок)?\.?\s*)?([0-9]+)", re.IGNORECASE)
_SUFFIX = re.compile(r"(.+?)\s*[-–—−]\s*([0-9]{2,3})$")
_HEADINGS = {
    "figure": re.compile(r"рис(?:унок)?\.?"),
    "diameter": re.compile(r"размер\s*[ø⌀\uf0c7]\s*д"),
    "coating": re.compile(r"покрытие\s+поверхности\s+л"),
}


def _lines(words: list[Span], height: float) -> list[Span]:
    """Cluster inside a column first: the PDF may interleave adjacent rows."""
    groups: list[list[Span]] = []
    for word in sorted(words, key=lambda w: w.cy):
        if not groups or word.cy - groups[-1][0].cy > height * 0.65:
            groups.append([])
        groups[-1].append(word)
    return [combine(sorted(group, key=lambda w: w.x)) for group in groups]


def _headers(words: list[Span], title: Span) -> dict[str, Span]:
    groups: list[list[Span]] = []
    for w in sorted(words, key=lambda w: w.x):
        if w.x < title.right or abs(w.cy - title.cy) > title.h * 0.65:
            continue
        if w.cx - title.cx > title.w * 12:
            break
        first = w.text.casefold().partition(" ")[0].rstrip(".")
        if (
            not groups
            or w.x - groups[-1][-1].right > title.h * 1.75
            or first in ("рис", "рисунок", "размер", "покрытие")
        ):
            groups.append([])
        groups[-1].append(w)

    headings = {"designation": title}
    for index, group in enumerate(groups):
        header = combine(group)
        label = header.text.strip().casefold()
        # An unknown heading still separates its neighbours. Only an exact
        # identifier may bind its contents to a named surface or dimension.
        key = next(
            (key for key, pattern in _HEADINGS.items() if pattern.fullmatch(label)),
            f"unknown-{index}",
        )
        if key in headings:
            return {}
        headings[key] = header
    return headings


def _designation_rows(words: list[Span], title: Span) -> list[tuple[str, Span]]:
    labels = _lines(words, title.h)
    if len(labels) < 2 or labels[0].cy - title.cy > 6 * title.h:
        return []
    second = _SUFFIX.fullmatch(labels[1].text)
    if not second:
        return []
    base = second[1].casefold()
    rows = []
    for label in labels:
        if rows and label.cy - rows[-1][1].cy > 6 * title.h:
            break
        suffix = _SUFFIX.fullmatch(label.text)
        if not rows and label.text.casefold() == base:
            execution = "00"
        elif suffix and suffix[1].casefold() == base:
            execution = suffix[2]
        else:
            break
        rows.append((execution, label))
    if len(rows) < 2 or len({code for code, _ in rows}) != len(rows):
        return []
    return rows


def _cells(lines: list[Span], centers: list[float], pitch: float) -> list[Span | None]:
    """Share only inscriptions centered *between* adjacent rows.

    An inscription on a row center can be surrounded by blanks. Without a ruled
    grid it is unsafe to infer a three-row merge or fill down the previous value.
    """
    slots: list[list[Span]] = [[] for _ in centers]
    for line in lines:
        i = bisect_left(centers, line.cy)
        if i < len(centers) and centers[i] - line.cy < pitch * 0.20:
            slots[i].append(line)
        elif i and line.cy - centers[i - 1] < pitch * 0.20:
            slots[i - 1].append(line)
        elif (
            0 < i < len(centers) and abs((centers[i - 1] + centers[i]) / 2 - line.cy) < pitch * 0.14
        ):
            slots[i - 1].append(line)
            slots[i].append(line)
    return [items[0] if len(items) == 1 else None for items in slots]


def _table(words: list[Span], title: Span) -> list[Variant]:
    headers = _headers(words, title)
    if "figure" not in headers:
        return []
    centers = [head.cx for head in headers.values()]
    if any(left >= right for left, right in itertools.pairwise(centers)):
        return []
    # Nearest heading defines the column; extrapolate the outer margins.
    edges = [centers[0] - (centers[1] - centers[0]) / 2]
    edges.extend((a + b) / 2 for a, b in itertools.pairwise(centers))
    edges.append(centers[-1] + (centers[-1] - centers[-2]) / 2)
    columns = {
        key: [w for w in words if w.cy > title.bottom and left <= w.cx < right]
        for key, left, right in zip(headers, edges, edges[1:])
        if not key.startswith("unknown-")
    }
    rows = _designation_rows(columns["designation"], title)
    if not rows:
        return []
    ys = [name.cy for _, name in rows]
    pitch = median(b - a for a, b in itertools.pairwise(ys))
    if pitch < title.h or any(abs(b - a - pitch) > pitch * 0.3 for a, b in itertools.pairwise(ys)):
        return []

    def values(column: str) -> list[Span | None]:
        contents = [
            w for w in columns.get(column, []) if ys[0] - pitch / 2 < w.cy < ys[-1] + pitch / 2
        ]
        lines: list[Span] = []
        for line in _lines(contents, title.h):
            if (
                column == "diameter"
                and lines
                and line.text.upper().startswith("ГОСТ")
                and line.cy - lines[-1].cy < pitch * 0.8
            ):
                lines[-1] = combine([lines[-1], line])
            else:
                lines.append(line)
        return _cells(lines, ys, pitch)

    result = []
    for (code, name), fig, diameter, coating in zip(
        rows, values("figure"), values("diameter"), values("coating")
    ):
        figure = _FIGURE.fullmatch(fig.text) if fig else None
        if not figure:
            return []
        # Multi-line sizes and their standards can span two executions. Keep
        # that cell separately so a row crop never includes the other coating.
        visible = [name, fig]
        visible += [v for v in (diameter, coating) if v and v.h < pitch * 0.7]
        row = combine(sorted(visible, key=lambda w: w.x), padding=0.2)
        size = combine([diameter], padding=0.20) if diameter else None
        finish = combine([coating], padding=0.5) if coating else None
        result.append(Variant(code, figure[1], name.text, row, size, finish))
    return result


def detect(spans: list[Span]) -> list[Variant]:
    """Leave selection to the operator if the sheet has no unique execution table."""
    words = [s for s in spans if not s.rotation and s.h > 0 and s.w > 0]
    titles = [s for s in words if s.text.casefold() == "обозначение"]
    if len(titles) != 1:
        return []
    return _table(words, titles[0])
