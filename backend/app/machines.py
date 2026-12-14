"""Screen individual register rows. No scheduling, reservation or process approval."""

import re
from collections import defaultdict
from decimal import Decimal

_KINDS = {
    "turning": re.compile(r"\b(?:токарн|ток\.\s*станок)"),
    "milling": re.compile(r"\bфрезерн"),
    "drilling": re.compile(r"\b(?:сверлильн|радиально-сверлильн|вертикально-сверлильн)"),
    "threading": re.compile(r"\b(?:резьбо[ -]?нарезн|нарезани[ея] резьб)"),
    "finishing": re.compile(r"\b(?:кругло|внутри|плоско|бесцентрово)?шлифовальн"),
}
_NUMBER = r"(?:[0-9]{1,3}(?: [0-9]{3}){1,3}|[0-9]{1,12})(?:[.,][0-9]{1,6})?"
_MAX = r"\b(?:макс[.,]?|максимальная|наибольшая)\s*"
_LENGTH = re.compile(
    rf"{_MAX}(?:обрабатываемая длина|длина (?:обработки|точения))\s*[:–—-]?\s*({_NUMBER})\s*мм\b"
    rf"|{_MAX}длина точения,\s*мм\s+({_NUMBER})(?![\w/]|[.,][0-9]|\s+[0-9])"
    rf"|(?:наибольшая обрабатываемая деталь|макс\. габариты обрабатываемой детали)"
    rf"[^|]{{0,95}}?\bдлиной до\s+({_NUMBER})\s*мм\b"
)
_DIAMETER = re.compile(
    rf"\b(?:макс[.,]?|максимальный|наибольший)\s*(?:диаметр|ø) обработки\s*[:–—-]?\s*"
    rf"(?:ø?\s*({_NUMBER})\s*мм\b|ø\s*({_NUMBER})(?=\s+{_MAX}длина обработки\s*[:–—-]?\s*{_NUMBER}\s*мм\b))"
)


def _label(value):
    cleaned = " ".join((value or "").split())
    return cleaned if cleaned not in ("", "-", "–", "—") else None


def _limit(pattern, text, indexed=None):
    """Keep only unambiguous positive measurements. Never borrow another column's units."""
    numbers = {v for match in pattern.findall(text) for v in match if v}
    if indexed:
        numbers.add(indexed)
    if not numbers or not all(re.fullmatch(_NUMBER, v) for v in numbers):
        return None
    values = {Decimal(v.replace(" ", "").replace(",", ".")) for v in numbers}
    if len(values) == 1 and (value := values.pop()) > 0:
        return format(value.normalize(), "f")
    return None


def _read(row):
    meta = row["metadata"]
    text = " ".join(row["text"].casefold().split())
    return {
        "evidence_id": row["evidence_id"],
        "page": row["page"],
        "table": _label(meta.get("table")),
        "row_number": _label(meta.get("row_number")),
        "machine": _label(meta.get("machine")) or "Оборудование",
        "model": _label(meta.get("model")),
        "spec": row["text"],
        "max_length_mm": _limit(_LENGTH, text, _label(meta.get("max_length_mm"))),
        "diameter_mm": _limit(_DIAMETER, text),
    }


def _groups(rows):
    """Check all rows before filtering by operation, including differently named duplicates."""
    grouped = defaultdict(list)
    for row in rows:
        if row["kind"] != "equipment_row":
            continue
        item = _read(row)
        key = (row["document_version_id"], item["table"], (item["model"] or "").casefold())
        if not all(key):
            key = (row["evidence_id"],)
        grouped[key].append((item, row["metadata"].get("conflict") == "true"))
    for group in grouped.values():
        items = [item for item, _ in group]
        conflict = any(flag for _, flag in group) or any(
            len({item[k] for item in items if item[k]}) > 1
            for k in ("max_length_mm", "diameter_mm")
        )
        yield items, conflict


def _matches(item, operation):
    machine = item["machine"].casefold()
    if operation == "drilling" and re.search(r"заточн|для заточки", machine):
        return False
    if operation == "milling" and re.search(r"заточн|шлице|зубо|центровальн", machine):
        return False
    return _KINDS[operation].search(machine) is not None


def _screen(item, operation, length_mm):
    if not item["model"]:
        return "unknown", "В строке не распознана модель. Уточните её по оригиналу."
    if operation == "finishing":
        return "candidate", "Проверьте вид шлифования, размер круга и пределы станка по паспорту."
    if operation == "milling":
        return (
            "candidate",
            "В названии указано фрезерование. Сверьте габариты заготовки и оснастку.",
        )
    if operation == "threading":
        return "candidate", "В названии указано нарезание резьбы. Уточните диапазон и инструмент."
    if operation == "drilling":
        return (
            "candidate",
            "В названии указано сверление. Проверьте диапазон диаметров, глубину и оснастку.",
        )
    limit = item["max_length_mm"]
    if not limit:
        return "unknown", "В строке нет однозначного предела длины в миллиметрах. Сверьте паспорт."
    if length_mm is None or not length_mm.is_finite() or length_mm <= 0:
        return "unknown", "Для предварительного сравнения подтвердите габаритную длину детали."
    exceeds = length_mm > Decimal(limit)
    relation = "превышает" if exceeds else "не превышает"
    length = format(length_mm, "f").replace(".", ",")
    reason = (
        f"Длина детали ({length} мм) {relation} указанный предел ({limit.replace('.', ',')} мм). "
        "Уточните длину обработки, размеры заготовки и способ закрепления."
    )
    return "exceeds" if exceeds else "candidate", reason


def _order(item):
    number = item["row_number"] or ""
    return (
        item["page"],
        len(number),
        number,
        item["evidence_id"],
    )


def _conflicts(items):
    reason = "Для одной модели указаны разные ограничения. Уточните параметры конкретного станка по паспорту."
    return [dict(item, status="conflict", reason=reason) for item in sorted(items, key=_order)]


def equipment_conflicts(rows) -> list[dict]:
    """Preserve every physical row, even when the equipment name is missing."""
    groups = [_conflicts(items) for items, conflict in _groups(rows) if conflict]
    return [item for group in sorted(groups, key=lambda group: _order(group[0])) for item in group]


def _review_conflict(group, operation, length_mm):
    """Keep the original disagreement and independently assess each physical record."""
    for item in group:
        if not _matches(item, operation):
            status, reason = "incompatible", "Назначение станка не соответствует операции."
        else:
            status, reason = _screen(item, operation, length_mm)
        item["eligibility"] = status
        if status in {"candidate", "unknown"} and item["model"]:
            reason += " Пределы для этой модели различаются. Для выбора укажите основание по паспорту станка."
        item["reason"] = reason
    eligible = [r for r in group if r["eligibility"] == "candidate"]
    if len(group) > 1 and len(eligible) == 1 and all(r["eligibility"] != "unknown" for r in group):
        (only,) = eligible
        only["recommended"] = True
        only["reason"] = "Из спорных строк модели только эта проходит отбор. " + only["reason"]


def _recommend(matches, operation):
    """Do not resolve equal fits by table order, document ID or stock quantity."""
    candidates = [m for m in matches if m["status"] == "candidate"]
    if not candidates:
        return
    reason = "Единственная подходящая строка без расхождений."
    if len(candidates) > 1 and operation == "turning":
        limit = min(Decimal(m["max_length_mm"]) for m in candidates)
        candidates = [m for m in candidates if Decimal(m["max_length_mm"]) == limit]
        reason = "Наименьший достаточный предел длины среди строк без расхождений."
    elif len(candidates) > 1 and operation == "milling":
        candidates = [m for m in candidates if not _matches(m, "turning")]
        reason = "Единственная профильная фрезерная строка без расхождений."
    if len(candidates) == 1:
        (best,) = candidates
        best["recommended"] = True
        best["reason"] = f"{reason} {best['reason']}"


def match_machines(
    rows, operation, length_mm: Decimal | None = None, *, for_plan=False
) -> list[dict]:
    """A candidate is a document match only. The engineer still has to verify the setup."""
    if operation == "casting":
        matches = []
        for row in rows:
            if row["kind"] == "equipment_paragraph" and "min_casting_kg" in row["metadata"]:
                matches.append(
                    dict(
                        _read(row),
                        machine="Литейный участок",
                        status="unknown",
                        reason="Нужна масса отливки до обработки. Массы готовой детали недостаточно.",
                    )
                )
        return sorted(matches, key=_order)
    if operation not in _KINDS:
        return []
    conflicts = []
    matches = []
    for items, conflict in _groups(rows):
        relevant = [item for item in items if _matches(item, operation)]
        if conflict:
            if relevant:
                group = _conflicts(items)
                if for_plan:
                    _review_conflict(group, operation, length_mm)
                conflicts.append(group)
            continue
        for item in relevant:
            status, reason = _screen(item, operation, length_mm)
            matches.append(dict(item, status=status, reason=reason))
    priority = {"candidate": 0, "exceeds": 1, "unknown": 2}

    # Only for turning is a known axial length useful for ranking. For milling,
    # prefer an explicit milling centre over a combined turning/milling entry.
    def rank(item):
        if operation == "turning":
            secondary = not item["max_length_mm"]
        else:
            secondary = _matches(item, "turning")
        return priority[item["status"]], secondary, _order(item)

    if for_plan:
        _recommend(matches, operation)
    matches.sort(key=rank)
    conflicts.sort(key=lambda group: _order(group[0]))
    return [item for group in conflicts for item in group] + matches
