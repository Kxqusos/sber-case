"""Read-only proposals for operation time, with a reason for every retained standard."""

import re
from collections import defaultdict
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app import engineering_math, time_standards, timing
from app.plan_edit import OperationId
from app.search import Identifier

Category = Literal[
    "basic", "auxiliary", "service", "rest", "service_rest", "setup", "finish", "setup_total"
]


class Conditions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    center_height_mm: engineering_math.Positive | None = None
    max_drilling_mm: engineering_math.Positive | None = None
    mounting: Literal["centres", "chuck", "table_unclamped", "other"] | None = None
    tool_count: int | None = Field(default=None, ge=1, le=10000)
    mechanical_feed: bool | None = None
    vertical_or_radial: bool | None = None


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    equipment_version_id: Identifier | None
    operation_id: OperationId
    conditions: Conditions = Field(default_factory=Conditions)
    occupied: list[Category] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def distinct_categories(self):
        if len(set(self.occupied)) != len(self.occupied):
            raise ValueError("Категория уже указана.")
        return self


_NUMBER = r"([1-9]\d{0,5}(?:[.,]\d{1,6})?|0[.,]\d{1,6})"
_MEASURES = {
    "turning": ("center_height_mm", "высота центров", r"\bвысота\s+центров"),
    "drilling": (
        "max_drilling_mm",
        "максимальный диаметр сверления",
        r"\b(?:наибольший|максимальный|макс\.?)\s*(?:диаметр|[ø⌀])\s+сверления",
    ),
}
_MOUNTING = {
    "centres": "в центрах",
    "chuck": "в самоцентрирующем патроне",
    "table_unclamped": "на столе без крепления",
}
_NEEDED = {
    "basic": "Задайте режимы обработки или укажите основное время с источником.",
    "auxiliary": "Укажите время вспомогательных действий на деталь и число повторений.",
    "service_rest": "Укажите обслуживание и отдых вместе или раздельно.",
    "service": "Добавьте время обслуживания.",
    "rest": "Добавьте время отдыха.",
    "setup": "Укажите подготовку на партию.",
    "finish": "Добавьте завершение работы на партию. Для нулевого времени нужно основание.",
    "setup_total": "Укажите подготовку и завершение на партию вместе или раздельно.",
}


def _capacity(spec, pattern):
    """Only explicit machine properties in millimetres. Reject ranges and competing values."""
    spec = " ".join(spec.casefold().split())
    spans = list(re.finditer(pattern + r"\b", spec))
    values = set()
    for span in spans:
        tail = spec[span.end() :]
        match = re.match(
            rf"\s*(?:[:–—-]\s*)?{_NUMBER}\s*мм\b"
            rf"(?!\s*(?:[/–—±-]|(?:,|или|либо|и)\s*\d))"
            rf"|\s*,\s*мм\s*[:–—-]?\s*{_NUMBER}(?=\s*(?:$|[|;]))",
            tail,
        )
        if not match:
            return None
        values.add(Decimal((match[1] or match[2]).replace(",", ".")))
    if len(values) == 1 and (value := values.pop()) > 0:
        return format(value.normalize(), "f")
    return None


def _assigned_machine(plan, step):
    if step.get("machine"):
        return step["machine"]
    # A machine chosen only at transition level must be the same throughout.
    for operation in (plan.get("engineering") or {}).get("operations", []):
        if operation["id"] == step["id"]:
            rows = [t.get("machine") for t in operation["transitions"]]
            if rows and all(rows) and len({m["evidence_id"] for m in rows}) == 1:
                return rows[0]
    return {}


def _conditions(plan, step, supplied):
    values = supplied.model_dump()
    derived, warnings = [], []
    kind = step["kind"]
    if kind not in _MEASURES:
        return values, derived, warnings

    def add(key, value, reason, *, passport=False):
        current = values[key]
        if current is not None:
            if not passport:
                return
            same = Decimal(current) == Decimal(value) if key.endswith("_mm") else current == value
            if not same:
                warnings.append("Введённое условие расходится с ведомостью. " + reason)
                values[key] = None
                return
        values[key] = value
        derived.append({"field": key, "reason": reason})

    machine = _assigned_machine(plan, step)
    if machine:
        description = f"{machine['model']}, с. {machine['page']}"
        if machine.get("row_number"):
            description += f", строка {machine['row_number']}"
        description += "."
        key, label, pattern = _MEASURES[kind]
        if capacity := _capacity(machine["spec"], pattern):
            add(
                key,
                capacity,
                f"Ведомость, {description} {label.capitalize()} {capacity} мм.",
                passport=True,
            )
        if kind == "drilling":
            name = machine["machine"].casefold()
            if re.search(r"\b(?:вертикально|радиально)[ -]+сверлильн", name) and not re.search(
                r"фрезерн|расточн", name
            ):
                add(
                    "vertical_or_radial",
                    True,
                    f"Тип станка по ведомости, {description}",
                    passport=True,
                )
            elif re.search(r"\b(?:настольно|горизонтально)[ -]+сверлильн", name):
                add(
                    "vertical_or_radial",
                    False,
                    f"Другой тип станка по ведомости, {description}",
                    passport=True,
                )
        if machine.get("status") == "conflict":
            warnings.append("Станок выбран по спорной строке. Сверьте условия с паспортом.")
    moves = (step.get("transition_basis") or {}).get("transitions", [])
    setups = {" ".join(m["setup"].casefold().split()) for m in moves}
    for key, label in _MOUNTING.items():
        if setups == {label}:
            add("mounting", key, f"Все переходы выполняются {label}.")
    tools = step.get("tools") or []
    ids = {t["row_id"] for t in tools}
    cutting_moves = [m for m in moves if m["method"] != "manual"]
    complete = not moves or (cutting_moves and {m.get("tool_row_id") for m in cutting_moves} == ids)
    if complete and ids and all(t["unit"] == "pcs" and t["quantity"] == "1" for t in tools):
        add(
            "tool_count",
            len(ids),
            f"Назначено разных позиций по одной штуке — {len(ids)}. Сверьте состав наладки.",
        )
    return values, derived, warnings


def _latest(records, kind):
    """Preserve older revisions for existing norms, not for fresh recommendations."""
    current = {}
    for row in records:
        if (
            row["page"] is not None
            or row["example"]
            or row["kind"] not in (kind, None)
            or row["id"].startswith("demo-")
            or time_standards.archived_source(row["rule"]["source"])
        ):
            continue
        series = row["series_id"]
        if series not in current or current[series]["version"] < row["version"]:
            current[series] = row
    by_category = defaultdict(list)
    for row in current.values():
        by_category[row["rule"]["category"]].append(row)
    return by_category


def _book_column(records, kind, value):
    """Read the bounds from the same reference IDs used by the timing calculator."""
    by_column = defaultdict(dict)
    prefix = f"book-{kind}-"
    for row in records:
        if row["page"] in (214, 215, 216) and row["id"].startswith(prefix):
            label, _, bound = row["id"][len(prefix) :].rpartition("-")
            by_column[Decimal(bound)][label] = row
    for bound in sorted(by_column):
        if Decimal(value) <= bound:
            return by_column[bound]
    return {}


def _book(step, records, service, setup, conditions, missing, offer):
    kind = step["kind"]
    key, label, _ = _MEASURES[kind]
    capacity = conditions[key]
    column = _book_column(records, kind, capacity) if capacity else {}
    mounting = conditions["mounting"]
    tools = conditions["tool_count"]
    allowed = (
        {"centres": "setup-centres", "chuck": "setup-chuck"}
        if kind == "turning"
        else {"table_unclamped": "setup-table"}
    )
    if setup and mounting and mounting not in allowed:
        missing("setup", "Для этого способа установки в справочнике нет подходящей строки пособия.")
        setup = False
    elif setup and tools is not None and not (tools == 2 if kind == "turning" else 1 <= tools <= 5):
        missing(
            "setup",
            "Пособие описывает наладку для двух инструментов при точении и от одного до пяти при сверлении.",
        )
        setup = False
    drilling = (
        {
            "vertical_or_radial": "Подтвердите вертикально- или радиально-сверлильный тип станка.",
            "mechanical_feed": "Укажите, используется ли механическая подача.",
        }
        if kind == "drilling"
        else {}
    )
    if service and any(conditions[field] is False for field in drilling):
        missing("service_rest", "При данном типе станка или подаче строка таблицы 6.1 неприменима.")
        service = False
    if not (setup or service):
        return
    if not capacity:
        missing(key, f"Нужна характеристика станка по паспорту — {label}.")
    elif not column:
        missing(key, "Значение вне диапазона таблиц пособия. Выберите норматив предприятия.")
        return
    reason = f"{label.capitalize()} {capacity} мм."
    if service:
        for field, ask in drilling.items():
            if conditions[field] is None:
                missing(field, ask)
        if column and all(conditions[field] for field in drilling):
            offer(column["service-rest"], f"{reason} Таблица 6.1, процент от оперативного времени.")
    if not setup:
        return
    if not mounting:
        missing("mounting", "Укажите способ установки для выбора базовой наладки.")
    if tools is None:
        missing("tool_count", "Укажите число инструментов, участвующих в наладке.")
    if mounting and tools and column:
        offer(
            column[allowed[mounting]],
            f"{reason} Установка {_MOUNTING[mounting]}, инструментов — {tools}. Только базовая наладка на партию.",
        )


def suggest(db, card, plan, data):
    step = next(s for s in plan["operations"] if s["id"] == data.operation_id)
    records = time_standards.catalogue(db, card["project_id"], step["kind"])
    conditions, derived, warnings = _conditions(plan, step, data.conditions)
    saved = step.get("timing") or {}
    use_saved = "occupied" not in data.model_fields_set and not saved.get("example")
    occupied = (
        {c["rule"]["category"] for c in saved.get("components", [])}
        if use_saved
        else set(data.occupied)
    )
    result = {
        "version": data.version,
        "equipment_version_id": data.equipment_version_id,
        "operation_id": data.operation_id,
        "kind": step["kind"],
        "basic_min": None,
        "basic_source": None,
        "conditions": conditions,
        "derived": derived,
        "suggestions": [],
        "missing": [],
        "warnings": warnings,
    }

    def missing(field, reason=None):
        result["missing"].append({"field": field, "reason": reason or _NEEDED[field]})

    def offer(standard, reason):
        result["suggestions"].append({"standard": standard, "quantity": 1, "reason": reason})

    if timing._archived_inputs(step):
        missing("basic", "Замените условные параметры операции и укажите фактические источники.")
        return result
    project = _latest(records, step["kind"])

    def from_project(category):
        rows = project[category]
        if len(rows) == 1:
            row = rows[0]
            scope = "для этого вида операции" if row["kind"] else "для всех операций"
            offer(
                row,
                f"Единственная норма проекта {scope}, версия {row['version']}. Проверьте применимость и повторы.",
            )
        elif rows:
            missing(
                category, "В справочнике несколько применимых записей. Выберите нужную вручную."
            )
        else:
            missing(category)

    if step.get("transition_basis"):
        if step.get("transition_time_min"):
            result.update(basic_min=step["transition_time_min"], basic_source="transitions")
        else:
            missing(
                "basic",
                "Заполните время всех переходов. Укрупнённая оценка не заменяет режимы обработки.",
            )
    elif calc := step.get("calculation"):
        result.update(basic_min=calc["time_min"], basic_source="calculation")
    elif "basic" not in occupied:
        from_project("basic")
    elif use_saved and saved.get("basic_min"):
        result.update(basic_min=saved["basic_min"], basic_source="saved")
    if "auxiliary" not in occupied:
        from_project("auxiliary")

    def family(total, first, second):
        if total in occupied:
            return False
        split = {first, second}
        if not occupied & split and project[total]:
            if project[first] or project[second]:
                missing(total, "Есть суммарные и раздельные нормативы. Выберите один способ учёта.")
            else:
                from_project(total)
            return False
        if occupied & split or project[first] or project[second]:
            for category in (first, second):
                if category not in occupied:
                    if category == "setup" and not project[category]:
                        return True
                    from_project(category)
            return False
        return True

    service = family("service_rest", "service", "rest")
    setup = family("setup_total", "setup", "finish")
    if not (service or setup):
        return result
    if step["kind"] not in _MEASURES:
        if service:
            missing("service_rest")
        if setup:
            if project["finish"]:
                missing("setup")
                if "finish" not in occupied:
                    from_project("finish")
            else:
                missing("setup" if "finish" in occupied else "setup_total")
        return result
    _book(step, records, service, setup, conditions, missing, offer)
    if setup and "finish" not in occupied:
        from_project("finish")
    return result
