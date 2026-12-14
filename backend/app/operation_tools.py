"""Operation-level selections from a single, immutable warehouse snapshot."""

from collections import Counter
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

from app import cutting, inventory, stock, tool_needs
from app.http import Problem
from app.operations import OperationKind
from app.search import Identifier

ToolKind = Literal["turning_tool", "drill", "mill", "tap", "reamer", "countersink", "wheel"]
Diameter = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,4})(?:\.[0-9]{1,5})?$")]
RowId = Annotated[str, Field(pattern=r"^r[1-9][0-9]{0,5}$")]


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: ToolKind
    quantity: inventory.Quantity
    unit: Literal["pcs", "set"]
    diameter_mm: Diameter | None = None
    drawing_evidence_id: Identifier | None = None

    @model_validator(mode="after")
    def positive_diameter(self):
        if self.diameter_mm is not None and Decimal(self.diameter_mm) <= 0:
            raise ValueError
        if self.drawing_evidence_id is not None and self.kind != "tap":
            raise ValueError("Выноска резьбы относится только к метчику.")
        return self


class Pick(ToolInput):
    catalog_snapshot_id: Identifier
    row_id: RowId


class Query(ToolInput):
    version: int = Field(ge=1)
    operation_kind: OperationKind
    query: str = Field(default="", max_length=160, pattern=r"^[^\x00]*$")
    offset: int = Field(default=0, ge=0, le=100000)
    limit: int = Field(default=12, ge=1, le=50)
    status: Literal["candidate", "shortage", "clarify"] | None = None


def _snapshot(db, card):
    key = card["catalog_snapshot_id"]
    if not key or not (snapshot := inventory.metadata(db, card["project_id"], key))["row_count"]:
        raise Problem(422, "inventory_unavailable", "В паспорте нет доступного снимка склада.")
    return snapshot


def confirmed_thread(fields, drawing_evidence_id=None):
    """Resolve the current passport's callout, including its paired surface anchor."""
    thread = fields.get("thread") or {}
    if "thread_groups" in thread:
        groups = [
            group
            for group in thread["thread_groups"]
            if drawing_evidence_id is None
            or drawing_evidence_id in (group["evidence_id"], group.get("surface_evidence_id"))
        ]
        if len(groups) != 1:
            return None
        group = groups[0]
        thread = {**group, "evidence_ids": [group["evidence_id"]]}
    elif drawing_evidence_id and thread.get("evidence_ids") != [drawing_evidence_id]:
        return None
    if (
        thread.get("confirmed")
        and len(thread["evidence_ids"]) == 1
        and stock.marking(thread.get("value") or "")
    ):
        return thread
    return None


def same_thread(fields, source, target):
    """A single stock row may serve two independently confirmed identical threads."""
    a = confirmed_thread(fields, source)
    b = confirmed_thread(fields, target)
    return bool(a and b and stock.marking(a["value"]) == stock.marking(b["value"]))


def match_row(row, request, snapshot, thread, query=""):
    tap = request.kind == "tap"
    if tap and not thread:
        return None
    result = cutting.classify(
        row,
        request.kind,
        request.unit,
        request.quantity,
        query=query,
        diameter_mm=request.diameter_mm,
        marking=thread["value"] if tap else None,
    )
    if not result:
        return None
    return {
        **inventory.present(row),
        **result,
        "catalog_snapshot_id": snapshot["id"],
        "as_of": snapshot["as_of"],
        "quantity": request.quantity,
        "kind": request.kind,
        "drawing_evidence_id": thread["evidence_ids"][0] if tap else None,
    }


def search(db, card, request: Query, fields):
    if request.kind not in cutting.allowed_kinds(request.operation_kind):
        raise Problem(422, "invalid_field", "Выберите тип инструмента для указанной операции.")
    if request.diameter_mm is not None and request.kind not in cutting.SIZED:
        raise Problem(422, "invalid_field", "Выбранный инструмент не поддерживает фильтр диаметра.")
    snapshot = _snapshot(db, card)
    page = {
        "version": card["version"],
        "catalog_snapshot_id": snapshot["id"],
        "as_of": snapshot["as_of"],
        "items": [],
        "total": 0,
        "counts": {"candidate": 0, "shortage": 0, "clarify": 0},
        "next_offset": None,
        "warning": None,
    }
    thread = confirmed_thread(fields, request.drawing_evidence_id)
    if request.kind == "tap" and not thread:
        if (fields.get("thread") or {}).get("thread_groups"):
            page["warning"] = "Выберите подтверждённую группу резьбы для этого метчика."
        else:
            page["warning"] = (
                "Для подбора метчика подтвердите одну выноску резьбы с размером и полем допуска во вкладке «Сверка»."
            )
        return page
    # Name prefixes narrow the database read. Only the classifier can make a match.
    prefixes = [stock.normalize(prefix) + "%" for prefix in cutting.NAMES[request.kind]]
    rows = db.execute(
        text(
            inventory.ROWS
            + """ AND unit=:unit AND replace(normalized,'Ё','Е') LIKE ANY(CAST(:prefixes AS text[]))
             ORDER BY row_number"""
        ),
        {
            "project": card["project_id"],
            "snapshot": snapshot["id"],
            "unit": request.unit,
            "prefixes": prefixes,
        },
    ).mappings()
    end = request.offset + request.limit
    groups = {"candidate": [], "shortage": [], "clarify": []}
    for row in rows:
        hit = match_row(row, request, snapshot, thread, request.query)
        if hit:
            page["counts"][hit["status"]] += 1
            if request.status and hit["status"] != request.status:
                continue
            page["total"] += 1
            bucket = groups[hit["status"]]
            if len(bucket) < end:
                bucket.append(hit)
    page["items"] = (groups["candidate"] + groups["shortage"] + groups["clarify"])[
        request.offset : end
    ]
    if page["total"] > end:
        page["next_offset"] = end
    return page


def saved_picks(step):
    """Old clients can update text without accidentally clearing tools from newer clients."""
    return [
        Pick(**{k: item[k] for k in Pick.model_fields if k in item})
        for item in step.get("tools", [])
    ]


def assign(db, card, fields, steps, picks):
    """Resolve all stock IDs in one query. A row is counted once per operation, across the plan."""
    totals = Counter()
    for values in picks.values():
        for pick in values:
            totals[int(pick.row_id[1:])] += int(pick.quantity)
    if not totals:
        return
    snapshot = _snapshot(db, card)
    rows = {
        r["row_number"]: r
        for r in db.execute(
            text(inventory.ROWS + " AND row_number=ANY(:numbers)"),
            {"project": card["project_id"], "snapshot": snapshot["id"], "numbers": list(totals)},
        ).mappings()
    }
    for step in steps:
        seen = set()
        assigned = []
        for pick in picks.get(step["id"], []):
            number = int(pick.row_id[1:])
            if number in seen:
                raise Problem(
                    422,
                    "invalid_selection",
                    f"Строка {number} повторяется в операции {step['number']}. Измените количество позиции.",
                )
            seen.add(number)
            if (
                pick.catalog_snapshot_id != snapshot["id"]
                or number not in rows
                or pick.kind not in cutting.allowed_kinds(step["kind"])
            ):
                raise Problem(
                    422,
                    "invalid_selection",
                    f"Операция {step['number']}. Проверьте снимок, строку и вид инструмента.",
                )
            row = rows[number]
            thread = (
                confirmed_thread(fields, pick.drawing_evidence_id) if pick.kind == "tap" else None
            )
            if (
                thread
                and "evidence_id" in thread
                and not tool_needs.allows_tap(step, thread["value"])
            ):
                raise Problem(
                    422,
                    "invalid_selection",
                    f"Операция {step['number']}. Группа резьбы не соответствует обозначению в операции.",
                )
            match = match_row(row, pick, snapshot, thread)
            if not match or match["status"] == "clarify":
                raise Problem(
                    422,
                    "invalid_selection",
                    f"Строка {number} не подходит. Проверьте маркировку, единицу и параметры операции.",
                )
            if match["status"] != "candidate" or totals[number] > Decimal(row["available"]):
                unit = "шт." if pick.unit == "pcs" else "компл."
                raise Problem(
                    422,
                    "invalid_selection",
                    f"Строка {number}. На операции маршрута нужно {totals[number]} {unit}, на складе {row['available']:f} {unit}.",
                )
            assigned.append(match)
        step["tools"] = assigned
