"""Versioned engineering work and locally rendered route cards for the training project."""

from copy import deepcopy
from datetime import UTC, datetime
from threading import BoundedSemaphore
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app import (
    engineering,
    engineering_math,
    machining,
    plan_edit,
    process_plan,
    route_pdf,
    surface_routing,
    timing,
)
from app.cards import active, detail, etag, get_row, require_edit, save_version
from app.documents import get_source
from app.http import Access, Problem, command, current_user, missing, utc
from app.search import Identifier

router = APIRouter(prefix="/cards/{card_id}/process-plan")
_renderers = BoundedSemaphore(2)


class Finalize(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    designation: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$"
        ),
    ]
    confirmed: bool

    @model_validator(mode="after")
    def require_consent(self):
        if not self.confirmed:
            raise ValueError
        return self


class Reopen(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    reason: machining.Source


def _check(card, version):
    if card["sample"]:
        raise missing()
    if card["version"] != version:
        raise Problem(409, "version_conflict", "Паспорт изменился. Обновите маршрут.")
    if active(card) or card["stage"] != "review":
        raise Problem(409, "invalid_stage", "Дождитесь завершения сверки паспорта.")


def _prepare(db, card, data):
    _check(card, data.version)
    if (card["plan_edit"] or {}).get("finalization"):
        raise Problem(409, "invalid_stage", "Верните маршрут в работу перед изменением переходов.")
    get_source(db, card["project_id"], card["drawing_version_id"])
    plan, options = process_plan._assemble(db, card, data.equipment_version_id)
    if options is None or plan["equipment_version_id"] != data.equipment_version_id:
        raise Problem(409, "version_conflict", "Выбранная ведомость изменилась.")
    process_plan._hydrate(db, card, plan, options)
    # Reuse the validated, ordered operation snapshot. A transition cannot change
    # stock allocation or silently remove an existing machine or time study.
    snapshot = plan_edit.timing_snapshot(plan, card["plan_edit"])
    result = engineering.study(db, card, plan, data.inputs, options)
    return snapshot, result


@router.get("/engineering/suggestions", operation_id="getEngineeringSuggestions")
def suggest_engineering(
    project_id: str,
    card_id: str,
    db: Access,
    version: Annotated[int, Query(ge=1)],
    equipment_version_id: Identifier | None = None,
):
    card = get_row(db, project_id, card_id)
    _check(card, version)
    if (card["plan_edit"] or {}).get("finalization"):
        raise Problem(409, "invalid_stage", "Верните маршрут в работу перед изменением переходов.")
    get_source(db, project_id, card["drawing_version_id"])
    plan, options = process_plan._assemble(db, card, equipment_version_id)
    if options is None:
        raise Problem(409, "invalid_stage", "Проверьте исполнение и рисунок.")
    process_plan._hydrate(db, card, plan, options)
    return surface_routing.suggestions(card, plan, options.surface_targets)


@router.post("/engineering/preview", operation_id="previewEngineering")
def preview_engineering(
    project_id: str, card_id: str, db: Access, data: engineering_math.EngineeringRequest
):
    _, result = _prepare(db, get_row(db, project_id, card_id), data)
    return result


@router.put("/engineering", operation_id="saveEngineering")
def save_engineering(
    project_id: str,
    card_id: str,
    db: Access,
    request: Request,
    data: engineering_math.EngineeringRequest,
):
    card = get_row(db, project_id, card_id, lock=True)

    def execute():
        require_edit(card, request)
        snapshot, result = _prepare(db, card, data)
        engineering.bind(snapshot, result)
        saved = card["plan_edit"] or {}
        previous = {s["id"]: s for s in saved.get("operations", [])}
        for step in snapshot["operations"]:
            old = previous.get(step["id"])
            if (
                old
                and old.get("timing")
                and plan_edit._same_timing_inputs(old, step)
                and not plan_edit.dimensions_changed(saved.get("engineering"), result, step["id"])
            ):
                step["timing"] = deepcopy(old["timing"])
        timing.refresh(snapshot, card["batch_size"])
        count = sum(len(o.transitions) for o in data.inputs.operations)
        event = {
            "reason": f"Поверхностей — {len(data.inputs.surfaces)}. Переходов — {count}.",
            "evidence_ids": list(
                dict.fromkeys(s.evidence_id for s in data.inputs.surfaces if s.evidence_id)
            ),
        }
        row = save_version(db, card, {"plan_edit": snapshot}, "plan_saved", event=event)
        return 200, detail(row), {"ETag": etag(row)}

    return command(db, request, data.model_dump(), execute)


@router.post("/finalize", operation_id="finalizeRoute")
def finalize_route(project_id: str, card_id: str, db: Access, request: Request, data: Finalize):
    card = get_row(db, project_id, card_id, lock=True)

    def execute():
        require_edit(card, request)
        _check(card, data.version)
        get_source(db, project_id, card["drawing_version_id"])
        plan = engineering.check(card, process_plan._current_plan(db, card, None))
        if not plan["route_check"]["complete"]:
            raise Problem(409, "not_ready", plan["route_check"]["issues"][0]["message"])
        snapshot = deepcopy(card["plan_edit"])
        plan_edit.timing_snapshot(plan, snapshot)
        snapshot["finalization"] = {
            "version": card["version"] + 1,
            "at": utc(datetime.now(UTC)),
            "author": current_user()["display_name"],
            "designation": data.designation,
        }
        row = save_version(
            db,
            card,
            {"plan_edit": snapshot},
            "route_finalized",
            event={"reason": f"Зафиксирована маршрутная карта {data.designation}."},
        )
        return 200, detail(row), {"ETag": etag(row)}

    return command(db, request, data.model_dump(), execute)


@router.post("/reopen", operation_id="reopenRoute")
def reopen_route(project_id: str, card_id: str, db: Access, request: Request, data: Reopen):
    card = get_row(db, project_id, card_id, lock=True)

    def execute():
        require_edit(card, request, reopen=True)
        _check(card, data.version)
        snapshot = deepcopy(card["plan_edit"] or {})
        if not snapshot.pop("finalization", None):
            raise Problem(409, "invalid_stage", "Маршрут уже открыт для работы.")
        row = save_version(
            db, card, {"plan_edit": snapshot}, "route_reopened", event={"reason": data.reason}
        )
        return 200, detail(row), {"ETag": etag(row)}

    return command(db, request, data.model_dump(), execute)


@router.get("/route-card.pdf", operation_id="downloadRouteCard")
def route_card(project_id: str, card_id: str, db: Access, version: Annotated[int, Query(ge=1)]):
    card = get_row(db, project_id, card_id)
    if card["sample"]:
        raise missing()
    if card["version"] != version:
        raise Problem(409, "version_conflict", "Обновите паспорт перед печатью карты.")
    get_source(db, project_id, card["drawing_version_id"])
    plan = engineering.check(card, process_plan._current_plan(db, card, None))
    if not plan["operations"] or (
        (card["plan_edit"] or {}).get("finalization") and not plan.get("finalization")
    ):
        raise Problem(409, "not_ready", "Проверьте доступность исходных данных карты.")
    if not _renderers.acquire(timeout=3):
        raise Problem(503, "busy", "Печать занята. Повторите запрос.")
    try:
        output = route_pdf.render_route(detail(card), plan)
    finally:
        _renderers.release()
    return Response(
        output,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="route-card-{card_id}-v{version}.pdf"'
        },
    )
