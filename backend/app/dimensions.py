"""Find overall shaft dimensions by projection geometry on captioned CAD views."""

from __future__ import annotations

import json
import math
import os
import re
import resource
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from statistics import median

if __name__ != "__main__":
    from app.layout import Span, combine
    from app.pdf import MAX_BYTES, MAX_PAGES, InvalidDocument


@dataclass(frozen=True)
class Dimension:
    length: Span | None = None
    end: Span | None = None
    surface_note: Span | None = None
    reference: Span | None = None


def _vectors(sheet):
    """Keep long thin strokes only. Curves, outlines and hatch groups are not baselines."""
    import pypdfium2 as pdf

    left, bottom, right, top = sheet.get_bbox()
    width, height = right - left, top - bottom
    if not all(math.isfinite(v) and v > 0 for v in (width, height)):
        return []
    turns = sheet.get_rotation() // 90
    lines = set()
    for count, obj in enumerate(sheet.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_PATH])):
        # Never use a partial vector index when a page exceeds the analysis budget.
        if count >= 100_000 or len(lines) > 12_000:
            return []
        if pdf.raw.FPDFPath_CountSegments(obj) != 2:
            continue
        x1, y1, x2, y2 = obj.get_bounds()
        x, y = (x1 - left) / width, (top - y2) / height
        w, h = (x2 - x1) / width, (y2 - y1) / height
        if not all(math.isfinite(v) for v in (x, y, w, h)) or min(w, h) < 0:
            continue
        if max(w, h) <= 0 or max(w, h) < 8 * min(w, h):
            continue
        for _ in range(turns):
            x, y, w, h = 1 - y - h, x, h, w
        if 0 <= x <= x + w <= 1 and 0 <= y <= y + h <= 1:
            lines.add(tuple(round(v, 6) for v in (x, y, w, h)))
    return sorted(lines)


def _paths(path: Path, page: int) -> list[Span]:
    """Run native PDFium outside the worker with no inherited model endpoint."""
    if type(page) is not int or not 1 <= page <= MAX_PAGES:
        raise InvalidDocument("Выберите лист чертежа.")
    with path.open("rb") as source:
        if os.fstat(source.fileno()).st_size > MAX_BYTES or source.read(5) != b"%PDF-":
            raise InvalidDocument("Не удалось открыть PDF.")
        source.seek(0)
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", __file__, str(page)],
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
                env={},
                check=False,
            )
        except subprocess.TimeoutExpired:
            return []
    if proc.returncode:
        return []
    return [Span("", bounds) for bounds in json.loads(proc.stdout)]


_FIGURE = re.compile(r"рис\.?([0-9]{1,3})?", re.IGNORECASE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?(?:[+−-]\d+(?:[.,]\d+)?){0,2}")
_TOLERANCE = re.compile(r"[+−-]\d+(?:[.,]\d+)?")


def _next(words: list[Span], first: Span):
    """Reconstruct a short caption across PDF words but not a neighbouring annotation."""
    row = sorted(
        (
            s
            for s in words
            if s.rotation == 0 and s.x >= first.right and abs(s.cy - first.cy) < first.h * 0.75
        ),
        key=lambda s: s.x,
    )
    last = first
    for s in row[:8]:
        if s.x - last.right > first.h * 1.2:
            break
        yield s
        last = s


def _captions(words: list[Span], horizontal: list[Span]) -> list[tuple[str, Span]]:
    labels = [s for s in words if not s.rotation and _FIGURE.fullmatch(s.text)]
    if not labels or len(labels) > 40:
        return []
    captions = []
    for span in labels:
        if any(
            s.text.casefold() in {"см.", "см"}
            and 0 <= span.x - s.right < span.h
            and abs(s.cy - span.cy) < span.h
            for s in words
        ):
            continue
        # A figure number boxed between two short rules is a table cell, not a view.
        nearby = [
            line.cy
            for line in horizontal
            if line.x <= span.cx <= line.right and abs(line.cy - span.cy) < 5 * span.h
        ]
        if nearby and min(nearby) < span.cy < max(nearby):
            continue
        parts = [span]
        figure = _FIGURE.fullmatch(span.text)[1]
        for s in _next(words, span):
            if not figure:
                if not re.fullmatch(r"[0-9]{1,3}", s.text):
                    break
                figure = s.text
            elif not s.text.startswith("(") and not any("(" in p.text for p in parts):
                break
            parts.append(s)
            if s.text.endswith(")") and "рис" in s.text.casefold():
                break
        if figure:
            captions.append((figure, combine(parts, padding=0.4)))
    return sorted(captions, key=lambda pair: pair[1].y)


def _outer_length(words: list[Span], lines: list[Span], height: float) -> Span | None:
    """The overall dimension spans both end projections from the same centreline."""
    baselines = [line for line in lines if line.w > 14 * height and line.h < height * 0.6]
    upright = [line for line in lines if line.h > 6 * height and line.w < height * 0.6]
    if not baselines or len(baselines) * len(upright) > 500_000:
        return None
    candidates = []
    for line in baselines:
        ends = [v for v in upright if abs(v.bottom - line.cy) < height * 1.25]
        left = [v for v in ends if abs(v.cx - line.x) < height * 0.5]
        right = [v for v in ends if abs(v.cx - line.right) < height * 0.5]
        if len(left) * len(right) > 64:
            return None  # Dense overprinted endpoints do not identify a unique axis.
        if any(abs(a.y - b.y) < height for a in left for b in right):
            candidates.append(line)
    if not candidates:
        return None
    outer = max(candidates, key=lambda s: s.w)
    # Nested chain dimensions are expected. Independent axes or an outer unlabelled
    # dimension make a single length unsafe, even if a shorter number is readable.
    if any(
        s.x < outer.x - height or s.right > outer.right + height or s.cy > outer.cy + height
        for s in candidates
    ):
        return None
    if any(
        line.cy > outer.cy + height
        and line.x <= outer.x + height
        and line.right >= outer.right - height
        and line.w > outer.w + height
        for line in baselines
    ):
        return None  # A longer line below may have lost one of its projection strokes.
    labels = [
        s
        for s in words
        if not s.rotation
        and _NUMBER.fullmatch(s.text)
        and outer.x <= s.x < s.right <= outer.right
        and 0 < outer.cy - s.bottom < s.h * 1.45
        and abs(s.cx - outer.cx) < max(s.w * 0.65, height)
    ]
    if len(labels) != 1:
        return None
    label = labels[0]
    suffixes = [
        s
        for s in words
        if not s.rotation
        and _TOLERANCE.fullmatch(s.text)
        and -label.h * 0.4 <= s.x - label.right <= label.h * 0.6
        and abs(s.cy - label.cy) < label.h
    ]
    return combine([label, *suffixes], padding=1.1)


def _spline(words: list[Span]) -> Span | None:
    """Require both the rotated multi-part end designation and its standard on this view."""
    codes = []
    for word in words:
        if word.rotation not in (90, 270):
            continue
        parts = re.split("[xх×]", word.text.casefold())
        if (
            len(parts) >= 4
            and parts[0].isdigit()
            and all(re.fullmatch(r"[a-zа-я0-9,.]+", item) for item in parts[1:])
        ):
            codes.append(word)
    if len(codes) != 1:
        return None
    code = codes[0]
    near = [
        s
        for s in words
        if s.rotation == code.rotation
        and abs(s.cx - code.cx) < 4 * code.w
        and abs(s.cy - code.cy) < code.h
    ]
    standard = [s for s in near if s.text.casefold() == "гост"]
    number = [s for s in near if re.fullmatch(r"\d+[–-]\d+", s.text)]
    if len(standard) == len(number) == 1:
        return combine([code, *standard, *number], padding=0.18)
    return None


def _note(words: list[Span]) -> Span | None:
    nouns = [s for s in words if re.fullmatch(r"шлиц(?:ев|ов|ы|а)[.,;]?", s.text, re.IGNORECASE)]
    if len(nouns) != 1:
        return None
    noun = nouns[0]
    modifiers = [
        s
        for s in words
        if s.text.casefold().startswith("поверхност")
        and 0 <= noun.x - s.right <= noun.h
        and abs(s.cy - noun.cy) < noun.h * 0.5
    ]
    return combine([*modifiers, noun], padding=0.1)


def _views(spans: list[Span], lines: list[Span]) -> dict[str, Dimension]:
    upright = [s for s in spans if not s.rotation and s.h > 0]
    if not upright:
        return {}
    height = median(s.h for s in upright)
    horizontal = [line for line in lines if line.w > 4 * height and line.h < height * 1.5]
    captions = _captions(spans, horizontal)
    note = _note(upright)
    result = {}
    for i, (figure, title) in enumerate(captions):
        start = title.bottom
        stop = captions[i + 1][1].y if i + 1 < len(captions) else 1.0
        if start >= stop or figure in result:
            return {}  # Side-by-side or duplicate view labels need a manual selection.
        words = [s for s in spans if start < s.cy < stop]
        strokes = [s for s in lines if start < s.cy < stop]
        length = _outer_length(words, strokes, height)
        end = _spline(words)
        result[figure] = Dimension(length, end, note if end else None, title)
    return result


def detect(path: Path, page: int, spans: list[Span]) -> dict[str, Dimension]:
    if not any(_FIGURE.fullmatch(s.text) for s in spans):
        return {}
    return _views(spans, _paths(path, page))


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
    import pypdfium2 as pdf

    with pdf.PdfDocument(sys.stdin.buffer) as doc:
        page = doc[int(sys.argv[1]) - 1]
        print(json.dumps(_vectors(page), allow_nan=False))
        page.close()
