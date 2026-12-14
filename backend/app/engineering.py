"""Verify route references and join geometry, transition resources, and time studies."""

from copy import deepcopy
from decimal import Decimal

from pydantic import ValidationError

from app import corpus, engineering_math, evidence, machining, plan_edit, stock
from app.http import Problem

METHODS = {
    "turning": {"turning", "boring", "drilling", "reaming", "countersinking", "thread_turning"},
    "milling": {"milling", "drilling", "boring", "reaming", "countersinking", "tapping"},
    "drilling": {"drilling", "reaming", "countersinking", "tapping"},
    "threading": {"tapping", "thread_turning", "drilling", "countersinking"},
    "finishing": {"grinding"},
}
TOOLS = {
    "turning": "turning_tool",
    "boring": "turning_tool",
    "thread_turning": "turning_tool",
    "drilling": "drill",
    "milling": "mill",
    "tapping": "tap",
    "reaming": "reamer",
    "countersinking": "countersink",
    "grinding": "wheel",
}


def issue(message, operation=None, transition=None, surface=None):
    return {
        "message": message,
        "operation_id": operation["id"] if operation else None,
        "transition_id": transition.id if transition else None,
        "surface_id": surface.id if surface else (transition.surface_id if transition else None),
    }


def _drawing(db, card, surfaces):
    ids = list(dict.fromkeys(s.evidence_id for s in surfaces if s.evidence_id))
    if not ids:
        return
    for row in evidence.get_linked(db, card, ids):
        if row["address"]["type"] != "pdf" or not corpus.applies_to(
            row.get("raw_text") or "", card["execution"]
        ):
            raise Problem(422, "invalid_evidence", "Выберите область чертежа текущего исполнения.")


def _resource(step, move, result, surface, issues):
    def reject(message):
        raise Problem(
            422, "invalid_selection", f"Операция {step['number']}, «{move.title}». {message}"
        )

    def missing(message):
        issues.append(issue(message, step, move))

    if move.method != "manual" and move.method not in METHODS.get(step["kind"], set()):
        reject("Способ обработки не соответствует виду операции.")
    if move.estimate and move.method == "boring" and step["kind"] != "turning":
        reject("Коэффициент растачивания на с. 146 применим только к токарному станку.")
    if move.machine_evidence_id:
        machine = plan_edit.candidate(step["machines"], move.machine_evidence_id)
        if not machine:
            reject("Станок отсутствует среди кандидатов этой операции.")
        if step["machine"] and step["machine"]["evidence_id"] != move.machine_evidence_id:
            reject("Выбран другой станок. Проверьте назначение операции.")
        result["machine"] = machine
    if move.tool_row_id:
        tool = next((t for t in step["tools"] if t["row_id"] == move.tool_row_id), None)
        if not tool or (move.method != "manual" and tool["kind"] != TOOLS[move.method]):
            reject("Выберите инструмент нужного вида из назначений операции.")
        result["tool"] = tool
    if move.method == "manual":
        return
    machine, tool, mode = result["machine"], result["tool"], move.mode
    if not machine:
        missing("Выберите станок перехода.")
    if not tool:
        missing("Укажите строку назначенного инструмента.")
    if surface:
        if (
            move.method in ("boring", "reaming", "drilling", "countersinking", "tapping")
            and surface.kind != "inner"
        ):
            reject("Для обработки отверстия выберите внутренний диаметр.")
        if move.method == "turning" and surface.kind != "outer":
            reject("Для продольного точения выберите наружный диаметр.")
    if not mode:
        return
    diameter = Decimal(mode.diameter_mm)
    if tool and tool.get("diameter_mm") and Decimal(tool["diameter_mm"]) != diameter:
        reject("Диаметр инструмента отличается от диаметра в режиме.")
    if tool and tool["kind"] == "tap":
        pitch = stock.attributes(tool["raw_name"]).get("pitch")
        if pitch and mode.pitch_mm and Decimal(pitch) != Decimal(mode.pitch_mm):
            reject("Шаг резьбы отличается от указанного для метчика.")
    if (allowance := result["allowance"]) and move.method in (
        "turning",
        "drilling",
        "reaming",
        "boring",
    ):
        key = "before_mm" if move.method == "turning" else "after_mm"
        if diameter != Decimal(allowance[key]):
            missing(
                f"Сверьте диаметр режима с цепочкой размеров. Расчётный диаметр {allowance[key]} мм."
            )
    if machine and step["kind"] == "turning":
        if (maximum := machine["max_length_mm"]) and Decimal(mode.length_mm) > Decimal(maximum):
            reject("Длина обработки превышает предел станка.")
        if (maximum := machine["diameter_mm"]) and diameter > Decimal(maximum):
            reject("Диаметр превышает предел станка.")


def study(db, card, plan, inputs):
    if [op.id for op in inputs.operations] != [op["id"] for op in plan["operations"]]:
        raise Problem(
            409, "version_conflict", "Порядок или состав операций изменился. Обновите маршрут."
        )
    _drawing(db, card, inputs.surfaces)
    try:
        result = engineering_math.calculate(inputs)
    except machining.CalculationError as exc:
        raise Problem(422, "invalid_field", str(exc)) from exc
    issues = result["issues"]
    surfaces = {s.id: s for s in inputs.surfaces}
    for surface in inputs.surfaces:
        if not surface.evidence_id:
            issues.append(issue("Укажите фрагмент чертежа поверхности.", surface=surface))
    for op, step, calculated in zip(
        inputs.operations, plan["operations"], result["operations"], strict=True
    ):
        if not (op.shop and op.station and op.code):
            issues.append(issue("Заполните цех, участок и код операции.", step))
        if (
            step["kind"] in {"turning", "milling", "drilling", "threading"}
            and op.transitions
            and all(m.method == "manual" for m in op.transitions)
        ):
            issues.append(issue("Для операции резания нужен переход с режимом обработки.", step))
        assigned = set()
        for move, outcome in zip(op.transitions, calculated["transitions"], strict=True):
            _resource(step, move, outcome, surfaces.get(move.surface_id), issues)
            if move.machine_evidence_id:
                assigned.add(move.machine_evidence_id)
        if len(assigned) > 1:
            issues.append(
                issue("Разделите обработку на разных станках на отдельные операции.", step)
            )
    result["complete"] = not issues
    return result


def bind(plan, result):
    """Keep inputs with each operation so batch-only changes never reuse rounded times."""
    plan["engineering"] = result
    for step, row, calculated in zip(
        plan["operations"], result["inputs"]["operations"], result["operations"], strict=True
    ):
        step.pop("transition_time_min", None)
        step.pop("transition_basis", None)
        if row["transitions"]:
            step.pop("calculation", None)
            step["transition_basis"] = row
            step["transition_time_min"] = calculated["basic_min"]


def reconcile(db, card, plan, options, *, editing=False):
    """Rebuild the chain in the new order, keeping links only to current resources."""
    previous = card["plan_edit"] or {}
    old = previous.get("engineering")
    if not old:
        return
    entries = {item["id"]: item for item in old["inputs"]["operations"]}
    inputs = []
    hydrated = []
    for step in plan["operations"]:
        step.pop("transition_basis", None)
        step.pop("transition_time_min", None)
        old_step = options.previous.get(step["id"])
        entry = deepcopy(entries.get(step["id"]))
        if not entry or not old_step or step["kind"] != old_step["kind"]:
            entry = {"id": step["id"], "shop": "", "station": "", "code": "", "transitions": []}
        if editing and entry["transitions"] and step.get("calculation"):
            raise Problem(
                422, "invalid_field", "Задайте режимы в переходах вместо второго расчёта операции."
            )
        machines = options.choices(step["id"], step["kind"]) if editing else step["machines"]
        for move in entry["transitions"]:
            machine = move.get("machine_evidence_id")
            if machine and (
                not plan_edit.candidate(machines, machine)
                or (step["machine"] and step["machine"]["evidence_id"] != machine)
            ):
                move["machine_evidence_id"] = None
            if not any(t["row_id"] == move.get("tool_row_id") for t in step["tools"]):
                move["tool_row_id"] = None
        inputs.append(entry)
        hydrated.append({**step, "machines": machines})
    try:
        payload = engineering_math.EngineeringInput(**{**old["inputs"], "operations": inputs})
        updated = study(db, card, {"operations": hydrated}, payload)
    except (Problem, ValidationError) as exc:
        if editing:
            if isinstance(exc, Problem):
                raise
            raise Problem(422, "invalid_field", "Проверьте последовательность переходов.") from exc
        plan["warnings"].append(
            "Основания переходов изменились. Проверьте поверхности и назначения."
        )
        return
    bind(plan, updated)


def synthetic(study):
    def labeled(item):
        if isinstance(item, list):
            return any(labeled(value) for value in item)
        if isinstance(item, dict):
            return any(
                (
                    key.endswith("source")
                    and isinstance(value, str)
                    and value.casefold().startswith("учебный пример")
                )
                or labeled(value)
                for key, value in item.items()
            )
        return False

    return labeled(study["inputs"])


def check(card, plan):
    study = plan.get("engineering")
    problems = list(study["issues"]) if study else []
    if not plan["operations"]:
        problems.append(issue("Составьте маршрут изготовления."))
    if not study:
        problems.append(issue("Опишите заготовку, поверхности и переходы."))
    elif synthetic(study):
        problems.append(issue("Замените учебный пример данными с проверенными источниками."))
    if study and (
        not study.get("blank")
        or not study["surfaces"]
        or not any(
            tr["method"] != "manual"
            for op in study["inputs"]["operations"]
            for tr in op["transitions"]
        )
    ):
        problems.append(
            issue(
                "Для итоговой карты изготовления нужны заготовка, поверхности и переходы обработки."
            )
        )
    if not card["batch_size"]:
        problems.append(issue("Укажите размер партии."))
    if any(f["state"] == "open" for f in card["findings"]):
        problems.append(issue("Разберите открытые замечания на вкладке «Сверка»."))
    if not card["fields"] or any(not f["confirmed"] for f in card["fields"]):
        problems.append(issue("Подтвердите параметры паспорта по чертежу."))
    if plan["operations"] and plan["operations"][-1]["kind"] != "inspection":
        problems.append(issue("Проверьте наличие завершающей контрольной операции."))
    for step in plan["operations"]:
        if not step.get("timing"):
            problems.append(issue("Заполните норму времени.", step))
        elif step["timing"]["example"]:
            problems.append(issue("Замените учебные значения норм времени.", step))
    if study and study.get("blank"):
        blank = study["inputs"]["blank"]
        material = next(
            (f for f in card["fields"] if f["field"] == "material" and f["confirmed"]), None
        )
        actual = (material.get("accepted") or {}).get("value") if material else None
        if (
            actual
            and "".join(actual.split()).casefold() != "".join(blank["material"].split()).casefold()
        ):
            problems.append(
                issue("Материал заготовки отличается от подтверждённого материала детали.")
            )
        dims = study["blank"]["dimensions"]
        mass = study["blank"]["mass_kg"]
        if mass and any(
            field["field"] == "mass"
            and field["confirmed"]
            and (value := field.get("accepted"))
            and value.get("unit") == "kg"
            and _reading_number(value.get("value")) > Decimal(mass)
            for field in card["fields"]
        ):
            problems.append(
                issue(
                    "Масса заготовки меньше подтверждённой массы детали. Сверьте материал и размеры."
                )
            )
        length = dims.get("length_mm")
        if length and plan["part_kind"] == "shaft":
            part = next(
                (
                    f.get("accepted")
                    for f in card["fields"]
                    if f["field"] == "length" and f["confirmed"]
                ),
                None,
            )
            if (
                part
                and part.get("unit") == "mm"
                and _reading_number(part.get("value")) > Decimal(length)
            ):
                problems.append(issue("Длина заготовки меньше подтверждённой длины вала."))
        for op, raw, step in zip(
            study["operations"], study["inputs"]["operations"], plan["operations"], strict=True
        ):
            for entry, move in zip(op["transitions"], raw["transitions"], strict=True):
                machine = entry.get("machine")
                if (
                    length
                    and move["method"] == "turning"
                    and move.get("mode")
                    and Decimal(move["mode"]["length_mm"]) > Decimal(length)
                ):
                    problems.append(issue("Длина точения превышает длину заготовки.", op))
                    break
                if not machine or step["kind"] != "turning":
                    continue
                if any(
                    dims.get(d) and machine.get(m) and Decimal(dims[d]) > Decimal(machine[m])
                    for d, m in (("diameter_mm", "diameter_mm"), ("length_mm", "max_length_mm"))
                ):
                    problems.append(
                        issue("Проверьте габарит заготовки по пределу назначенного станка.", op)
                    )
                    break
    plan["route_check"] = {"complete": not problems, "issues": problems}
    if not problems and (final := (card["plan_edit"] or {}).get("finalization")):
        plan["finalization"] = final
    return plan


def _reading_number(value):
    """Only plain numeric readings in an explicitly known unit can be screened."""
    raw = str(value).strip().replace(",", ".")
    if raw.replace(".", "", 1).isdigit() and raw.isascii() and len(raw) <= 32:
        return Decimal(raw)
    return Decimal(0)
