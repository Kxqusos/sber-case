"""Operation time for one sequential batch with explicit, versioned inputs."""

from decimal import Decimal, localcontext

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app import engineering_math, machining, time_standards
from app.http import Problem
from app.search import Identifier


class TimingItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    standard_id: Identifier | None = None
    manual: time_standards.TimeRule | None = None
    quantity: int = Field(ge=1, le=10000)

    @model_validator(mode="after")
    def exclusive_source(self):
        if (self.standard_id is None) == (self.manual is None):
            raise ValueError
        return self


class OperationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: Identifier
    items: list[TimingItem] = Field(max_length=24)


class TimingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    equipment_version_id: Identifier | None
    operations: list[OperationInput] = Field(min_length=1, max_length=60)


_ZERO = Decimal(0)
_show = machining._show
_line = machining._line


def _archived_inputs(step):
    calc = step.get("calculation")
    if calc:
        inputs = calc["inputs"]
        if any(
            time_standards.archived_source(source)
            for source in (
                inputs["geometry_source"],
                inputs["regime_source"],
                inputs.get("machine_source"),
                *(f["source"] for f in inputs["factors"]),
            )
        ):
            return True
    for move in (step.get("transition_basis") or {}).get("transitions", []):
        if time_standards.archived_source(move.get("manual_source")) or any(
            time_standards.archived_source((move.get(key) or {}).get("source"))
            for key in ("allowance", "mode", "estimate")
        ):
            return True
    return False


def _resolve(step, items, records):
    """Bind each submitted ID to a traceable copy of a project-scoped record."""

    def reject(message):
        raise Problem(422, "invalid_field", f"Операция {step['number']}. {message}")

    if _archived_inputs(step):
        reject("Замените условные параметры расчёта данными предприятия и укажите источники.")
    seen = set()
    components = []
    kinds = set()
    capacity = None
    for item in items:
        row = None
        if item.standard_id:
            if item.standard_id.startswith("demo-"):
                reject(
                    "Замените архивную запись нормативом из справочника или введите свои данные."
                )
            row = records.get(item.standard_id)
            if not row or row["example"] or row["kind"] not in (None, step["kind"]):
                reject("Выберите норматив для этого вида работ.")
            rule = row["rule"]
            key = row["series_id"]
        else:
            rule = item.manual.model_dump()
            key = (rule["category"], rule["label"].casefold(), rule["source"].casefold())
        category = rule["category"]
        if key in seen:
            reject("Норматив повторяется. Укажите число повторений в одной строке.")
        if category in {"basic", "setup_total", "service_rest"} and category in kinds:
            reject("Суммарное время одной категории можно указать только один раз.")
        if item.quantity != 1 and (
            category in {"basic", "setup_total", "service_rest"} or rule["unit"] == "percent"
        ):
            reject("Для общей нормы или процента укажите одно применение.")
        if row and row["page"] in (214, 215, 216):
            # Tables 6.1 and 6.3/6.4 share a capacity column for the same machine.
            column = row["id"].rsplit("-", 1)[-1]
            if capacity is not None and capacity != column:
                reject("Для обслуживания и наладки выберите один диапазон параметров станка.")
            capacity = column
        if row and row["page"] in (215, 216):
            if "base_setup" in seen or item.quantity != 1:
                reject("Базовая наладка из пособия учитывается один раз на партию.")
            seen.add("base_setup")
        kinds.add(category)
        seen.add(key)
        components.append(
            {
                "rule": rule,
                "quantity": item.quantity,
                "standard_id": item.standard_id,
                "version": row["version"] if row else None,
                "page": row["page"] if row else None,
                "example": row["example"] if row else False,
            }
        )
    if step.get("transition_basis") and not step.get("transition_time_min"):
        reject("Заполните режимы и время всех переходов операции.")
    if step.get("calculation") or step.get("transition_basis"):
        if "basic" in kinds:
            reject("Основное время уже рассчитано по режимам. Уберите повторный ввод Т₀.")
    elif "basic" not in kinds:
        reject("Укажите Т₀ или сохраните расчёт режимов.")
    if "auxiliary" not in kinds:
        reject("Укажите вспомогательное время.")
    for total, parts, label in (
        ("service_rest", {"service", "rest"}, "обслуживание и отдых"),
        ("setup_total", {"setup", "finish"}, "подготовку и завершение"),
    ):
        if total in kinds:
            if kinds & parts:
                reject(f"Укажите {label} либо суммарно, либо по отдельности.")
        elif not parts <= kinds:
            reject(f"Укажите {label}. При отсутствии затрат задайте ноль с основанием.")
    return components


def _minutes(components, categories, base=_ZERO):
    total = _ZERO
    for item in components:
        rule = item["rule"]
        if rule["category"] not in categories:
            continue
        amount = Decimal(rule["value"]) * item["quantity"]
        if rule["unit"] == "percent":
            amount = base * amount / 100
        item["minutes"] = _show(amount)
        total += amount
    return total


def _values(piece, setup, size):
    return {
        "piece_min": _show(piece),
        "setup_min": _show(setup),
        "batch_size": size,
        "unit_min": _show(piece + setup / size) if size else None,
        "batch_min": _show(piece * size + setup) if size else None,
    }


def _evaluate(step, data, size):
    components = data["components"]
    calc = step.get("calculation")
    transitions = step.get("transition_basis")
    if transitions:
        try:
            basic = engineering_math.duration(transitions)
        except machining.CalculationError as exc:
            raise Problem(422, "invalid_field", str(exc)) from exc
    elif calc:
        try:
            basic = machining.duration(calc)
        except machining.CalculationError as exc:
            raise Problem(422, "invalid_field", str(exc)) from exc
    else:
        basic = _minutes(components, {"basic"})
    auxiliary = _minutes(components, {"auxiliary"})
    operative = basic + auxiliary
    allowance = _minutes(components, {"service", "rest", "service_rest"}, operative)
    piece = operative + allowance
    setup = _minutes(components, {"setup", "finish", "setup_total"})
    lines = [
        _line(
            "Оперативное время",
            "Топ = Т₀ + Тв",
            f"{_show(basic)} + {_show(auxiliary)}",
            operative,
            "мин",
        ),
    ]
    for item in components:
        rule = item["rule"]
        if rule["unit"] == "percent":
            lines.append(
                _line(
                    rule["label"],
                    "Т = Топ × P / 100",
                    f"{_show(operative)} × {rule['value']} / 100",
                    operative * Decimal(rule["value"]) / 100,
                    "мин",
                )
            )
    setup_terms = [
        i["minutes"]
        for i in components
        if i["rule"]["category"] in {"setup", "finish", "setup_total"}
    ]
    lines += [
        _line(
            "Штучное время",
            "Тшт = Топ + Тоб.от",
            f"{_show(operative)} + {_show(allowance)}",
            piece,
            "мин",
        ),
        _line(
            "Подготовка и завершение",
            "Тпз = Σ действий на партию",
            " + ".join(setup_terms),
            setup,
            "мин",
        ),
    ]
    if size:
        lines += [
            _line(
                "Штучно-калькуляционное время",
                "Тш-к = Тшт + Тпз / N",
                f"{_show(piece)} + {_show(setup)} / {size}",
                piece + setup / size,
                "мин",
            ),
            _line(
                "Время на партию",
                "Тпарт = Тшт × N + Тпз",
                f"{_show(piece)} × {size} + {_show(setup)}",
                piece * size + setup,
                "мин",
            ),
        ]
    data.update(
        profile="timing-1",
        from_calculation=bool(calc or transitions),
        example=False,
        lines=lines,
        basic_min=_show(basic),
        auxiliary_min=_show(auxiliary),
        operative_min=_show(operative),
        allowances_min=_show(allowance),
        **_values(piece, setup, size),
    )
    return piece, setup


def _total(operations, size):
    """Sum unrounded durations, including each setup once, never extrapolate missing steps."""
    piece = setup = _ZERO
    count = 0
    example = False
    with localcontext(prec=80):
        for step in operations:
            if not (data := step.get("timing")):
                continue
            # Leave archived inputs and results intact but never count them as real work.
            if (
                data.get("example")
                or _archived_inputs(step)
                or any(
                    c["example"]
                    or (c.get("standard_id") or "").startswith("demo-")
                    or time_standards.archived_source(c["rule"].get("source"))
                    for c in data["components"]
                )
            ):
                data["example"] = True
                example = True
                continue
            item_piece, item_setup = _evaluate(step, data, size)
            piece += item_piece
            setup += item_setup
            count += 1
        totals = _values(piece, setup, size)
        if not count:
            totals.update(piece_min=None, setup_min=None, unit_min=None, batch_min=None)
        return {
            "operation_count": len(operations),
            "timed_count": count,
            "complete": count > 0 and count == len(operations),
            "example": example,
            "batch_hours": _show((piece * size + setup) / 60) if size and count else None,
            **totals,
        }


def refresh(plan, batch_size):
    """Recalculate from the values pinned in a snapshot, without reading newer standards."""
    summary = _total(plan["operations"], batch_size)
    if summary["timed_count"]:
        plan["time_summary"] = summary
    else:
        plan.pop("time_summary", None)


def preview(db, project_id, plan, data):
    steps = plan["operations"]
    if plan["equipment_version_id"] != data.equipment_version_id or [
        step["id"] for step in steps
    ] != [entry.id for entry in data.operations]:
        raise Problem(
            409, "version_conflict", "Состав маршрута или ведомость изменились. Обновите паспорт."
        )
    records = {row["id"]: row for row in time_standards.catalogue(db, project_id)}
    operations = []
    for step, entry in zip(steps, data.operations, strict=True):
        value = None
        if entry.items:
            value = {
                "items": [item.model_dump(exclude_none=True) for item in entry.items],
                "components": _resolve(step, entry.items, records),
            }
        operations.append(
            {
                "id": step["id"],
                "timing": value,
                "calculation": step.get("calculation"),
                "transition_basis": step.get("transition_basis"),
            }
        )
    summary = _total(operations, plan["batch_size"])
    return {
        "version": plan["version"],
        "time_summary": summary,
        "operations": [{"id": op["id"], "timing": op["timing"]} for op in operations],
    }
