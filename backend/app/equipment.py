"""Equipment register import and extraction. No network or model calls."""

import itertools
import re
from collections import defaultdict
from collections.abc import Iterator
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from statistics import median

from PIL import Image

from app.annotations import _lines
from app.layout import Span, combine, read_spans
from app.pdf import render_preview
from app.reference_import import publish, run_cli
from app.render import render_region

_TABLE = re.compile(r"табл(?:ица)?\.?\s*№?\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_MAX_LENGTH = re.compile(
    r"\b(?:макс(?:имальная)?\.?|наибольшая)\s+длина\s+обработки\s*[-–—:=]?\s*(\d+(?:[,.]\d+)?)\s*мм\b",
    re.IGNORECASE,
)
_CASTING = re.compile(
    r"\bмасса\s+отливок\s+от\s*(\d+(?:[,.]\d+)?)\s*кг\s+до\s*(\d+(?:[,.]\d+)?)\s*кг\b",
    re.IGNORECASE,
)


def import_equipment(data: bytes, filename: str) -> tuple[str, bool]:
    return publish(data, filename, kind="equipment", suffix=".pdf", prepare=render_preview)


def main():
    run_cli(import_equipment, "equipment.pdf")


def _centers(indices):
    positions = []
    for i in indices:
        if positions and i == positions[-1][-1] + 1:
            positions[-1].append(i)
        else:
            positions.append([i])
    return [int(median(group)) for group in positions]


def _grid(image: Image.Image) -> Iterator[tuple[int, int, list[int]]]:
    """Recover physical cells from long rules and unbroken vertical separators."""
    gray = image.convert("L")
    bands = gray.resize((1, gray.height), Image.Resampling.BOX)
    edges = _centers(y for y, v in enumerate(bands.tobytes()) if v < 135)
    for start, end in itertools.pairwise(edges):
        if end - start < 6:
            continue
        band = gray.crop((0, start + 2, gray.width, end - 1)).point([0] * 210 + [255] * 46)
        separators = _centers(x for x, v in enumerate(band.getprojection()[0]) if not v)
        if 2 <= len(separators) <= 20 and separators[-1] - separators[0] > gray.width / 2:
            yield start, end, separators


def _text(words: list[Span]) -> str:
    if not words:
        return ""
    lines = _lines(words, median(w.h for w in words) * 0.7)
    return " ".join(w.text for line in lines for w in line).replace("\uf0c6", "Ø")


def _block(page, kind, label, area, metadata):
    return {
        "text": label,
        "kind": "equipment_" + kind,
        "address": {"type": "pdf", "page": page, "bbox": area},
        "metadata": metadata,
    }


def _prose(page, words, first_page_line):
    """Use paragraph starts and vertical gaps, retaining units and exceptions together."""
    if not words:
        return
    size = median(w.h for w in words)
    lines = list(_lines(words, size * 0.7))
    current = []
    left = min(w.x for w in words)
    for line in lines:
        label = _text(line)
        if first_page_line and line is lines[0] and label == str(page):
            continue
        if current and (
            line[0].cy - current[-1].cy > size * 2.6
            or line[0].x - left > size * 3
            or _TABLE.match(label)
            or len(current) + len(line) > 120
        ):
            yield _paragraph(page, current)
            current = []
        current.extend(line)
    if current:
        yield _paragraph(page, current)


def _paragraph(page, words):
    label = _text(words)
    meta = {}
    if match := _CASTING.search(label):
        meta = {
            "min_casting_kg": match[1].replace(",", "."),
            "max_casting_kg": match[2].replace(",", "."),
        }
    return _block(page, "paragraph", label, combine(words, padding=0.25).bbox, meta)


def _labels(cells):
    if not any("наименование" in item.lower() for item in cells) or not any(
        "модель" in item.lower() for item in cells
    ):
        return []
    fields = []
    for s in cells:
        name = s.lower()
        if name == "№":
            fields.append("row_number")
        elif "наименование" in name:
            fields.append("machine")
        elif "модель" in name:
            fields.append("model")
        elif "кол" in name or "шт." in name:
            fields.append("quantity")
        elif "характеристик" in name:
            fields.append("spec")
        else:
            fields.append("")
    return fields


def _row(page, cells, box, state):
    columns = _labels(cells)
    meta = {}
    if columns:
        state["columns"] = columns
    if state.get("table"):
        meta["table"] = state["table"]
    if not columns and len(cells) == len(state.get("columns", [])):
        for field, value in zip(state["columns"], cells):
            if not field or not value:
                continue
            if field in ("row_number", "quantity") and not value.isdecimal():
                continue
            if field == "spec":
                if m := _MAX_LENGTH.search(value):
                    meta["max_length_mm"] = m[1].replace(",", ".")
            else:
                meta[field] = value
    return _block(
        page, "header" if columns else "row", " | ".join(x for x in cells if x), box, meta
    )


def _page(path, page, words, state):
    if not words:
        return []
    png = render_region(path, page, [0, 0, 1, 1], 1600)
    blocks = []
    previous = 0
    with Image.open(BytesIO(png)) as image:
        for start, end, bars in _grid(image):
            top, bottom = start / image.height, end / image.height
            outside = [w for w in words if previous <= w.cy < top and not w.rotation]
            if outside:
                prose = list(_prose(page, outside, not previous))
                for item in prose:
                    number = _TABLE.match(item["text"])
                    if number:
                        state.clear()
                        state["table"] = number[1]
                        item["metadata"]["table"] = number[1]
                        item["kind"] = "equipment_header"
                blocks.extend(prose)
            row = [w for w in words if top <= w.cy < bottom]
            previous = bottom
            if row:
                cells = [
                    _text([w for w in row if a <= w.cx * image.width < b])
                    for a, b in itertools.pairwise(bars)
                ]
                if any(cells):
                    box = [
                        bars[0] / image.width,
                        top,
                        (bars[-1] - bars[0]) / image.width,
                        bottom - top,
                    ]
                    blocks.append(_row(page, cells, box, state))
    tail = [w for w in words if previous <= w.cy and not w.rotation]
    blocks.extend(_prose(page, tail, not previous))
    return blocks


def _conflicts(blocks):
    groups = defaultdict(list)
    for item in blocks:
        meta = item["metadata"]
        if all(meta.get(k) for k in ("model", "row_number", "table", "max_length_mm")):
            groups[(meta["table"], meta["model"].casefold())].append(meta)
    for rows in groups.values():
        if len({Decimal(r["max_length_mm"]) for r in rows}) > 1:
            row_ids = ",".join(r["row_number"] for r in rows)
            for meta in rows:
                meta.update(conflict="true", conflict_rows=row_ids)


def equipment_chunks(path: Path, pages: int):
    state = {}
    blocks = []
    for page in range(1, pages + 1):
        blocks.extend(_page(path, page, read_spans(path, page), state))
    _conflicts(blocks)
    return blocks


if __name__ == "__main__":
    main()
