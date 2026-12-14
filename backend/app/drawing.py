"""Page-specific evidence from visible marks, independent of file identity."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from app import annotations, dimensions, surface_marks, variants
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
    spans: list[Span] = field(default_factory=list)
    marks: list[surface_marks.Mark] | None = None

    def view_bounds(self, figure):
        view = self.views.get(figure)
        if not view or not view.reference or any(not v.reference for v in self.views.values()):
            return None
        top = view.reference.bottom
        bottom = min(
            (v.reference.y for v in self.views.values() if v.reference.y > top), default=1.0
        )
        return top, bottom

    def surfaces(self, execution: str, figure: str) -> list[dict]:
        """Only standalone callouts within one positively identified view are eligible."""
        selected = [v for v in self.variants if v.execution == execution and v.figure == figure]
        if self.variants and len(selected) != 1:
            return []
        result = []
        if (
            selected
            and (cell := selected[0].diameter)
            and annotations.has_fit(cell.text)
            and not surface_marks.other_units(self.spans)
        ):
            # Only the explicitly identified ØД column carries an implied diameter sign.
            fit = surface_marks._FIT.fullmatch(cell.text)
            suffix = cell.text[fit.end("size") :]
            result.append(
                {
                    "page": self.page,
                    "bbox": cell.bbox,
                    "raw_text": cell.text,
                    "kind": "hole" if suffix.isupper() else "outer",
                    "nominal_mm": fit["size"].replace(",", "."),
                    "fit": suffix,
                    "lower_mm": None,
                    "upper_mm": None,
                    "length_mm": None,
                    "count": None,
                    "variable": True,
                }
            )
        top, bottom = 0.0, 1.0
        if self.views:
            if not (bounds := self.view_bounds(figure)):
                return result
            top, bottom = bounds
        elif self.variants or any(
            re.fullmatch(r"рис(?:унок)?\.?\d*", s.text, re.IGNORECASE) for s in self.spans
        ):
            # Missing/overlapping captions or variant rows do not identify a safe view.
            return result
        elif figure != "1" or execution != "00":
            return []
        rows = [v.row for v in self.variants]
        marks = self.marks if self.marks is not None else surface_marks.detect(self.spans)
        for mark in marks:
            s = mark.span
            if (
                s.y < top
                or s.bottom > bottom
                or any(
                    s.right > r.x and s.x < r.right and s.y < r.bottom and s.bottom > r.y
                    for r in rows
                )
            ):
                continue
            if len(s.text) > 100 or re.search(r"[\x00-\x1f]", s.text):
                continue
            result.append(
                {
                    "page": self.page,
                    "bbox": s.bbox,
                    "raw_text": s.text,
                    "kind": mark.kind,
                    "nominal_mm": mark.nominal_mm,
                    "fit": mark.fit,
                    "lower_mm": mark.lower_mm,
                    "upper_mm": mark.upper_mm,
                    "length_mm": mark.length_mm,
                    "count": mark.count,
                    "pitch_mm": mark.pitch_mm,
                }
            )
        return result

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
    marks = surface_marks.detect(words)
    notes = annotations.detect(words, marks=marks)
    sheet = Drawing(
        page, notes, variants.detect(words), dimensions.detect(path, page, words), words, marks
    )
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
