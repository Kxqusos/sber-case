"""Translate current operation and transition inputs into provisional stock requirements."""

import re
from collections import defaultdict
from dataclasses import dataclass

from app import cutting, stock


@dataclass(frozen=True)
class Need:
    operation_id: str
    transition_id: str | None
    kind: str | None
    diameter_mm: str | None
    reason: str
    status: str | None = None
    query: str = ""
    marking: str | None = None
    fit: str | None = None
    entered: bool = False
    drawing_evidence_id: str | None = None

    @property
    def can_set_diameter(self):
        return (
            self.status is None
            and self.kind in cutting.SIZED
            and (self.entered or self.diameter_mm is None)
        )

    @property
    def searchable(self):
        return (
            self.status is None
            and self.kind
            and (self.kind not in cutting.SIZED or self.diameter_mm is not None)
        )


_DEFAULT = {"turning": "turning_tool", "drilling": "drill", "milling": "mill", "threading": "tap"}
_NAMES = {
    "drill": "Сверло",
    "mill": "Фреза",
    "turning_tool": "Резец",
    "tap": "Метчик",
    "reamer": "Развёртка",
    "countersink": "Зенкер или зенковка",
    "wheel": "Круг шлифовальный",
}
_TOOL = {
    "drill": r"св[её]рл(?:о|ом|а|у)",
    "mill": r"фрез(?:а|ой|у|ы)",
    "reamer": r"разв[её]ртк(?:а|ой|у|и)",
    "countersink": r"зенк(?:ер(?:ом|а)?|овк(?:а|ой|у|и))",
    "wheel": r"круг(?:ом|а)?",
}
_EXTERNAL = re.compile(
    r"\bнаружн\w*\s+резьб|\bвнешн\w*\s+резьб|\bрезьб\w*\s+наружн|\bрезцом", re.IGNORECASE
)
_THREAD = re.compile(
    rf"(?<!\w)[MМmм]\s*({stock.SIZE})(?:\s*[xхXХ×]\s*({stock.SIZE}))?"
    r"(?:[\s−–—-]+([1-9][0-9]?[gGhHнН]))?(?!\w|[.,]\d)"
)
_DIAMETER = re.compile(
    rf"(?:[Ø⌀ФD]|\bдиаметр(?:ом|а)?)\s*=?\s*({stock.SIZE})"
    r"(?:[A-Za-zА-Яа-я]\d{1,2})?(?!\w|[.,]\d|\s*[-–—…÷/]|\s*(?:см|дм|м|cm|m|in)\b)",
    re.IGNORECASE,
)
_TOOL_CHOICE = {
    "reamer": r"\b(?:развернуть|разв[её]ртыв\w*|разв[её]ртка)\b",
    "countersink": r"\bзенк(?:овать|еровать|овка|ерование|ование)\b",
    "drill": r"\b(?:про)?сверл(?:ить|ение|ом|о)\b",
    "wheel": r"\bшлиф\w*",
    "tap": r"\bметчик\w*",
}


_PROHIBITED = re.compile(
    r"\b(?:не\s+(?:применя\w*|использ\w*|допуск\w*|устанавлив\w*|сверл\w*|назнач\w*|обрабатыв\w*)|запрещ\w*|нельзя|исключить)\b",
    re.IGNORECASE,
)
_FIT = re.compile(r"(?:[Ø⌀Фф]\s*\d+(?:[.,]\d+)?\s*|(?<!\w))([A-HJKMNP-ZhгнН][0-9]{1,2})\b")


def reamer_fits(label):
    """Retain case. The Cyrillic Н in stock records denotes Latin H."""
    return {f.replace("Н", "H").replace("н", "h") for f in _FIT.findall(label)}


def _operation_kind(step, text):
    allowed = cutting.allowed_kinds(step["kind"])
    if step["kind"] == "threading" and (_EXTERNAL.search(text) or re.search(r"\d[ghн]\b", text)):
        return "turning_tool"
    # A specific operation title may narrow its class, never expand it.
    title = step.get("title", "")
    for kind, pattern in _TOOL_CHOICE.items():
        choice = re.search(pattern, title, re.IGNORECASE)
        if (
            kind in allowed
            and choice
            and not re.search(
                r"\b(?:под|для|перед|без|не)\s*$", title[: choice.start()], re.IGNORECASE
            )
        ):
            return kind
    return _DEFAULT.get(step["kind"])


def _single_tap(step, move, surface, text, thread, marks):
    """Do not borrow the passport's confirmed thread for another hole or execution."""
    if not thread or not thread.get("confirmed") or len(thread.get("evidence_ids", [])) != 1:
        return None
    mark = thread.get("value") or ""
    wanted = stock.marking(mark)
    if not wanted or _EXTERNAL.search(text):
        return None
    source = thread["evidence_ids"][0]
    linked = surface.get("evidence_id")
    if surface and surface["kind"] != "inner":
        return None
    if linked and source != linked:
        # The field reading and surface extractor create distinct evidence records.
        # Bridge them only on a unique complete designation in this operation.
        matches = [
            mark["evidence_id"]
            for mark in marks
            if mark["kind"] == "tap"
            and stock.number(mark["nominal_mm"]) == wanted["diameter"]
            and stock.normalize(mark.get("fit") or "") == wanted["tolerance_class"]
            and (stock.number(mark["pitch_mm"]) if mark.get("pitch_mm") else None)
            == wanted.get("pitch")
        ]
        if matches != [linked]:
            return None
    match = linked == source or (not move and source in step.get("evidence_ids", []))
    return mark if _fits_thread(wanted, move, surface, text, match) else None


def _fits_thread(wanted, move, surface, text, anchored):
    """Without an explicit link, require a complete matching inscription in the step."""
    mode = move.get("mode") or {}
    for value in (surface.get("nominal_mm"), mode.get("diameter_mm")):
        if value and stock.number(value) != wanted["diameter"]:
            return False
    if mode.get("pitch_mm") and stock.number(mode["pitch_mm"]) != wanted.get("pitch"):
        return False
    for diameter, pitch, fit in _THREAD.findall(text):
        if stock.number(diameter) != wanted["diameter"]:
            return False
        if pitch and stock.number(pitch) != wanted.get("pitch"):
            return False
        if fit:
            if fit[-1].islower() or stock.normalize(fit) != wanted["tolerance_class"]:
                return False
            if bool(pitch) == bool(wanted.get("pitch")):
                anchored = True
    return anchored


def allows_tap(step, value):
    """A manual operation may cover several groups but cannot contradict all of them."""
    text = " ".join(step.get(key, "") for key in ("title", "surface", "description"))
    labels = [match[0] for match in _THREAD.finditer(text)]
    if not labels:
        return True
    wanted = stock.marking(value)
    return any(_fits_thread(wanted, {}, {}, label, True) for label in labels)


def tap_requirement(step, move, surface, thread, marks):
    """Keep distinct physical groups even if some have equal metric designations."""
    op, tid = step["id"], move.get("id")
    text = (
        f"{move['title']} {surface.get('name', '')}"
        if move
        else " ".join(step.get(key, "") for key in ("title", "surface", "description"))
    )
    thread = thread or {}

    def clarify(reason):
        return Need(op, tid, "tap", None, reason, "clarify")

    if "thread_groups" not in thread:
        value = _single_tap(step, move, surface, text, thread, marks)
        if not value:
            return clarify("Подтвердите одну выноску резьбы для этого шага.")
        anchor = thread["evidence_ids"][0]
        reason = f"По выноске {value}."
    else:
        if (surface and surface["kind"] != "inner") or _EXTERNAL.search(text):
            return clarify("Метчик применим только для внутренней резьбы.")
        linked = surface.get("evidence_id")
        # A transition with its own surface must never borrow a neighbouring group's
        # mark, even if the texts match. Unlinked transitions need unique evidence.
        refs = set() if move else set(step.get("evidence_ids", []))
        if linked:
            refs = {linked}
        groups = list(enumerate(thread["thread_groups"], 1))
        if refs:
            groups = [
                (index, group)
                for index, group in groups
                if group["evidence_id"] in refs or group.get("surface_evidence_id") in refs
            ]
        if linked and len(groups) != 1:
            return clarify("Проверьте связь поверхности с выноской резьбы этого перехода.")
        matched = []
        for index, group in groups:
            wanted = stock.marking(group.get("value") or "")
            # Unconfirmed duplicates also take part in the ambiguity check.
            if wanted and _fits_thread(
                wanted, move, surface, text, bool(refs) and len(groups) == 1
            ):
                matched.append((index, group))
        if len(matched) != 1:
            return clarify("Укажите группу резьбы для этого шага и сверьте её обозначение.")
        index, group = matched[0]
        anchor, value = group["evidence_id"], group["value"]
        if not group["confirmed"]:
            return clarify(f"Подтвердите группу {index} ({value}) на вкладке «Сверка».")
        reason = f"Группа {index}, резьба {value}."
    return Need(
        op,
        tid,
        "tap",
        None,
        reason,
        query=f"Метчик {value}",
        marking=value,
        drawing_evidence_id=anchor,
    )


def _size(kind, text, mode, surface, methods, marks):
    """A tool diameter comes from a cutting mode, an explicit tool or a simple hole."""
    requested = mode.get("diameter_mm")
    sizes = list(_DIAMETER.finditer(text))
    values = {stock.number(m[1]) for m in sizes}
    denied = re.search(r"\b(?:не|нельзя|запре\w*|исключить)\b", text, re.IGNORECASE)
    explicit = {
        stock.number(m[1])
        for m in sizes
        if re.search(rf"\b{_TOOL[kind]}\s*$", text[: m.start()], re.IGNORECASE)
    }
    if requested:
        size = stock.number(requested)
        if explicit and explicit != {size}:
            return None, "Диаметр инструмента в тексте и режиме различается.", "clarify"
        return size, "По диаметру в режиме обработки.", None

    unsure = None, "Уточните рабочий диаметр инструмента.", None
    if denied or len(explicit) > 1:
        return unsure
    if len(explicit) == 1 and len(values) == 1:
        return explicit.pop(), "По маркировке инструмента в описании.", None
    if kind not in {"drill", "reamer"} or len(values) > 1:
        return unsure
    if _THREAD.search(text) or re.search(r"резьб|метчик|нарезан", text, re.IGNORECASE):
        return unsure
    if kind == "drill" and (
        methods & {"reaming", "boring", "tapping"}
        or any(mark.get("fit") for mark in marks)
        or re.search(
            r"разв[её]рт|расточ|припуск|чистов|предварительн|\d[А-ЯA-Z]\d{1,2}\b",
            text,
            re.IGNORECASE,
        )
    ):
        return unsure

    if surface:
        if surface["kind"] != "inner" or surface.get("axis") in {"length", "height", "width"}:
            return unsure
        nominal = stock.number(surface["nominal_mm"])
        if sizes and stock.number(sizes[0][1]) != nominal:
            return unsure
        return nominal, "По номиналу отверстия. Проверьте припуск.", None
    if marks:
        if len(marks) == 1 and marks[0]["kind"] == "hole":
            return (
                stock.number(marks[0]["nominal_mm"]),
                "По выноске отверстия. Проверьте припуск.",
                None,
            )
        return unsure
    if len(values) == 1 and re.search(
        r"(?:\bотв(?:ерсти\w*|\.)|\b(?:про)?сверл\w*|\bразвернуть)\s*$",
        text[: sizes[0].start()],
        re.IGNORECASE,
    ):
        return (
            stock.number(sizes[0][1]),
            "По размеру отверстия в описании. Проверьте припуск.",
            None,
        )
    return unsure


def _need(step, move, surface, methods, marks, fields):
    op, tid = step["id"], move.get("id")
    if move:
        text = f"{move['title']} {surface.get('name', '')}"
        kind = cutting.BY_METHOD.get(move["method"])
    else:
        text = " ".join(step.get(key, "") for key in ("title", "surface", "description"))
        kind = _operation_kind(step, text)
    if move.get("tool_row_id") or (not move and step.get("tools")):
        return Need(op, tid, kind, None, "Назначение уже сохранено.", "assigned")
    if not kind or kind not in cutting.allowed_kinds(step["kind"]):
        return Need(op, tid, None, None, "Подбор для этого вида работ не требуется.", "skip")

    if _PROHIBITED.search(text) or (move and _PROHIBITED.search(step.get("description", ""))):
        return Need(
            op,
            tid,
            kind,
            None,
            "В описании есть запрет. Проверьте условия обработки вручную.",
            "clarify",
        )
    query = _NAMES[kind] + " " + text
    if kind == "tap":
        return tap_requirement(step, move, surface, fields.get("thread"), marks)
    if kind == "turning_tool":
        if "канавк" in text.lower() and move.get("method") != "thread_turning":
            query = "Резец канавочный " + text
        elif move.get("method") == "thread_turning" or "резьб" in text.lower():
            query = "Резец резьбовой " + text
        elif move.get("method") == "boring" or "расточ" in text.lower():
            query = "Резец расточной " + text
        elif "отрез" in text.lower():
            query = "Резец отрезной " + text
        elif "торец" in text.lower() or "торц" in text.lower():
            query = "Резец подрезной " + text
        elif "обточ" in text.lower():
            query = "Резец проходной " + text
        return Need(
            op,
            tid,
            kind,
            None,
            "По виду обработки. Сверьте геометрию и державку.",
            query=query[:160],
        )

    mode = move.get("mode") or {}
    if not move and step["kind"] == "drilling" and kind == "drill":
        mode = (step.get("calculation") or {}).get("inputs", {})
    size, reason, status = _size(kind, text, mode, surface, methods, [] if move else marks)
    if size and (size == "0" or not re.fullmatch(stock.SIZE, size)):
        return Need(op, tid, kind, None, "Проверьте размер инструмента в мм.", "clarify")
    fit = None
    if kind == "reamer":
        fits = reamer_fits(text)
        if len(fits) > 1:
            return Need(
                op, tid, kind, None, "В описании разные поля допуска. Уточните размер.", "clarify"
            )
        if fits:
            fit = fits.pop()
            reason += f" Требуется поле допуска {fit}."
    return Need(op, tid, kind, size, reason, status, query[:160].strip(), fit=fit)


def needs(plan, fields) -> list[Need]:
    inputs = (plan.get("engineering") or {}).get("inputs", {})
    surfaces = {surface["id"]: surface for surface in inputs.get("surfaces", [])}
    moves = {op["id"]: op["transitions"] for op in inputs.get("operations", [])}
    methods = defaultdict(set)
    for transitions in moves.values():
        for move in transitions:
            if move.get("surface_id"):
                methods[move["surface_id"]].add(move["method"])
    targets = defaultdict(list)
    for mark in plan.get("surface_targets", []):
        targets[mark["operation_id"]].append(mark)

    result = []
    for step in plan["operations"]:
        op = step["id"]
        if transitions := moves.get(op):
            for move in transitions:
                key = move.get("surface_id")
                result.append(
                    _need(step, move, surfaces.get(key, {}), methods[key], targets[op], fields)
                )
        else:
            marks = targets[op] if step.get("origin") == "automatic" else []
            result.append(_need(step, {}, {}, set(), marks, fields))
    return result
