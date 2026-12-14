"""Read-only screening of cutting tools in existing inventory snapshots."""

import re
from decimal import Decimal

from app import stock

BY_METHOD = {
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
_ALLOWED = {
    "turning": ("turning_tool", "drill", "reamer", "countersink"),
    "milling": ("mill", "drill", "reamer", "countersink", "tap", "turning_tool"),
    "threading": ("tap", "drill", "turning_tool", "countersink"),
    "drilling": ("drill", "reamer", "countersink", "tap"),
    "finishing": ("wheel",),
}
NAMES = {
    "drill": ("СВЕРЛО",),
    "mill": ("ФРЕЗА",),
    "turning_tool": ("РЕЗЕЦ",),
    "tap": ("МЕТЧИК",),
    "reamer": ("РАЗВЕРТКА",),
    "countersink": ("ЗЕНКЕР", "ЗЕНКОВКА"),
    "wheel": ("ШЛИФ КРУГ", "КРУГ ШЛИФОВАЛЬНЫЙ", "ШЛИФОВАЛЬНЫЙ КРУГ"),
}
_NAMES = {kind: re.compile(r"^(?:" + "|".join(names) + r")\b") for kind, names in NAMES.items()}
SIZED = {"drill", "mill", "reamer", "countersink", "wheel"}
# Search aliases never replace the original marking or identify a warehouse row.
_SEARCH = str.maketrans("АВЕКМНОРСТУХ−–—×Ø⌀Ф", "ABEKMHOPCTYX---XDDD")
_QUANTITY = re.compile(r"[1-9][0-9]{0,14}")
_SIZE = re.compile(r"[0-9]{1,5}(?:[.,][0-9]{1,5})?")
# A bare number or a number embedded in an article code is not a diameter.
# Capture the first explicitly labelled dimension, including D12х26х83.
_MARK = re.compile(r"(?<!\w)([ФØ⌀D])\s*=?\s*(?=[0-9])")
_DIAMETER = re.compile(
    r"([0-9]{1,5}(?:[.,][0-9]{1,5})?)"
    r"(?=$|\s|[;)]|[ХX×*L]\s*[0-9]|(?:ММ|MM)\b)"
    r"(?!\s*(?:[-−–—/+…±]|СМ\b|ДМ\b|CM\b|М\b|M\b|ДЮЙМ|IN\b|INCH|ДО\b))"
)


def allowed_kinds(operation_kind: str) -> tuple[str, ...]:
    return _ALLOWED.get(operation_kind, ())


def _diameter(label: str) -> str | None:
    values = set()
    for symbol in _MARK.finditer(label):
        prefix = label[: symbol.start()].rstrip()
        if prefix.endswith(("-", "–", "—", "−", "/", "…")) or re.search(
            r"\b(?:ХВОСТОВИК\w*|ПОСАДОЧН\w*|ОТВЕРСТИ\w*|АРТ\.?)$", prefix
        ):
            return None
        match = _DIAMETER.match(label, symbol.end())
        if not match:
            return None
        value = match[1]
        # D2349*7 and similar manufacturer codes are not dimensioned marks.
        if symbol[1] == "D" and len(re.split(r"[.,]", value)[0]) > 3:
            return None
        values.add(stock.number(value))
    if len(values) != 1 or "0" in values:
        return None
    return values.pop()


def _search_key(value: str) -> str:
    value = value.upper().replace("Ё", "Е").translate(_SEARCH)
    value = re.sub(r"(?<=\d)\s*[X*]\s*(?=\d)", "X", value)
    value = re.sub(r"\bD\s*=?\s*(?=\d)", "D", value)
    return re.sub(
        r"(?<=\d)[.,](\d+)",
        lambda m: ("." + m[1].rstrip("0")).rstrip("."),
        value,
    )


def _matches(label: str, number: int, query: str) -> bool:
    if m := re.fullmatch(r"(?:строка|№|#)\s*([0-9]+)", query.strip(), re.IGNORECASE):
        return m[1] == str(number)
    haystack = _search_key(label)
    for term in _search_key(query).split():
        if term == str(number):
            continue
        left = r"(?<![\d.])" if term[0].isdigit() else ""
        right = r"(?!\d|\.\d)" if term[-1].isdigit() else ""
        if not re.search(left + re.escape(term) + right, haystack):
            return False
    return True


def _tap(row, unit, quantity, marking):
    target = stock.marking(marking or "")
    if not target:
        return None
    # Legacy snapshot attributes are upper-cased. Do not equate an external
    # tolerance such as 6h on the original line with an internal 6H.
    if re.search(r"(?<!\w)\d{1,2}[ghн]\b", row["raw_name"]):
        return None
    classified = stock.classify(row, target, unit, quantity)
    if not classified or classified[0] == "excluded":
        return None
    bucket, details = classified
    if bucket == "clarify":
        notes = {
            "tolerance_class": f"Уточнить {target['tolerance_class']}. Поле допуска отсутствует в названии.",
            "pitch": "Уточнить шаг резьбы по паспорту метчика.",
            "whole_quantity": "Уточнить дробный остаток по складской строке.",
        }
        return {
            "diameter_mm": target["diameter"],
            "status": "clarify",
            "shortage": None,
            "notes": [notes[k] for k in details["missing"]],
        }
    return {
        "diameter_mm": target["diameter"],
        "status": "candidate" if details["quantity_check"] == "sufficient" else "shortage",
        "shortage": details["shortage"],
        "notes": details["notes"],
    }


def classify(
    row,
    tool_kind: str,
    unit: str,
    quantity: str,
    *,
    query: str = "",
    diameter_mm: str | None = None,
    marking: str | None = None,
) -> dict | None:
    """Classify a single row. Never combine quantities, substitute units or infer applicability."""
    if (
        unit not in ("pcs", "set")
        or row["unit"] != unit
        or not isinstance(quantity, str)
        or not _QUANTITY.fullmatch(quantity)
    ):
        return None
    label = row["raw_name"].strip().upper().replace("Ё", "Е")
    if tool_kind not in _NAMES or not _NAMES[tool_kind].match(" ".join(label.split())):
        return None
    if query and not _matches(label, row["row_number"], query):
        return None
    wanted = None
    if diameter_mm is not None:
        if not isinstance(diameter_mm, str) or not _SIZE.fullmatch(diameter_mm):
            return None
        wanted = stock.number(diameter_mm)
        if wanted == "0":
            return None
    if tool_kind == "tap":
        result = _tap(row, unit, quantity, marking)
        if result and wanted and result["diameter_mm"] != wanted:
            return None
        return result
    size = None
    notes = []
    missing = []
    if tool_kind in SIZED:
        spec = re.sub(r",\s*(ШТ|КОМПЛ)\.?$", "", label)
        size = _diameter(spec)
        if size:
            if wanted and size != wanted:
                return None
            notes.append("Диаметр указан в наименовании. Сверьте его с требованиями операции.")
        elif wanted:
            missing.append("Диаметр не указан однозначно. Сверьте его с паспортом инструмента.")
        else:
            notes.append("Отбор по виду инструмента. Проверьте рабочий диаметр.")
    elif diameter_mm is not None:
        return None
    else:
        notes.append("Проверьте назначение резца, сечение державки и геометрию режущей части.")
    available = Decimal(row["available"])
    if available != available.to_integral_value():
        missing.append("Уточните дробный остаток по складской строке.")
    shortage = max(0, int(quantity) - int(available))
    if not missing:
        notes.append("Проверьте совместимость со станком и материалом заготовки.")
    return {
        "diameter_mm": size,
        "status": "clarify" if missing else "shortage" if shortage else "candidate",
        "shortage": None if missing else str(shortage),
        "notes": missing or notes,
    }
