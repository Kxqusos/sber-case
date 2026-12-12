"""Read the demo warehouse export and classify metric taps without a model."""

import re
from contextlib import closing
from datetime import date
from decimal import Decimal
from io import BytesIO
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

SHEET = "Лист1"
MAX_BYTES = 25_000_000
MAX_ROWS = 100_000
UNITS = {"шт": "pcs", "компл": "set", "комплект": "set"}
TRANSLATE = str.maketrans("МХН×−–—", "MXHX---")
SIZE = r"[0-9]{1,5}(?:[.,][0-9]{1,5})?"
THREAD = rf"M\s*({SIZE})(?:\s*X\s*({SIZE}))?"
CLASS = r"([1-9][0-9]?[GH])"
MARKING = re.compile(rf"(?:[1-9][0-9]*\s*ОТВ\.?\s*)?{THREAD}[\s-]+{CLASS}")
# A steel grade such as Р6М5 is not a thread size. Never match M5 inside M52.
INSCRIPTION = re.compile(rf"(?<!\w){THREAD}(?!\w|[.,][0-9])")
TOLERANCE = re.compile(rf"(?<!\w){CLASS}(?!\w)")


class InvalidInventory(ValueError):
    """Report a validation reason only, never inventory contents or file paths."""


def normalize(value: str) -> str:
    return " ".join(value.upper().translate(TRANSLATE).split())


def number(value: str) -> str:
    return format(Decimal(value.replace(",", ".")).normalize(), "f")


def marking(value: str) -> dict[str, str] | None:
    if re.search(r"\d[ghн]\s*$", value):
        return None
    match = MARKING.fullmatch(normalize(value))
    if not match:
        return None
    size, pitch, tolerance = match.groups()
    if not Decimal(size.replace(",", ".")) or (pitch and not Decimal(pitch.replace(",", "."))):
        return None
    attrs = {"diameter": number(size), "tolerance_class": tolerance}
    if pitch:
        attrs["pitch"] = number(pitch)
    return attrs


def attributes(raw: str) -> dict[str, str]:
    if not re.match(r"^\s*МЕТЧИК\b", raw, re.IGNORECASE):
        return {}
    name = normalize(raw)
    threads = INSCRIPTION.findall(name)
    if not threads:
        return {}
    size, pitch = threads[0]
    attrs = {"kind": "tap", "diameter": number(size)}
    if pitch:
        attrs["pitch"] = number(pitch)
    classes = set(TOLERANCE.findall(name))
    if len(threads) > 1 or len(classes) > 1:
        attrs["ambiguous"] = "true"
    elif classes:
        attrs["tolerance_class"] = classes.pop()
    if "бесстружечн" in raw.casefold():
        attrs["type"] = "forming"
    return attrs


def parse_inventory(data: bytes, as_of: date) -> list[dict]:
    """Accept only the two-column Warehouse №1 profile. Abort on any malformed row."""
    if len(data) > MAX_BYTES or not data.startswith(b"PK\x03\x04"):
        raise InvalidInventory("Нужен файл XLSX до 25 МБ.")
    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > 1024 or sum(f.file_size for f in members) > 100_000_000:
                raise InvalidInventory("Превышен лимит распакованного файла.")
            if any(f.filename.lower().endswith("vbaproject.bin") for f in members):
                raise InvalidInventory("Файлы с макросами недопустимы.")
        with closing(load_workbook(BytesIO(data), read_only=True, keep_links=False)) as book:
            if SHEET not in book.sheetnames:
                raise InvalidInventory("Отсутствует лист «Лист1».")
            sheet = book[SHEET]
            if sheet.max_column not in (2, None):
                raise InvalidInventory("Для снимка склада требуются два столбца A и B.")
            sheet.reset_dimensions()
            return _read_rows(sheet.iter_rows(max_col=2), as_of)
    except InvalidInventory:
        raise
    except (
        OSError,
        EOFError,
        BadZipFile,
        InvalidFileException,
        DefusedXmlException,
        ParseError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        ArithmeticError,
        RuntimeError,
    ):
        # XML parsers can include cell contents and paths in exception messages.
        raise InvalidInventory("Ошибка чтения XLSX. Проверьте структуру и формат файла.") from None


def _read_rows(rows, as_of):
    result = []
    footer = False
    for index, (a, b) in enumerate(rows, start=1):
        if index > MAX_ROWS + 20:
            raise InvalidInventory("Превышен лимит строк.")
        if a.data_type in ("e", "f") or b.data_type in ("e", "f"):
            raise InvalidInventory(f"Ошибка или формула в строке {index}.")
        name, amount = a.value, b.value
        if index == 2 and (
            not isinstance(name, str) or name.split()[-1:] != [as_of.strftime("%d.%m.%Y")]
        ):
            raise InvalidInventory("Дата снимка отличается от даты в строке 2.")
        if index == 7 and (name, amount) != (
            "Номенклатура, Базовая единица измерения",
            "Конечный остаток",
        ):
            raise InvalidInventory("Неверные заголовки в строке 7.")
        if index == 9 and not re.fullmatch(r"Склад инструмента №\s*1", str(name).strip()):
            raise InvalidInventory("Ожидался склад инструмента №1 в строке 9.")
        if index < 10 or (name is None and amount is None):
            continue
        if footer:
            raise InvalidInventory(f"Данные после итога в строке {index}.")
        if name == "Итог":
            footer = True
            continue
        if not isinstance(name, str) or not name.strip() or len(name) > 4000:
            raise InvalidInventory(f"Некорректное наименование в строке {index}.")
        label, _, unit = name.rpartition(",")
        unit = unit.strip().lower().rstrip(".")
        if not label.strip() or not unit or len(unit) > 24:
            raise InvalidInventory(f"Проверьте единицу измерения в строке {index}.")
        if type(amount) not in (int, float) or not 0 <= amount < 10**15:
            raise InvalidInventory(f"Проверьте остаток в строке {index}.")
        if len(result) >= MAX_ROWS:
            raise InvalidInventory("Превышен лимит строк.")
        result.append(
            {
                "row_number": index,
                "raw_name": name,
                "normalized": normalize(name),
                "unit": UNITS.get(unit, unit),
                "available": number(str(amount)),
                "attributes": attributes(label),
            }
        )
    if not result or not footer:
        raise InvalidInventory("Нет строк номенклатуры или итоговой строки.")
    return result


def classify(row, target: dict, unit: str, quantity: str | None):
    """Return one bucket and its extra fields, or skip a row unrelated to this size."""
    attrs = row["attributes"]
    if attrs.get("kind") != "tap" or not attrs["diameter"].startswith(target["diameter"]):
        return None
    if attrs["diameter"] != target["diameter"]:
        return "excluded", {"reason": "different_size"}
    if row["unit"] != unit:
        return "excluded", {"reason": "different_unit"}
    if attrs.get("ambiguous"):
        return "excluded", {"reason": "ambiguous_marking"}
    if "pitch" in target and "pitch" in attrs and target["pitch"] != attrs["pitch"]:
        return "excluded", {"reason": "different_pitch"}
    if attrs.get("tolerance_class", target["tolerance_class"]) != target["tolerance_class"]:
        return "excluded", {"reason": "different_tolerance"}
    missing = [key for key in ("tolerance_class", "pitch") if key in target and key not in attrs]
    available = Decimal(row["available"])
    if available != available.to_integral_value():
        missing.append("whole_quantity")
    if missing:
        return "clarify", {"missing": missing}
    notes = []
    if attrs.get("type") == "forming":
        notes.append("Бесстружечный метчик. Проверьте применимость типа инструмента.")
    if "pitch" not in target and "pitch" in attrs:
        notes.append(f"Шаг {attrs['pitch'].replace('.', ',')} мм. Сверьте с чертежом.")
    shortage = max(0, int(quantity) - int(available)) if quantity else None
    if not notes:
        notes.append(
            "Размер и поле допуска указаны в наименовании. Применимость проверяет технолог."
        )
    return "matches", {
        "shortage": None if shortage is None else str(shortage),
        "quantity_check": "not_checked"
        if shortage is None
        else "shortage"
        if shortage
        else "sufficient",
        "notes": notes,
    }
