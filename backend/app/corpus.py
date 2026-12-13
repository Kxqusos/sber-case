"""Extract searchable spans only from the supplied original PDF. No question set or model scores."""

import re
from pathlib import Path
from statistics import median

from app import annotations, dimensions, variants
from app.drawing import Drawing, address
from app.equipment import equipment_chunks
from app.layout import Span, combine, read_spans
from app.pdf import MAX_PAGES, InvalidDocument

MAX_CHUNKS = 2000
MAX_TEXT = 4000
_EXECUTION = re.compile(r"\b(?:исполнени[а-яё]*\b|исп(?:олн)?\.)", re.IGNORECASE)
_CODE = re.compile(r"-?(\d{2,3})(?![\w/]|\.\d)")
_SEPARATOR = re.compile(r"\s*(?:(?P<range>-|…|\.{2,}|по\b|до\b)|,\s*(?:и\b)?|и\b|или\b)\s*")


def _scope(label: str) -> dict[str, str]:
    """Keep ambiguous applicability out of every execution-specific result."""
    spec = label.casefold().translate(str.maketrans("–—−", "---"))
    markers = list(_EXECUTION.finditer(spec))
    if not markers:
        return {}
    unknown = {"executions": "?"}
    if len(markers) > 1 or re.search(r"\b(?:кроме|исключая|исключением|не\s+для)\b", spec):
        return unknown
    before, after = spec[: markers[0].start()], spec[markers[0].end() :]
    if re.search(r"\bвсех\s*$", before):
        return {}
    # A designation ending in -NN may follow a noun ("исполнения вала А12/7-1111-03").
    rest = re.sub(r"^\s*[:№]?\s*(?:с\s+)?(?:(?!(?:гост|ост|ту)\b)[а-яё]+\s+){0,2}", "", after)
    if rest.startswith(("гост", "ост ", "ту ")):
        return unknown
    designation = re.match(r"[а-яёa-z][\w./-]*-(\d{2,3})(?![\w/]|\.\d)", rest)
    first = designation or _CODE.match(rest)
    if not first:
        return unknown
    codes = [first[1]]
    rest = rest[first.end() :]
    while separator := _SEPARATOR.match(rest):
        token = _CODE.match(rest, separator.end())
        if not token:
            if separator[0].strip() == "," and not re.match(r"[-\d]", rest[separator.end() :]):
                break
            return unknown
        code = token[1]
        if len(code) != len(codes[0]):
            return unknown
        if separator["range"]:
            start, end = int(codes[-1]), int(code)
            if start >= end or end - start > 99:
                return unknown
            codes.extend(str(i).zfill(len(code)) for i in range(start + 1, end + 1))
        else:
            codes.append(code)
        rest = rest[token.end() :]
    if re.match(r"\s*(?:/|\+|;\s*-?\d)", rest):
        return unknown
    return (
        {"execution": codes[0]}
        if len(codes) == 1
        else {"executions": ",".join(dict.fromkeys(codes))}
    )


def applies_to(label: str, execution: str) -> bool:
    """Recheck clauses attached to manual or OCR evidence outside the search index."""
    scope = _scope(label)
    if "execution" in scope:
        return scope["execution"] == execution
    return "executions" not in scope or execution in scope["executions"].split(",")


def _fraction(span: Span, words: list[Span]) -> Span:
    """Attach simple stacked tolerance fractions to the owner, never borrowing the next line."""
    if "±" not in span.text:
        return span
    near = [w for w in words if span.x <= w.cx <= span.right and abs(w.cy - span.cy) < 1.2 * span.h]
    pairs = []
    for upper in sorted(near, key=lambda x: x.x):
        if not (upper.cy < span.cy and re.fullmatch(r"[IAА][TТ]\d+", upper.text)):
            continue
        below = [
            w for w in near if w.text.isdigit() and upper.x < w.cx < upper.right and w.cy > upper.cy
        ]
        if len(below) == 1:
            pairs.append((upper, below[0]))
    if len(pairs) != span.text.count("±"):
        return span
    fractions = iter(f"± {u.text}/{d.text}" for u, d in pairs)
    box = combine([span, *[token for pair in pairs for token in pair]], padding=0.1)
    return Span(re.sub("±", lambda m: next(fractions), span.text), box.bbox)


def _paragraphs(words: list[Span]):
    """Bounded fallback when a drawing lacks a recognizable title, notes or table."""
    if not words:
        return
    size = median(w.h for w in words)
    block = []
    for line in annotations._lines(words, size):
        if block and (line[0].cy - block[-1].cy > 3 * size or len(block) + len(line) > 100):
            yield combine(block, padding=0.1)
            block = []
        block.extend(line)
    if block:
        yield combine(block, padding=0.1)


def _drawing_chunks(path: Path, page: int, spans: list[Span]):
    words = [w for w in spans if not w.rotation]
    if not words:
        return []
    sheet = Drawing(
        page,
        annotations.detect(spans),
        variants.detect(spans),
        dimensions.detect(path, page, spans),
    )
    designation = sheet.designation
    blocks = []

    def add(kind, span, *, text=None, execution=None, figure=None, **meta):
        if designation:
            meta["designation"] = designation
        block = {
            "kind": kind,
            "address": address(page, span),
            "text": text or span.text,
            "metadata": meta,
        }
        if execution:
            block["execution"] = execution
        if figure:
            block["figure"] = figure
        blocks.append(block)

    stamp = []
    attributes = {}
    for key in ("designation", "material", "mass"):
        entries = sheet.notes.get(key, [])
        if len(entries) == 1:
            item = entries[0]
            if key == "mass":
                label = next(
                    (
                        w
                        for w in words
                        if w.text.casefold() == "масса"
                        and w.x <= item.cx <= w.right
                        and 0 < item.cy - w.cy < 6 * w.h
                    ),
                    None,
                )
                if label:
                    stamp.append(label)
            stamp.append(item)
            attributes[key] = item.text
    if stamp:
        add("title", combine(stamp, padding=0.28), **attributes)

    for row in sheet.variants:
        meta = {}
        cells = [row.designation, "Рис. " + row.figure]
        if row.diameter:
            cells.append("Размер Ø Д " + row.diameter.text)
            meta["diameter"] = row.diameter.text
        if row.coating:
            cells.append("Покрытие поверхности Л " + row.coating.text)
            meta["coating"] = row.coating.text
        add(
            "variant",
            row.row,
            text=" | ".join(cells),
            execution=row.execution,
            figure=row.figure,
            **meta,
        )

    for figure, view in sheet.views.items():
        codes = [v.execution for v in sheet.variants if v.figure == figure]
        scope = {"figure": figure}
        if len(codes) == 1:
            scope["execution"] = codes[0]
        if codes:
            scope["executions"] = ",".join(codes)
        if view.reference:
            add("view", view.reference, **scope)
        if view.length:
            add("dimension", view.length, field="length", **scope)
        if view.end:
            add("dimension", view.end, field="shaft_end", **scope)

    for entry in sheet.notes.get("thread", []):
        add("thread", entry, field="thread")
    for clause in annotations.requirements(words):
        number = re.match(r"\d+", clause.text)[0]
        category = annotations._clause_type(clause.text)
        meta = {"clause": number}
        if category:
            meta["field"] = category
        add("requirement", _fraction(clause, words), **meta, **_scope(clause.text))

    if not blocks:
        for paragraph in _paragraphs(words):
            add("paragraph", paragraph)
    return blocks


def chunks(path: Path, pages: int, *, kind: str | None = None) -> list[dict]:
    """Collect source-only fragments. Document and project IDs belong to the caller."""
    if (
        type(pages) is not int
        or not 1 <= pages <= MAX_PAGES
        or kind not in ("drawing", "equipment", None)
    ):
        raise InvalidDocument("Выберите поддерживаемый документ и число листов.")
    if kind is None:
        first = " ".join(w.text for w in read_spans(path, 1))
        kind = (
            "equipment"
            if re.search(r"табл\.?\s*№\s*\d", first, re.IGNORECASE)
            and "оборудован" in first.casefold()
            else "drawing"
        )
    if kind == "equipment":
        blocks = equipment_chunks(path, pages)
    else:
        blocks = []
        for page in range(1, pages + 1):
            blocks.extend(_drawing_chunks(path, page, read_spans(path, page)))
    if len(blocks) > MAX_CHUNKS or any(len(b["text"]) > MAX_TEXT for b in blocks):
        raise InvalidDocument("Превышено допустимое число или размер фрагментов.")
    return blocks
