"""Evidence-bound suggestions and equipment screening for editable process plans."""

import re
from decimal import Decimal
from typing import Literal

from app import annotations, stock
from app.machines import match_machines

PROFILE = "route-study-6"
OperationKind = Literal[
    "preparation",
    "turning",
    "milling",
    "drilling",
    "threading",
    "casting",
    "finishing",
    "inspection",
]
LABELS = {
    "material": "Материал",
    "mass": "Масса детали",
    "length": "Длина",
    "diameter": "Размер ØД",
    "shaft_end": "Конец вала",
    "thread": "Резьба",
    "nitriding": "Азотирование",
    "coating": "Покрытие Л",
    "casting_accuracy": "Точность отливки",
    "contact_patch": "Пятно контакта",
    "prohibited_defects": "Запреты",
    "allowed_defects": "Условия для остальных поверхностей",
}
UNITS = {"mm": "мм", "kg": "кг", "%": "%"}
GENERIC_LABELS = {"diameter": "Диаметр с полем допуска", "coating": "Покрытие"}


def _generic_feature(key, reading):
    """Without a part profile, use only explicit, interpretable marks with references."""
    links = reading.get("evidence_ids")
    if not links:
        return False
    value = (reading.get("value") or "").strip()
    if key == "thread":
        return bool(stock.marking(value)) if value else len(links) > 1
    if not value:
        return False
    if key == "diameter":
        return annotations.has_fit(value.lstrip("Ø⌀"))
    if key == "material":
        return bool(re.fullmatch(r"(?=.*\d)[\w-]{1,80}", value))
    if key in {"mass", "contact_patch"}:
        return (
            reading.get("unit") == ("kg" if key == "mass" else "%")
            and bool(re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]+)?", value))
            and Decimal(value) > 0
            and (key != "contact_patch" or Decimal(value) <= 100)
        )
    if key == "coating":
        return not re.search(
            r"\b(?:нет|без покрытия|не наносить|не требуется)\b|^[-–—]$", value, re.IGNORECASE
        )
    if key in {"casting_accuracy", "nitriding", "prohibited_defects", "allowed_defects"}:
        return annotations._clause_type(value) == key
    # A name, a length or an unsupported end type alone cannot indicate a process.
    return False


def _display(key, reading):
    if groups := reading.get("thread_groups"):
        return ", ".join(g["value"] or "без маркировки" for g in groups)
    raw = reading.get("value")
    if not raw:
        return "нужна сверка"
    if key not in {"length", "mass", "contact_patch"}:
        return raw
    unit = UNITS.get(reading.get("unit"), "")
    value = f"{raw} {unit}".strip()
    for side, label in (("upper", "верхнее"), ("lower", "нижнее")):
        deviation = reading.get(side)
        if deviation is not None:
            signed = ("+" if Decimal(deviation) > 0 else "") + deviation
            value += f", {label} отклонение {signed} {unit}"
    return value.replace(".", ",").replace("-", "−")


def machine_options(operation, fields, rows):
    """Use the same criteria on screen and when checking an engineer's selection."""
    length = fields.get("length")
    size = None
    if (
        operation == "turning"
        and length
        and (length["confirmed"] or length.get("preview"))
        and length.get("unit") == "mm"
        and length.get("value")
    ):
        size = Decimal(length["value"])
    machines = match_machines(rows, operation, size, for_plan=True)
    if size is not None and not length["confirmed"]:
        for item in machines:
            if item.get("eligibility", item["status"]) in {"candidate", "exceeds"}:
                item["reason"] = "По распознанному размеру. " + item["reason"]
    return machines


def thread_text(ambiguous):
    if ambiguous:
        return {
            "title": "Проверка резьбовых отверстий",
            "surface": "Выноски резьбы",
            "description": "В «Сверке» проверьте размер, шаг и поле допуска у каждой выноски.",
        }
    return {
        "title": "Обработка резьбы",
        "surface": "Отверстия по выноске",
        "description": "Сопоставить маркировку с инструментом. Количество метчиков задаётся отдельно от числа отверстий.",
    }


def build_operations(kind, fields, rows):
    """Emit only steps with a local source. Preserve separate checks for exceptions."""
    operations = []
    if kind not in {"shaft", "housing", "unknown"}:
        return operations
    generic = kind == "unknown"
    if generic:
        fields = {k: v for k, v in fields.items() if _generic_feature(k, v)}

    def add(operation, title, surface, description, keys, needs=(), *, screen=True):
        present = [k for k in keys if k in fields]
        if not present:
            return
        reasons = []
        ids = {}
        questions = list(needs)
        for key in present:
            reading = fields[key]
            ids.update(dict.fromkeys(reading["evidence_ids"]))
            scope = reading.get("scope")
            suffix = f" ({scope})" if scope and key != "contact_patch" else ""
            label = GENERIC_LABELS.get(key, LABELS[key]) if generic else LABELS[key]
            reasons.append(f"{label} — {_display(key, reading)}{suffix}")
        machines = machine_options(operation, fields, rows) if screen else []
        if (
            rows
            and screen
            and not machines
            and operation in {"milling", "turning", "threading", "casting"}
        ):
            questions.append(
                "В ведомости нет однозначной записи по этому виду работ. Уточнить оснащение участка."
            )
        operations.append(
            {
                # The rule and its primary field are stable across renumbering.
                "id": f"auto-{operation}-{keys[0].replace('_', '-')}",
                "origin": "automatic",
                "machine": None,
                "tools": [],
                "number": f"{5 * (len(operations) + 1):03d}",
                "kind": operation,
                "title": title,
                "surface": surface,
                "description": description,
                "reason": " · ".join(reasons),
                "evidence_ids": list(ids),
                "needs": questions,
                "machines": machines,
            }
        )

    if (kind == "housing" or generic) and fields.get("casting_accuracy", {}).get("value"):
        add(
            "casting",
            "Подбор отливки",
            "Заготовка" if generic else "Заготовка корпуса",
            "Сверить материал и точность отливки с возможностями литейного участка.",
            ("material", "casting_accuracy", "mass"),
            (
                "Запросить массу отливки до обработки и припуски. Масса детали для отбора не применяется.",
            ),
        )
    else:
        add(
            "preparation",
            "Подготовка заготовки",
            "Заготовка",
            "Сопоставить материал и габариты с заготовкой. Заменители согласовать отдельно.",
            ("material", "mass", "length"),
            ("Уточнить вид заготовки, исходные размеры и припуски.",),
        )
    if kind == "shaft":
        if any(fields.get(k, {}).get("value") for k in ("length", "diameter", "shaft_end")):
            needs = ["Уточнить длину обработки, наибольший диаметр заготовки, базы и закрепление."]
            if not fields.get("length", {}).get("value"):
                needs.append(
                    "Уточнить длину по выбранному рисунку. Размер другого исполнения не переносится."
                )
            add(
                "turning",
                "Токарная обработка",
                "Торцы и наружные поверхности вала",
                "Рассмотреть точение. Размер отдельной ступени не определяет максимальный диаметр заготовки.",
                ("length", "diameter", "shaft_end"),
                needs,
            )
        end = fields.get("shaft_end", {}).get("value")
        if end and end.casefold().strip() == "шлицевой":
            add(
                "milling",
                "Обработка шлицев",
                "Шлицевой конец вала",
                "Согласовать способ формирования шлицев и контроль профиля.",
                ("shaft_end",),
                ("Уточнить профиль, способ обработки и специальную оснастку.",),
                screen=False,
            )
    elif generic and fields.get("diameter"):
        add(
            "turning",
            "Выбор способа обработки диаметра",
            "Поверхность по размерной надписи",
            "Проверить, к какой поверхности относится диаметр. Рассмотреть точение или растачивание после сверки вида.",
            ("diameter",),
            ("Уточнить геометрию, базирование и требуемую точность до выбора станка.",),
            screen=False,
        )
    elif kind == "housing" and any(
        fields.get(k, {}).get("value") for k in ("prohibited_defects", "allowed_defects")
    ):
        add(
            "milling",
            "Обработка поверхностей корпуса",
            "Обрабатываемые поверхности",
            "Рассмотреть фрезерование доступных плоскостей. В чертеже заданы условия контроля дефектов.",
            ("prohibited_defects", "allowed_defects"),
            ("Уточнить наличие плоских участков, базы, габариты и доступ инструмента.",),
        )
    if thread := fields.get("thread"):
        groups = thread.get("thread_groups")
        ambiguous = not groups and (not thread.get("value") or len(thread["evidence_ids"]) != 1)
        add(
            "threading",
            **(
                thread_text(ambiguous)
                if not groups
                else {
                    "title": "Обработка резьбы",
                    "surface": f"Группы отверстий · {len(groups)}",
                    "description": "Сверьте каждую выноску. В разделе «Переходы из чертежа» добавьте нужные группы и подберите инструмент по переходам.",
                }
            ),
            keys=("thread",),
            needs=("Проверить шаг, тип отверстия и применимость инструмента к материалу.",),
            screen=not ambiguous,
        )
    if fields.get("nitriding", {}).get("value"):
        add(
            "finishing",
            "Проверка азотирования",
            "Участки из технических требований",
            "Разделить указанные поверхности и исключения. Проверить требования к упрочнению.",
            ("nitriding",),
            ("Согласовать последовательность обработки и способ контроля.",),
            screen=False,
        )
    coating = fields.get("coating", {}).get("value")
    if coating and coating.casefold().strip() not in {"нет", "без покрытия", "-", "—", "–"}:
        add(
            "finishing",
            "Проверка покрытия" if generic else "Покрытие поверхности Л",
            "Участок по обозначению покрытия" if generic else "Поверхность Л",
            "Сверить обозначение покрытия и границы участка с чертежом."
            if generic
            else "Сверить обозначение покрытия со строкой выбранного исполнения.",
            ("coating",),
            ("Уточнить подготовку поверхности и положение операции в маршруте.",),
            screen=False,
        )
    if kind == "housing" or generic:
        for key, title, surface in (
            ("prohibited_defects", "Контроль запрещённых дефектов", "Зоны с запретом дефектов"),
            (
                "allowed_defects",
                "Контроль допустимых дефектов",
                "Остальные обрабатываемые поверхности",
            ),
        ):
            add(
                "inspection",
                title,
                surface,
                "Сверить границы участков и условия приёмки по соответствующему пункту.",
                (key,),
                ("Подтвердить границы действия требования на чертеже.",),
            )
    if kind == "shaft" or generic:
        add(
            "inspection",
            "Контроль прилегания",
            fields.get("contact_patch", {}).get("scope") or "Поверхности по пункту требования",
            "Проверить требуемое пятно контакта и область действия пункта чертежа.",
            ("contact_patch",),
            ("Уточнить метод контроля и набор проверяемых поверхностей.",),
        )
    return operations
