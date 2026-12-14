"""Review and commit tool proposals without accepting client-side route snapshots."""

from copy import deepcopy
from dataclasses import replace
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from app import (
    engineering,
    engineering_math,
    inventory,
    operation_tools,
    plan_edit,
    process_plan,
    stock,
    tool_matching,
    tool_needs,
    tool_ranking,
)
from app.cards import active, detail, etag, get_row, require_edit, save_version
from app.db import engine
from app.http import Access, Problem, authorized, command, missing
from app.search import Identifier

router = APIRouter(prefix="/cards/{card_id}/process-plan/tools")
Unit = Literal["pcs", "set"]


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: plan_edit.OperationId
    transition_id: engineering_math.Key | None


class Diameter(Target):
    diameter_mm: operation_tools.Diameter


class Context(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    equipment_version_id: Identifier | None
    diameters: list[Diameter] = Field(default_factory=list, max_length=300)


class Query(Context):
    quantity: inventory.Quantity
    unit: Unit
    use_models: bool = False


class Selection(Target):
    row_id: operation_tools.RowId
    quantity: inventory.Quantity
    unit: Unit


class Confirm(Context):
    catalog_snapshot_id: Identifier
    confirmed: bool
    selections: list[Selection] = Field(min_length=1, max_length=300)


def _changed():
    return Problem(
        409, "version_conflict", "Данные изменились. Обновите маршрут и повторите подбор."
    )


def _check(card, version):
    if card["sample"]:
        raise missing()
    if card["version"] != version:
        raise _changed()
    if card["stage"] != "review" or active(card) or (card["plan_edit"] or {}).get("finalization"):
        raise Problem(409, "invalid_stage", "Для подбора нужен редактируемый маршрут на сверке.")


def _load(db, card, data):
    _check(card, data.version)
    plan, options = process_plan._assemble(db, card, data.equipment_version_id)
    if options is None:
        raise Problem(409, "invalid_stage", "Проверьте исполнение и рисунок.")
    process_plan._hydrate(db, card, plan, options)
    if not plan["operations"] or plan["equipment_version_id"] != data.equipment_version_id:
        raise _changed()
    if not plan["as_of"]:
        raise Problem(422, "inventory_unavailable", "Для подбора нужен загруженный снимок склада.")
    # A read may suppress stale assignments. A bulk edit must never materialize those omissions.
    saved = card["plan_edit"] or {}
    if saved.get("engineering") and not plan.get("engineering"):
        raise _changed()
    if any(
        old.get("timing") and not new.get("timing")
        for old, new in zip(saved.get("operations", []), plan["operations"])
    ):
        raise _changed()
    snapshot = plan_edit.timing_snapshot(plan, card["plan_edit"])
    requirements = tool_needs.needs(
        {**plan, "surface_targets": options.surface_targets}, options.fields
    )
    # A user can supply a missing diameter. A known size, conflict or prohibition
    # cannot be overridden through this shortcut.
    positions = {
        (n.operation_id, n.transition_id): i
        for i, n in enumerate(requirements)
        if n.can_set_diameter
    }
    for size in data.diameters:
        position = positions.pop((size.operation_id, size.transition_id), None)
        diameter = stock.number(size.diameter_mm)
        if position is None or diameter == "0":
            raise Problem(
                422,
                "invalid_field",
                "Задайте один положительный диаметр для шага без известного размера.",
            )
        original = requirements[position]
        requirements[position] = replace(
            original,
            diameter_mm=diameter,
            entered=True,
            reason="Рабочий диаметр указан вручную.",
            query=f"{original.query} Ø{diameter}",
        )
    return plan, options, snapshot, requirements


@router.post("/suggestions", operation_id="suggestRouteTools")
def suggest(project_id: str, card_id: str, data: Query, request: Request):
    # Local inference is optional. Release the database connection while it runs.
    with engine.begin() as db:
        authorized(request, db)
        card = get_row(db, project_id, card_id)
        plan, options, _, requirements = _load(db, card, data)
        result = tool_matching.preview(
            db, card, plan, options.fields, requirements, data.quantity, data.unit
        )
    if data.use_models:
        if process_plan._slots.acquire(blocking=False):
            try:
                models, notes = tool_ranking.refine(result["items"])
                result["models"] = models
                result["warnings"].extend(notes)
            finally:
                process_plan._slots.release()
        else:
            result["warnings"].append("Модели заняты. Показан подбор по правилам.")
        with engine.begin() as db:
            authorized(request, db)
            current = get_row(db, project_id, card_id)
            _check(current, data.version)
            if (
                current["catalog_snapshot_id"] != card["catalog_snapshot_id"]
                or process_plan._registers(db, project_id) != plan["equipment_sources"]
            ):
                raise _changed()
    for item in result["items"]:
        item.pop("query", None)
    return result


def _invalid(message="Позиция не подходит к текущему переходу. Повторите подбор."):
    return Problem(422, "invalid_selection", message)


def _assign(db, card, data, plan, options, snapshot, requirements):
    if card["catalog_snapshot_id"] != data.catalog_snapshot_id:
        raise _invalid("Выбран другой снимок склада. Повторите подбор.")
    needs = {(r.operation_id, r.transition_id): r for r in requirements}
    steps = snapshot["operations"]
    picks = {step["id"]: {p.row_id: p for p in operation_tools.saved_picks(step)} for step in steps}
    moves = {
        t["id"]: t
        for op in (snapshot.get("engineering") or {}).get("inputs", {}).get("operations", [])
        for t in op["transitions"]
    }
    selected = set()
    checks = []
    for row in data.selections:
        key = (row.operation_id, row.transition_id)
        need = needs.pop(key, None)
        if not need or not need.searchable:
            raise _invalid()
        assigned = picks[row.operation_id]
        previous = assigned.get(row.row_id)
        if previous:
            if (previous.kind, previous.unit, previous.quantity) != (
                need.kind,
                row.unit,
                row.quantity,
            ):
                raise _invalid(
                    "У одной позиции в операции должны совпадать тип, единица и количество."
                )
        elif len(assigned) >= 20:
            raise _invalid("На одну операцию можно назначить до 20 позиций.")
        else:
            assigned[row.row_id] = operation_tools.Pick(
                kind=need.kind,
                diameter_mm=need.diameter_mm,
                drawing_evidence_id=need.drawing_evidence_id,
                quantity=row.quantity,
                catalog_snapshot_id=data.catalog_snapshot_id,
                row_id=row.row_id,
                unit=row.unit,
            )
        if row.transition_id is not None:
            move = moves[row.transition_id]
            if move.get("tool_row_id"):
                raise _invalid()
            move["tool_row_id"] = row.row_id
        selected.add((row.operation_id, row.row_id))
        checks.append((need, row))
    # Resolve each row and enforce total demand across all existing and new assignments.
    operation_tools.assign(
        db, card, options.fields, steps, {k: list(v.values()) for k, v in picks.items()}
    )
    tools = {(step["id"], t["row_id"]): t for step in steps for t in step["tools"]}
    for need, row in checks:
        tool = tools[row.operation_id, row.row_id]
        if not tool_matching.compatible(need, tool, moves.get(row.transition_id), options.fields):
            raise _invalid()
    plan_edit.reconcile_calculations(snapshot, options)
    study = snapshot.get("engineering")
    if study:
        inputs = engineering_math.EngineeringInput(**study["inputs"])
        hydrated = [
            {**step, "machines": op["machines"]}
            for step, op in zip(steps, plan["operations"], strict=True)
        ]
        engineering.bind(
            snapshot, engineering.study(db, card, {"operations": hydrated}, inputs, options)
        )
    plan_edit.reconcile_timing(snapshot, options, card["batch_size"])
    return {
        "reason": f"Подбор инструмента подтверждён. Позиций по операциям — {len(selected)}.",
        "evidence_ids": list(
            dict.fromkeys(t["evidence_id"] for k, t in tools.items() if k in selected)
        ),
    }


@router.put("/suggestions", operation_id="applyRouteTools")
def apply(project_id: str, card_id: str, db: Access, request: Request, data: Confirm):
    card = get_row(db, project_id, card_id, lock=True)

    def execute():
        require_edit(card, request)
        if not data.confirmed:
            raise _invalid("Подтвердите проверку выбранных позиций.")
        plan, options, snapshot, requirements = _load(db, card, data)
        saved = deepcopy(snapshot)
        event = _assign(db, card, data, plan, options, saved, requirements)
        row = save_version(db, card, {"plan_edit": saved}, "plan_saved", event=event)
        return 200, detail(row), {"ETag": etag(row)}

    return command(db, request, data.model_dump(), execute)
