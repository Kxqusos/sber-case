"""Page-specific evidence from visible marks, independent of file identity."""

import re
from dataclasses import dataclass
from pathlib import Path

from app import annotations, dimensions, variants
from app.layout import Span, read_spans
from app.pdf import InvalidDocument

CLAUSES = ("nitriding", "substitutes", "casting_accuracy", "prohibited_defects", "allowed_defects")
TABLE_FIELDS = ("diameter", "coating")
DEFAULT_FIELDS = ("length", "material", "mass", "thread")


def address(page: int, span: Span) -> dict:
    return {"type": "pdf", "page": page, "bbox": span.bbox}


@dataclass
class Drawing:
    page: int
    notes: dict[str, list[Span]]
    variants: list[variants.Variant]
    views: dict[str, dimensions.Dimension]

    @property
    def designation(self):
        names = {s.text for s in self.notes.get("designation", [])}
        if len(names) == 1:
            return names.pop()
        if self.variants:
            return next((v.designation for v in self.variants if v.execution == "00"), None)
        return None

    @property
    def kind(self):
        name = self.designation or ""
        if re.search(r"\bвал\b", name, re.IGNORECASE):
            return "shaft"
        if re.search(r"\bкорпус\b", name, re.IGNORECASE):
            return "housing"
        return "unknown"

    def summary(self):
        fields = []
        if any(view.length for view in self.views.values()):
            fields.append("length")
        for key in TABLE_FIELDS:
            if any(getattr(row, key) for row in self.variants) or (
                self.kind == "unknown" and not self.variants and self.notes.get(key)
            ):
                fields.append(key)
        for key in ("material", "mass", "contact_patch", "thread", *CLAUSES):
            if self.notes.get(key):
                fields.append(key)
        if any(view.end for view in self.views.values()):
            fields.append("shaft_end")
        return {
            "page": self.page,
            "designation": self.designation,
            "kind": self.kind,
            "fields": fields,
            "variants": [
                {
                    "execution": row.execution,
                    "figure": row.figure,
                    "designation": row.designation,
                    "address": address(self.page, row.row),
                    "diameter": row.diameter.text if row.diameter else None,
                    "coating": row.coating.text if row.coating else None,
                }
                for row in self.variants
            ],
            "callouts": [
                {"text": span.text, "address": address(self.page, span)}
                for span in self.notes.get("thread", [])
            ],
        }


def analyze(path: Path, page: int) -> Drawing:
    words = read_spans(path, page)
    if not words:
        return Drawing(page, {}, [], {})
    notes = annotations.detect(words)
    sheet = Drawing(page, notes, variants.detect(words), dimensions.detect(path, page, words))
    if (
        sheet.kind == "unknown"
        and not sheet.variants
        and len(sheet.views) <= 1
        and (diameter := annotations.isolated_diameter(words))
    ):
        notes["diameter"] = [diameter]
    return sheet


def describe(path: Path, page: int = 1) -> dict:
    """A missing text layer must not prevent use of the image or manual review."""
    try:
        return analyze(path, page).summary()
    except (TimeoutError, InvalidDocument):
        return Drawing(page, {}, [], {}).summary()


def check_variant(layout: dict | None, execution: str, figure: str):
    from app.http import Problem

    options = (layout or {}).get("variants", [])
    if options and not any(
        item["execution"] == execution and item["figure"] == figure for item in options
    ):
        raise Problem(
            422, "invalid_execution", "Исполнение и рисунок не соответствуют таблице чертежа."
        )
