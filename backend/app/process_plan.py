"""Versioned engineering drafts from a single drawing, register and stock snapshot."""

import re
from collections import Counter
from threading import BoundedSemaphore
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app import (
    corpus,
    engineering,
    handbook,
    inventory,
    machines,
    machining,
    operation_tools,
    operations,
    plan_edit,
    plan_model,
    retrieval,
    rules,
    stock,
    surface_routing,
    time_suggestions,
    timing,
    vision,
)
from app.cards import active, detail, etag, get_row, require_edit, save_version
from app.db import engine
from app.http import Access, Problem, authorized, command, missing
from app.pages import read_layout
from app.search import Identifier

router = APIRouter()
_slots = BoundedSemaphore(2)


def _registers(db, project):
    return [
        dict(row)
        for row in db.execute(
            text(f"""SELECT d.version_id AS id,d.filename,1 AS revision,
                coalesce(s.state='ready',false) AS ready
                {retrieval.DOCUMENTS}
                WHERE {retrieval.ORIGINAL} AND d.kind='equipment'
                ORDER BY d.created_at DESC,d.version_id"""),
            {"project": project, "revision": retrieval.INDEX_VERSION},
        ).mappings()
    ]


def _select(sources, version):
    if version is None:
        return sources[0] if len(sources) == 1 else None
    for source in sources:
        if source["id"] == version:
            return source
    raise missing()


def _equipment_rows(db, project, source):
    if not source or not source["ready"]:
        return []
    return (
        db.execute(
            text(f"""SELECT f.evidence_id, f.document_version_id, f.kind, f.metadata,
                   CAST(e.address->>'page' AS integer) AS page, e.raw_text AS text
                {retrieval.FRAGMENTS}
                WHERE {retrieval.ORIGINAL} AND d.kind='equipment' AND d.version_id=:version
                  AND f.kind IN ('equipment_row','equipment_paragraph') AND e.raw_text IS NOT NULL
                ORDER BY page, f.evidence_id"""),
            {"project": project, "revision": retrieval.INDEX_VERSION, "version": source["id"]},
        )
        .mappings()
        .all()
    )


@router.get("/document-versions/{id}/equipment-review", operation_id="getEquipmentReview")
def equipment_review(project_id: str, id: str, db: Access):
    source = _select(_registers(db, project_id), id)
    rows = _equipment_rows(db, project_id, source)
    return {"source": source, "conflicts": machines.equipment_conflicts(rows)}


def _readable_length(value, texts):
    """The first link must be the dimension. Other links may identify its table row."""
    if rules._units(value, texts[0])[0] != "passed":
        return False
    if any(re.match(r"^[+−-]?\d", t) for t in texts[1:]):
        return False
    raw = vision._canonical(texts[0])
    try:
        limits = vision._length_limits(value, value["value"], raw, raw)
        return limits == {
            side: vision._decimal(value[side])
            for side in ("upper", "lower")
            if value.get(side) is not None
        }
    except ValueError:
        return False


def _generic_source(key, reading, sources):
    """Keep automatic work for unclassified parts tied to the marks actually read."""
    texts = [vision._clean(sources[i]["raw_text"] or "") for i in reading["evidence_ids"]]
    if not texts or not all(texts):
        return False
    value = reading.get("value") or ""
    if key == "thread":
        if groups := reading.get("thread_groups"):
            return all(
                stock.marking(g["value"] or "")
                and stock.marking(
                    vision.thread_mark(sources[g["evidence_id"]]["raw_text"] or "") or ""
                )
                for g in groups
            )
        marks = [stock.marking(vision.thread_mark(t) or t) for t in texts]
        return all(marks) and (not value or all(m == stock.marking(value) for m in marks))
    if key == "diameter":
        return value.lstrip("Ø⌀").replace(",", ".") == texts[0].lstrip("Ø⌀").replace(",", ".")
    if key == "contact_patch":
        return bool(
            re.search(r"прилеган|пятно\s+контакта", texts[0], re.IGNORECASE)
            and re.search(rf"(?<![\d.]){re.escape(value)}\s*%", texts[0].replace(",", "."))
        )
    if key == "length":
        return _readable_length(reading, texts)
    if key == "mass":
        return texts[0].replace(",", ".") == value
    if key == "material":
        return bool(re.search(rf"(?<!\w){re.escape(value)}(?!\w)", texts[0], re.IGNORECASE))
    return bool(value) and vision._clean(value) == texts[0]


def _inputs(db, card, warnings):
    """Manual decisions win. Reject ambiguous fields and foreign evidence as a whole."""
    counts = Counter(item["field"] for item in card["fields"])
    readings = {}
    for item in card["fields"]:
        key = item["field"]
        value = item.get("accepted") if item["confirmed"] else item.get("proposed")
        if key == "thread" and (groups := item.get("thread_groups")):
            # Never treat a summary of multiple regions as a global thread size.
            value = {
                "value": None,
                "evidence_ids": [g["evidence_id"] for g in groups],
                "thread_groups": groups,
            }
        if key not in operations.LABELS or not value:
            continue
        if counts[key] > 1:
            continue
        if (
            key == "thread"
            and not item["confirmed"]
            and value.get("reading_status") == "needs_review"
            and value.get("value")
        ):
            warnings.append("Подтвердите применимость резьбы с основного рисунка перед подбором.")
            continue
        if value.get("evidence_ids") and (value.get("value") or key == "thread"):
            readings[key] = {
                **value,
                "confirmed": item["confirmed"],
                "scope": value.get("scope") or item.get("scope"),
            }
    if any(n > 1 for n in counts.values()):
        warnings.append("Повторяющиеся поля исключены. Уточните область действия каждого значения.")
    ids = {i for value in readings.values() for i in value["evidence_ids"]}
    if not ids:
        return {}
    sources = {
        row["id"]: row
        for row in db.execute(
            text("""SELECT e.id,e.address,e.raw_text FROM evidence e LEFT JOIN search_fragments f
            ON f.project_id=e.project_id AND f.document_version_id=e.document_version_id
            AND f.evidence_id=e.id
            WHERE e.project_id=:project_id AND e.document_version_id=:drawing_version_id
              AND e.id=ANY(:ids) AND (e.execution IS NULL OR e.execution=:execution)
              AND (e.figure IS NULL OR e.figure=:figure)
              AND (coalesce(f.metadata->>'executions','')='' OR
                  :execution=ANY(string_to_array(replace(f.metadata->>'executions',' ',''),',')))"""),
            {**card, "ids": list(ids)},
        ).mappings()
        if corpus.applies_to(row["raw_text"] or "", card["execution"])
    }
    valid = {
        k: v
        for k, v in readings.items()
        if set(v["evidence_ids"]) <= sources.keys()
        and all(
            corpus.applies_to(v.get(part) or "", card["execution"]) for part in ("value", "scope")
        )
    }
    if len(valid) < len(readings):
        warnings.append("Часть полей исключена. Проверьте ссылки на чертёж, исполнение и рисунок.")
    if (card.get("drawing_layout") or {}).get("kind", "unknown") == "unknown":
        supported = {k: v for k, v in valid.items() if _generic_source(k, v, sources)}
        if len(supported) != len(valid):
            warnings.append("Часть значений не подтверждается текстом выбранных фрагментов.")
        valid = supported
    # Check today's inputs even for older cards that predate the rule catalogue.
    # A user correction does not by itself resolve a conflicting variable or prohibition.
    results = rules.evaluate(card, [f for f in card["fields"] if f["field"] in valid], sources)
    for result in results:
        key = result["field"]
        if result["status"] == "failed" and key in valid:
            del valid[key]
            warnings.append(f"Поле «{operations.LABELS[key]}» исключено. {result['message']}")
    # Only use a proposal for provisional screening if it can be read back
    # from the same PDF. A conflict with supplied data still needs a decision.
    conflicts = {f["field"] for f in card["findings"] if f["state"] == "open"}
    for key in ("length", "thread"):
        value = valid.get(key)
        if not value or value["confirmed"] or not value.get("value") or key in conflicts:
            continue
        texts = [(sources[i]["raw_text"] or "").strip() for i in value["evidence_ids"]]
        if key == "length":
            value["preview"] = _readable_length(value, texts)
        else:
            target = stock.marking(value["value"])
            value["preview"] = bool(
                target and all(stock.marking(vision.thread_mark(t) or t) == target for t in texts)
            )
    return valid


def _stock(db, card, thread, plan):
    if not thread:
        return
    warnings = plan["warnings"]
    if groups := thread.get("thread_groups"):
        # The standalone stock request is scoped to one explicitly chosen group.
        # Route recommendations use all confirmed groups via the transitions.
        chosen = (card.get("tool_request") or {}).get("evidence_id")
        group = next((g for g in groups if g["confirmed"] and g["evidence_id"] == chosen), None)
        if not group:
            return
        thread = {"value": group["value"], "confirmed": True, "evidence_ids": [chosen]}
    preview = not thread["confirmed"]
    if (preview and not thread.get("preview")) or (
        not preview and len(thread["evidence_ids"]) != 1
    ):
        warnings.append("Выберите выноску резьбы на чертеже для подбора метчиков.")
        return
    target = stock.marking(thread.get("value") or "")
    if not target:
        warnings.append("Для поиска по складу уточните размер резьбы и поле допуска.")
        return
    snapshot = card["catalog_snapshot_id"]
    project = card["project_id"]
    if not snapshot or not (info := inventory.metadata(db, project, snapshot))["row_count"]:
        warnings.append("В карточке нет доступного снимка склада.")
        return
    plan["as_of"] = info["as_of"]
    request = None if preview else card["tool_request"]
    unit, quantity = "pcs", None
    if request:
        if (
            request["catalog_snapshot_id"] != snapshot
            or request["evidence_id"] != thread["evidence_ids"][0]
            or stock.marking(request["marking"]) != target
        ):
            warnings.append(
                "Заявка относится к другой выноске или маркировке. Сверьте её с карточкой."
            )
            return
        unit, quantity = request["unit"], request["quantity"]
    matches = plan["tool_previews"] if preview else plan["tool_matches"]
    for row in db.execute(
        text(inventory.ROWS + " AND attributes->>'kind'='tap' ORDER BY row_number"),
        {"project": project, "snapshot": snapshot},
    ).mappings():
        result = stock.classify(row, target, unit, quantity)
        if result and result[0] == "matches":
            match = {**inventory.present(row), **result[1]}
            matches.append(match)
            selected = card["selected_tool"]
            if (
                selected
                and match["quantity_check"] == "sufficient"
                and selected["selection"]
                == {
                    "catalog_snapshot_id": snapshot,
                    "evidence_id": thread["evidence_ids"][0],
                    "row_id": match["row_id"],
                    "unit": unit,
                    "quantity": quantity,
                    "confirmed": True,
                }
            ):
                plan["selected_tool"] = selected
    if not matches:
        warnings.append("По указанной маркировке нет точных совпадений на выбранном складе.")
    elif preview:
        warnings.append(
            "Метчики найдены по маркировке. Для заявки выберите одну выноску и укажите потребность."
        )
    elif not quantity:
        warnings.append(
            "Количество не задано. Показаны совпадения по маркировке в штуках."
            if unit == "pcs"
            else "Количество не задано. Показаны совпадения по маркировке в комплектах."
        )


def _assemble(db, card, equipment_version_id):
    """Derive the same operation identities and candidate sets for reads and writes."""
    if card["sample"]:
        raise missing()
    project_id = card["project_id"]
    sources = _registers(db, project_id)
    saved = card["plan_edit"]
    if equipment_version_id is None and saved:
        pinned = saved["equipment_version_id"]
        if any(s["id"] == pinned for s in sources):
            equipment_version_id = pinned
    selected = _select(sources, equipment_version_id)
    if card["drawing_layout"] is None:
        # Older imports have no cached first page. Keep GET read-only and use
        # the same geometry for both the type check and variable-data checks.
        card = {**card, "drawing_layout": read_layout(card["drawing_version_id"])}
    layout = card["drawing_layout"]
    kind = layout.get("kind") or "unknown"
    warnings = []
    plan = {
        "card_id": card["id"],
        "edited": saved is not None,
        "version": card["version"],
        "input_version": card["input_version"],
        "batch_size": card["batch_size"],
        "calculation_handbook_id": machining.handbook_id(db, project_id),
        "length_basis": "missing",
        "execution": card["execution"],
        "figure": card["figure"],
        "part_kind": kind,
        "drawing_version_id": card["drawing_version_id"],
        "profile": operations.PROFILE,
        "equipment_sources": sources,
        "equipment_version_id": selected["id"] if selected else None,
        "operations": [],
        "warnings": warnings,
        "tool_matches": [],
        "tool_previews": [],
        "selected_tool": None,
        "catalog_snapshot_id": card["catalog_snapshot_id"],
        "as_of": None,
    }
    if active(card) or card["stage"] == "processing":
        warnings.append("Дождитесь завершения задания и обновите маршрут.")
        return plan, None
    variants = layout.get("variants") or []
    if (
        variants
        and sum(
            v["execution"] == card["execution"] and v["figure"] == card["figure"] for v in variants
        )
        != 1
    ):
        warnings.append("В таблице нет однозначной связи исполнения с рисунком. Уточните карточку.")
        return plan, None
    fields = _inputs(db, card, warnings)
    if kind not in {"shaft", "housing"}:
        plan["part_kind"] = "unknown"
        warnings.append(
            "Общий маршрут по признакам чертежа. Проверьте геометрию и добавьте недостающие операции."
        )
    if not selected:
        warnings.append(
            "Выберите одну ведомость для подбора оборудования."
            if sources
            else "В проекте нет ведомости оборудования. Подбор станков недоступен."
        )
    elif not selected["ready"]:
        warnings.append("Индекс ведомости пока недоступен. Обновите маршрут после индексации.")
    rows = _equipment_rows(db, project_id, selected)
    if fields:
        length = fields.get("length")
        if kind == "shaft" and length and length.get("unit") == "mm":
            if length["confirmed"]:
                plan["length_basis"] = "confirmed"
            elif length.get("preview"):
                plan["length_basis"] = "proposed"
        plan["operations"] = operations.build_operations(plan["part_kind"], fields, rows)
    targets = surface_routing.extend(db, card, plan, fields, rows)
    options = plan_edit.Options(plan["operations"], fields, rows, saved)
    options.surface_targets = targets
    return plan, options


@router.get("/cards/{card_id}/process-plan", operation_id="getProcessPlan")
def process_plan(
    project_id: str, card_id: str, db: Access, equipment_version_id: Identifier | None = None
):
    card = get_row(db, project_id, card_id)
    return engineering.check(card, _current_plan(db, card, equipment_version_id))


def _current_plan(db, card, equipment_version_id):
    """Revalidate a single card snapshot for display and time studies alike."""
    plan, options = _assemble(db, card, equipment_version_id)
    return _hydrate(db, card, plan, options)


def _hydrate(db, card, plan, options):
    project_id = card["project_id"]
    if options is None:
        return plan
    if saved := card["plan_edit"]:
        plan_edit.apply_saved(plan, saved, options)
        try:
            picks = {step["id"]: operation_tools.saved_picks(step) for step in plan["operations"]}
            operation_tools.assign(db, card, options.fields, plan["operations"], picks)
        except Problem as error:
            if error.status != 422:
                raise
            for step in plan["operations"]:
                step["tools"] = []
            plan["warnings"].append("Перепроверьте назначенные инструменты. " + error.message)
        plan_edit.reconcile_calculations(plan, options)
        engineering.reconcile(db, card, plan, options)
        plan_edit.reconcile_timing(plan, options, card["batch_size"])
    if card["catalog_snapshot_id"]:
        catalog = inventory.metadata(db, project_id, card["catalog_snapshot_id"])
        if catalog["row_count"]:
            plan["as_of"] = catalog["as_of"]
    if not plan["operations"]:
        plan["warnings"].append(
            "Недостаточно данных. На вкладке «Сверка» распознайте чертёж или укажите значения с источниками."
        )
        return plan
    if any(op["kind"] == "threading" for op in plan["operations"]):
        _stock(db, card, options.fields.get("thread"), plan)
    handbook.attach_references(db, project_id, plan["operations"])
    return plan


@router.get("/cards/{card_id}/process-plan/machines", operation_id="listProcessMachines")
def process_machines(
    project_id: str,
    card_id: str,
    db: Access,
    kind: operations.OperationKind,
    equipment_version_id: Identifier,
):
    card = get_row(db, project_id, card_id)
    _, options = _assemble(db, card, equipment_version_id)
    return {
        "version": card["version"],
        "equipment_version_id": equipment_version_id,
        "items": options.manual(kind) if options else [],
    }


@router.post("/cards/{card_id}/process-plan/tools/search", operation_id="searchOperationTools")
def search_operation_tools(project_id: str, card_id: str, db: Access, data: operation_tools.Query):
    card = get_row(db, project_id, card_id)
    if card["sample"]:
        raise missing()
    if data.version != card["version"]:
        raise Problem(
            409, "version_conflict", "Паспорт изменился. Обновите маршрут перед подбором."
        )
    if active(card) or card["stage"] != "review":
        raise Problem(409, "invalid_stage", "Дождитесь окончания сверки паспорта.")
    fields = _inputs(db, card, []) if data.kind == "tap" else {}
    return operation_tools.search(db, card, data, fields)


class CalculationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    kind: Literal["turning", "drilling"]
    inputs: machining.MachiningInput


@router.post(
    "/cards/{card_id}/process-plan/calculation", operation_id="previewOperationCalculation"
)
def preview_operation_calculation(
    project_id: str, card_id: str, db: Access, data: CalculationRequest
):
    """Preview entered data, including an unsaved operation. Never modify the route."""
    card = get_row(db, project_id, card_id)
    if card["sample"]:
        raise missing()
    if data.version != card["version"]:
        raise Problem(
            409, "version_conflict", "Паспорт изменился. Обновите маршрут перед расчётом."
        )
    if active(card) or card["stage"] != "review":
        raise Problem(409, "invalid_stage", "Дождитесь окончания сверки паспорта.")
    return {"version": card["version"], "calculation": plan_edit.calculate(data.kind, data.inputs)}


def _timing_preview(db, card, data: timing.TimingRequest):
    if card["sample"]:
        raise missing()
    if data.version != card["version"]:
        raise Problem(409, "version_conflict", "Паспорт изменился. Обновите маршрут.")
    if active(card) or card["stage"] != "review":
        raise Problem(409, "invalid_stage", "Дождитесь окончания сверки паспорта.")
    saved = card["plan_edit"]
    # Resolve a pinned register from the current card. A removed register must
    # trigger the same stale-plan check as a switch to another one.
    plan = _current_plan(db, card, None if saved else data.equipment_version_id)
    if saved and data.equipment_version_id != plan["equipment_version_id"]:
        raise Problem(409, "version_conflict", "Ведомость изменилась. Сначала сохраните маршрут.")
    snapshot = plan_edit.timing_snapshot(plan, saved)
    return snapshot, timing.preview(db, card["project_id"], plan, data)


@router.post("/cards/{card_id}/process-plan/timing/suggestions", operation_id="suggestTiming")
def suggest_timing(project_id: str, card_id: str, db: Access, data: time_suggestions.Request):
    """Derive a read-only proposal from exactly the route being edited."""
    card = get_row(db, project_id, card_id)
    if card["sample"]:
        raise missing()
    if data.version != card["version"]:
        raise Problem(409, "version_conflict", "Данные детали изменились. Обновите маршрут.")
    if active(card) or card["stage"] != "review" or (card["plan_edit"] or {}).get("finalization"):
        raise Problem(409, "invalid_stage", "Для подбора норм нужен открытый маршрут.")
    plan = _current_plan(db, card, None if card["plan_edit"] else data.equipment_version_id)
    if data.equipment_version_id != plan["equipment_version_id"]:
        raise Problem(409, "version_conflict", "Ведомость изменилась. Сначала сохраните маршрут.")
    if not any(step["id"] == data.operation_id for step in plan["operations"]):
        raise Problem(422, "invalid_field", "Выберите операцию текущего маршрута.")
    return time_suggestions.suggest(db, card, plan, data)


@router.post("/cards/{card_id}/process-plan/timing/preview", operation_id="previewTiming")
def preview_timing(project_id: str, card_id: str, db: Access, data: timing.TimingRequest):
    _, result = _timing_preview(db, get_row(db, project_id, card_id), data)
    return result


@router.put("/cards/{card_id}/process-plan/timing", operation_id="saveTiming")
def save_timing(
    project_id: str, card_id: str, db: Access, request: Request, data: timing.TimingRequest
):
    card = get_row(db, project_id, card_id, lock=True)
    if card["sample"]:
        raise missing()

    def execute():
        require_edit(card, request)
        snapshot, result = _timing_preview(db, card, data)
        computed = {op["id"]: op["timing"] for op in result["operations"]}
        for step in snapshot["operations"]:
            if value := computed[step["id"]]:
                step["timing"] = value
        summary = result["time_summary"]
        count = summary["timed_count"]
        if count:
            snapshot["time_summary"] = summary
        event = {
            "reason": f"Нормирование времени. Операций с расчётом — {count} из {len(computed)}."
        }
        row = save_version(db, card, {"plan_edit": snapshot}, "plan_saved", event=event)
        return 200, detail(row), {"ETag": etag(row)}

    return command(db, request, data.model_dump(exclude_unset=True), execute)


@router.put("/cards/{card_id}/process-plan", operation_id="saveProcessPlan")
def save_process_plan(
    project_id: str, card_id: str, db: Access, request: Request, data: plan_edit.ProcessPlanEdit
):
    card = get_row(db, project_id, card_id, lock=True)

    def execute():
        require_edit(card, request)
        if card["stage"] != "review":
            raise Problem(409, "invalid_stage", "Перед редактированием откройте сверку чертежа.")
        if data.operations is None:
            if data.equipment_version_id is not None:
                raise Problem(422, "invalid_field", "Для сброса маршрута очистите выбор ведомости.")
            saved = None
            event = {"reason": "Восстановлен автоматический маршрут. Назначения сняты."}
        else:
            _, options = _assemble(db, card, data.equipment_version_id)
            if options is None:
                raise Problem(409, "invalid_stage", "Дождитесь сверки и проверьте исполнение.")
            saved = plan_edit.snapshot(data, options)
            picks = {}
            for step in data.operations:
                previous = options.previous.get(step.id)
                if (
                    "tools" not in step.model_fields_set
                    and previous
                    and step.kind == previous["kind"]
                ):
                    picks[step.id] = operation_tools.saved_picks(previous)
                else:
                    picks[step.id] = step.tools
            operation_tools.assign(db, card, options.fields, saved["operations"], picks)
            plan_edit.reconcile_calculations(saved, options, data)
            engineering.reconcile(db, card, saved, options, editing=True)
            plan_edit.reconcile_timing(saved, options, card["batch_size"])
            refs = [op["machine"]["evidence_id"] for op in saved["operations"] if op["machine"]]
            tools = [tool for op in saved["operations"] for tool in op["tools"]]
            calculations = sum("calculation" in op for op in saved["operations"])
            reviewed = [
                op["number"]
                for op in saved["operations"]
                if (op.get("machine") or {}).get("resolution")
            ]
            event = {
                "reason": (
                    f"Операций — {len(saved['operations'])}. Назначений оборудования — {len(refs)}. "
                    f"Позиций инструмента по операциям — {len(tools)}. Расчётов — {calculations}."
                    + (" Станки с обоснованием выбора · " + ", ".join(reviewed) if reviewed else "")
                ),
                "evidence_ids": list(dict.fromkeys([*refs, *(t["evidence_id"] for t in tools)])),
            }
        row = save_version(
            db, card, {"plan_edit": saved}, "plan_saved" if saved else "plan_reset", event=event
        )
        return 200, detail(row), {"ETag": etag(row)}

    return command(db, request, data.model_dump(exclude_unset=True), execute)


class ProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    equipment_version_id: Identifier | None = None


@router.post("/cards/{card_id}/process-plan/proposal", operation_id="proposeProcessPlan")
def propose_process_plan(project_id: str, card_id: str, data: ProposalRequest, request: Request):
    """Keep local inference outside a transaction. Recheck scope and version on return."""
    changed = Problem(409, "version_conflict", "Данные изменились. Обновите паспорт детали.")
    with engine.begin() as db:
        authorized(request, db)
        card = get_row(db, project_id, card_id)
        plan = _current_plan(db, card, data.equipment_version_id)
        if plan["version"] != data.version:
            raise changed
        # Free-form edits are user instructions to colleagues, not source material
        # for Qwen. Keep the current numbering for the remaining original steps.
        plan["operations"] = [op for op in plan["operations"] if op["origin"] == "automatic"]
        plan.pop("time_summary", None)
        for field in ("engineering", "route_check", "finalization"):
            plan.pop(field, None)
        for operation in plan["operations"]:
            if operation.get("machine"):
                operation["machine"].pop("resolution", None)
            if operation["kind"] == "threading":
                # The passport and geometry can cite two crops of the same arrow.
                count = sum(
                    mark["kind"] == "tap" and mark["evidence_id"] in operation["evidence_ids"]
                    for mark in card.get("surface_marks") or []
                )
                if count:
                    operation["callout_count"] = count
            operation.pop("calculation", None)
            operation.pop("timing", None)
            operation.pop("transition_time_min", None)
            operation.pop("transition_basis", None)
    if _slots.acquire(blocking=False):
        try:
            proposal = plan_model.propose(plan)
        finally:
            _slots.release()
    else:
        proposal = plan_model.fallback(plan)
    with engine.begin() as db:
        authorized(request, db)
        current = get_row(db, project_id, card_id)
        if current["sample"] or current["version"] != data.version:
            raise changed
        if _registers(db, project_id) != plan["equipment_sources"]:
            raise changed
    return {
        **{
            key: plan[key]
            for key in ("card_id", "version", "input_version", "equipment_version_id")
        },
        **proposal,
    }
