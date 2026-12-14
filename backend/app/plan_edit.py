"""Reconcile editable operation text and order with server-owned references and resources."""

from copy import deepcopy
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from app import machining
from app.http import Problem
from app.operation_tools import Pick
from app.operations import OperationKind, machine_options
from app.search import Identifier

OperationId = Annotated[str, Field(pattern=r"^(auto-[a-z0-9-]{1,60}|manual-[0-9a-f]{32})$")]
NonEmpty = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")
]


def _trim_resolution(value: str) -> str:
    if not value.strip():
        raise ValueError("Укажите основание выбора станка.")
    return value.strip()


MachineResolution = Annotated[
    str,
    StringConstraints(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f\x7f\x85\u2028\u2029]+$"),
    AfterValidator(_trim_resolution),
]


class OperationEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: OperationId
    kind: OperationKind
    title: NonEmpty = Field(max_length=160)
    surface: NonEmpty = Field(max_length=240)
    description: NonEmpty = Field(max_length=2000)
    machine_evidence_id: Identifier | None
    machine_resolution: MachineResolution | None = None
    tools: list[Pick] = Field(default_factory=list, max_length=20)
    calculation: machining.MachiningInput | None = None


class ProcessPlanEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    equipment_version_id: Identifier | None
    operations: Annotated[list[OperationEdit], Field(min_length=1, max_length=60)] | None


class Options:
    """One bounded lookup per operation kind, including repeated manual operations."""

    def __init__(self, base, fields, rows, saved):
        self.base = {op["id"]: op for op in base}
        self.fields = fields
        self.rows = rows
        self.equipment_version_id = saved["equipment_version_id"] if saved else None
        self.previous = {op["id"]: op for op in saved["operations"]} if saved else {}
        self.engineering = saved.get("engineering") if saved else None
        self.surface_targets = []
        self._by_kind = {}

    def manual(self, kind):
        if kind not in self._by_kind:
            self._by_kind[kind] = machine_options(kind, self.fields, self.rows)
        return self._by_kind[kind]

    def choices(self, key, kind):
        if key.startswith("manual-"):
            return self.manual(kind)
        base = self.base.get(key)
        # A previously saved automatic step can outlive its supporting field.
        # Keep the text editable but never infer equipment from a lost source.
        known = base or self.previous.get(key)
        if not known or kind != known["kind"]:
            raise Problem(422, "invalid_field", "Проверьте вид работы и источник операции.")
        return base["machines"] if base else []


def candidate(items, evidence_id, resolution=None):
    """Rebuild the assignment from this register. A resolution cannot override a limit."""
    item = next((m for m in items if m["evidence_id"] == evidence_id), None)
    if not item:
        return None
    if item["status"] == "candidate" and resolution is None:
        return item
    if (
        item["status"] == "conflict"
        and item.get("model")
        and item.get("eligibility") in {"candidate", "unknown"}
        and isinstance(resolution, str)
        and resolution.strip()
    ):
        return {**item, "resolution": resolution.strip()}
    return None


def _resolution(op, options, equipment_version_id):
    """An old client may omit a saved justification only for the exact same selection."""
    if "machine_resolution" in op.model_fields_set:
        return op.machine_resolution
    previous = options.previous.get(op.id)
    if (
        previous
        and previous["kind"] == op.kind
        and options.equipment_version_id == equipment_version_id
        and (machine := previous.get("machine"))
        and machine["evidence_id"] == op.machine_evidence_id
    ):
        return machine.get("resolution")
    return None


def snapshot(data: ProcessPlanEdit, options: Options):
    """Rebuild the assignment from the selected register, never from browser text."""
    steps = []
    seen = set()
    for i, op in enumerate(data.operations, 1):
        if op.id in seen:
            raise Problem(422, "invalid_field", "В маршруте повторяется идентификатор операции.")
        seen.add(op.id)
        choices = options.choices(op.id, op.kind)
        selected = None
        resolution = _resolution(op, options, data.equipment_version_id)
        if op.machine_evidence_id:
            selected = candidate(choices, op.machine_evidence_id, resolution)
            if not selected or not data.equipment_version_id:
                raise Problem(
                    422,
                    "invalid_selection",
                    f"Операция {i * 5:03d}. Выберите подходящую строку текущей ведомости. "
                    "Для спорной строки укажите основание по паспорту станка.",
                )
        elif resolution is not None:
            raise Problem(422, "invalid_selection", "Укажите строку станка для обоснования выбора.")
        steps.append(
            {
                **op.model_dump(
                    exclude={"machine_evidence_id", "machine_resolution", "tools", "calculation"}
                ),
                "tools": [],
                "number": f"{i * 5:03d}",
                "machine": selected,
            }
        )
    return {"equipment_version_id": data.equipment_version_id, "operations": steps}


def calculate(kind: str, data: machining.MachiningInput) -> dict:
    try:
        return machining.calculate(kind, data)
    except machining.CalculationError as exc:
        raise Problem(422, "invalid_field", str(exc)) from exc


def _machine_setup(machine):
    if not machine:
        return None
    # Presentation and ranking can change without altering a physical setup.
    return {
        key: value
        for key, value in machine.items()
        if key not in {"reason", "recommended", "eligibility", "resolution"}
    }


def _same_setup(previous, step):
    # Older saved operations predate the optional list of cutting tools.
    return (
        previous.get("tools", []) == step["tools"]
        and _machine_setup(previous["machine"]) == _machine_setup(step["machine"])
        and all(previous[k] == step[k] for k in ("kind", "surface", "title", "description"))
    )


def reconcile_calculations(plan, options: Options, edits: ProcessPlanEdit | None = None):
    """Run after checking actual machines and tools. Only the server can supply a result."""
    for i, step in enumerate(plan["operations"]):
        previous = options.previous.get(step["id"])
        change = edits.operations[i] if edits else None
        # A read may have overlaid the saved result before validating assignments.
        step.pop("calculation", None)
        if change and "calculation" in change.model_fields_set:
            data = change.calculation
            if data is None:
                continue
            result = calculate(step["kind"], data)
            if step["kind"] == "turning" and (machine := step["machine"]):
                # The register limits the machined surface, not approach and overrun.
                for key, value, label in (
                    ("diameter_mm", data.diameter_mm, "Диаметр"),
                    ("max_length_mm", data.length_mm, "Длина точения"),
                ):
                    if (limit := machine.get(key)) and Decimal(value) > Decimal(limit):
                        raise Problem(
                            422,
                            "invalid_selection",
                            f"Операция {step['number']}. {label} превышает предел станка {limit} мм.",
                        )
            if step["kind"] == "drilling":
                diameters = {
                    Decimal(tool["diameter_mm"])
                    for tool in step["tools"]
                    if tool["kind"] == "drill" and tool.get("diameter_mm")
                }
                if diameters and Decimal(data.diameter_mm) not in diameters:
                    raise Problem(
                        422,
                        "invalid_selection",
                        f"Операция {step['number']}. Диаметр в расчёте не совпадает с назначенными свёрлами.",
                    )
            step["calculation"] = result
        elif previous and previous.get("calculation"):
            # A reorder changes the display number only. Never transfer a result
            # to a different setup or a modified transition with the same ID.
            # A previously unpinned route may now have a single automatically
            # displayed register. It had no assignment to invalidate.
            same_register = options.equipment_version_id in (None, plan["equipment_version_id"])
            if same_register and _same_setup(previous, step):
                step["calculation"] = previous["calculation"]
            elif not edits and "warnings" in plan:
                plan["warnings"].append(
                    f"Операция {step['number']}. Условия изменились. Проверьте расчёт повторно."
                )


def _same_timing_inputs(previous, step):
    def basis(value):
        if calculation := value.get("calculation"):
            return tuple(calculation[k] for k in ("kind", "profile", "inputs", "time_min"))
        return None

    return (
        previous["id"] == step["id"]
        and _same_setup(previous, step)
        and basis(previous) == basis(step)
        and previous.get("transition_basis") == step.get("transition_basis")
        and previous.get("transition_time_min") == step.get("transition_time_min")
    )


def dimensions_changed(old, new, operation_id):
    """Include the effect of machining a shared surface in a later operation."""

    def dependencies(study):
        if not study:
            return None, {}, []
        used = {
            t["surface_id"]
            for op in study["inputs"]["operations"]
            if op["id"] == operation_id
            for t in op["transitions"]
            if t.get("surface_id")
        }
        surfaces = {s["id"]: s for s in study["inputs"]["surfaces"] if s["id"] in used}
        sizes = [
            t["allowance"]
            for op in study["operations"]
            if op["id"] == operation_id
            for t in op["transitions"]
        ]
        return study["inputs"]["blank"], surfaces, sizes

    return dependencies(old) != dependencies(new)


def reconcile_timing(plan, options: Options, batch_size: int | None):
    """Keep times across reordering, after equipment, tools and T₀ have been checked."""
    from app import timing

    same_register = options.equipment_version_id in (None, plan["equipment_version_id"])
    for step in plan["operations"]:
        step.pop("timing", None)
        previous = options.previous.get(step["id"])
        if not previous or not previous.get("timing"):
            continue
        if (
            same_register
            and _same_timing_inputs(previous, step)
            and not dimensions_changed(options.engineering, plan.get("engineering"), step["id"])
        ):
            step["timing"] = deepcopy(previous["timing"])
        elif "warnings" in plan:
            plan["warnings"].append(
                f"Операция {step['number']}. Условия изменились. Проверьте нормы времени повторно."
            )
    timing.refresh(plan, batch_size)


def timing_snapshot(plan, saved):
    """Materialize only editable fields. A timing edit cannot change other assignments."""
    fields = ("id", "number", "kind", "title", "surface", "description", "machine", "tools")
    steps = []
    for step in plan["operations"]:
        item = {key: step[key] for key in fields}
        for field in ("calculation", "transition_basis", "transition_time_min"):
            if field in step:
                item[field] = step[field]
        steps.append(item)
    if saved and (
        saved["equipment_version_id"] not in (None, plan["equipment_version_id"])
        or len(steps) != len(saved["operations"])
        or any(
            not _same_timing_inputs(old, step)
            for old, step in zip(saved["operations"], steps, strict=True)
        )
    ):
        raise Problem(
            409,
            "version_conflict",
            "Назначения или расчёты изменились. Сначала проверьте и сохраните маршрут.",
        )
    snapshot = {"equipment_version_id": plan["equipment_version_id"], "operations": steps}
    if plan.get("engineering"):
        snapshot["engineering"] = plan["engineering"]
    return snapshot


def apply_saved(plan, saved, options: Options):
    """Use saved order and text but always recheck current eligibility and drawing links."""
    result = []
    stale = False
    same_source = saved["equipment_version_id"] == plan["equipment_version_id"]
    for entry in saved["operations"]:
        key, kind = entry["id"], entry["kind"]
        base = options.base.get(key)
        if base:
            origin = (
                "edited"
                if any(entry[k] != base[k] for k in ("title", "surface", "description"))
                else "automatic"
            )
        elif key.startswith("manual-"):
            origin = "manual"
            base = {
                "reason": "Операция добавлена вручную.",
                "needs": [],
                "evidence_ids": [],
            }
        else:
            origin = "edited"
            base = {
                "reason": "Прежнее основание операции больше не найдено на чертеже.",
                "needs": ["Проверить операцию после изменения исходных данных."],
                "evidence_ids": [],
            }
            plan["warnings"].append(f"Операция {entry['number']} потеряла привязку к чертежу.")
        choices = options.choices(key, kind)
        assigned = None
        if machine := entry["machine"]:
            if same_source:
                assigned = candidate(choices, machine["evidence_id"], machine.get("resolution"))
            if not assigned:
                stale = True
        result.append(
            {
                **base,
                **entry,
                "origin": origin,
                "machine": assigned,
                "machines": choices,
                "tools": entry.get("tools", []),
            }
        )
    if not same_source:
        plan["warnings"].append(
            "Открыта другая ведомость. При сохранении останутся только назначения из неё."
        )
    elif stale:
        plan["warnings"].append(
            "Часть станков больше не проходит отбор. Выберите оборудование заново."
        )
    if options.base.keys() - options.previous.keys():
        plan["warnings"].append(
            "В сохранённый маршрут вошли не все автоматические операции. Сверьте его с требованиями чертежа."
        )
    plan["operations"] = result
