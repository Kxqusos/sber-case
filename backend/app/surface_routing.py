"""Plan draft transitions from the current drawing's separately located dimension marks."""

from collections import Counter, defaultdict
from decimal import Decimal

from app import corpus, engineering_math, evidence, operations, stock, surface_marks
from app.http import Problem

# The operation is a hypothesis. No stock, setup, tool, or speed is implied by a fit.
_STEPS = {
    "turning": (
        "Обработка наружных поверхностей",
        "Наружные диаметры и резьбы",
        "Проверить возможность точения, закрепление и доступ к поверхности.",
    ),
    "drilling": (
        "Обработка отверстий",
        "Отверстия по размерным выноскам",
        "Уточнить глубину и выход, необходимость предварительной и чистовой обработки.",
    ),
    "threading": (
        "Обработка внутренней резьбы",
        "Резьбовые отверстия по выноскам",
        "Уточнить шаг, глубину резьбы, диаметр подготовленного отверстия и способ нарезания.",
    ),
}
_METHOD = {
    "outer": ("turning", "Наружная поверхность", "Обточить"),
    "hole": ("drilling", "Отверстие", "Сверлить"),
    "tap": ("tapping", "Внутренняя резьба", "Нарезать метчиком"),
    "thread": ("thread_turning", "Наружная резьба", "Нарезать резцом"),
}


def _key(mark):
    # A repeated mark can be a second projection of the same feature. Do not
    # automatically add its count or time, even if the labels use different alphabets.
    return (
        mark["kind"],
        Decimal(mark["nominal_mm"]),
        (mark["fit"] or "").translate(str.maketrans("Нн", "Hh")),
        Decimal(mark["pitch_mm"]) if mark.get("pitch_mm") else None,
        mark["count"],
        Decimal(mark["length_mm"]) if mark["length_mm"] else None,
    )


def _sources(db, card):
    marks = card.get("surface_marks") or []
    if not marks:
        return []
    found = evidence.get_linked(db, card, [item["evidence_id"] for item in marks])
    by_surface = {
        group["surface_evidence_id"]: group
        for field in card["fields"]
        for group in field.get("thread_groups", [])
        if group.get("surface_evidence_id")
    }
    return [
        {
            **mark,
            "text": row["raw_text"],
            "page": row["address"]["page"],
            "count": mark.get("count") or by_surface.get(mark["evidence_id"], {}).get("count"),
        }
        for mark, row in zip(marks, found, strict=True)
        if row["address"]["type"] == "pdf"
        and row.get("figure") == card["figure"]
        and row.get("execution") == card["execution"]
        and row["raw_text"]
        and corpus.applies_to(row["raw_text"], card["execution"])
    ]


def _group(mark, fields):
    if mark["kind"] == "tap":
        return "threading"
    if mark["kind"] == "hole":
        # The existing single-fit review step already covers a lone bore.
        diameter = fields.get("diameter") or {}
        if not mark["count"] and diameter.get("value") == mark["text"].lstrip("Ø⌀"):
            return "turning"
        return "drilling"
    return "turning"


def extend(db, card, plan, fields, rows):
    """Reuse automatic steps when possible. Never infer links from edited operation titles."""
    try:
        marks = _sources(db, card)
    except Problem as exc:
        if exc.code != "invalid_evidence":
            raise
        plan["warnings"].append("Недоступны выноски текущего рисунка. Проверьте ссылки на чертёж.")
        return []
    if not marks:
        return []
    # Multiple explicit callouts may each be inspected. This never approves a
    # particular tap for the stock request or resolves a passport finding.
    blocked = {
        i["field"]
        for i in card["findings"]
        if i["state"] == "open" and i["code"] != "choose_callout"
    }
    corrected = set()
    for f in card["fields"]:
        if groups_on_sheet := f.get("thread_groups"):
            for entry in groups_on_sheet:
                parsed = surface_marks.thread_callout(entry["raw_text"])
                if entry["confirmed"] and (
                    not parsed or stock.marking(parsed[0]) != stock.marking(entry["value"])
                ):
                    if anchor := entry.get("surface_evidence_id"):
                        corrected.add(anchor)
                    else:
                        blocked.add("thread")
            continue
        # A manual correction takes precedence over the original machine reading.
        if f["confirmed"] and (f.get("accepted") or {}).get("value") != (
            f.get("proposed") or {}
        ).get("value"):
            blocked.add(f["field"])
    groups = defaultdict(list)
    for mark in marks:
        field = "thread" if mark["kind"] in {"tap", "thread"} else "diameter"
        if (
            field in blocked
            or mark["evidence_id"] in corrected
            or (mark.get("variable") and fields.get("diameter", {}).get("value") != mark["text"])
        ):
            plan["warnings"].append("Сверьте исправленные или спорные выноски вручную.")
            continue
        groups[_group(mark, fields)].append(mark)
    steps = plan["operations"]
    targets = []
    for kind, (title, surface, description) in _STEPS.items():
        group = groups.get(kind)
        if not group:
            continue
        current = next((s for s in steps if s["kind"] == kind), None)
        if not current:
            current = {
                "id": f"auto-{kind}-surfaces",
                "kind": kind,
                "origin": "automatic",
                "title": title,
                "surface": surface,
                "description": description,
                "reason": "",
                "evidence_ids": [],
                "needs": ["Сверить способ обработки, установ и размеры каждой поверхности."],
                "machines": operations.machine_options(kind, fields, rows),
                "machine": None,
                "tools": [],
            }
            before = {"finishing", "inspection"}
            if kind != "threading":
                before.add("threading")
            index = next((i for i, step in enumerate(steps) if step["kind"] in before), len(steps))
            steps.insert(index, current)
        current["evidence_ids"] = list(
            dict.fromkeys([*current["evidence_ids"], *(mark["evidence_id"] for mark in group)])
        )
        targets.extend({**mark, "operation_id": current["id"]} for mark in group)
        summary = " · ".join(mark["text"] for mark in group[:3])
        if len(group) > 3:
            summary += f" и ещё {len(group) - 3}"
        if len(group) > 1 or group[0]["text"].lstrip("Ø⌀") not in current["reason"]:
            current["reason"] = " · ".join(
                filter(None, (current["reason"], "Выноски — " + summary))
            )
    for i, step in enumerate(steps, 1):
        step["number"] = f"{5 * i:03d}"
    plan["warnings"] = list(dict.fromkeys(plan["warnings"]))
    return targets


def _pair(mark, step, repeated):
    method, label, action = _METHOD[mark["kind"]]
    if mark["kind"] == "hole" and step["kind"] == "turning":
        method, action = "boring", "Расточить"
    raw = mark["text"]
    reference = "Размер ØД по таблице" if mark.get("variable") else "Выноска"
    source = f"Лист {mark['page']} · {reference} «{raw}»"
    key = mark["evidence_id"]
    size = mark["nominal_mm"]
    symbol = "М" if mark["kind"] in {"tap", "thread"} else "Ø"
    fit = mark["fit"] or ""
    pitch = "×" + mark["pitch_mm"].replace(".", ",") if mark.get("pitch_mm") else ""
    dimension = symbol + size.replace(".", ",") + pitch + ("-" if symbol == "М" else "") + fit
    surface = engineering_math.SurfaceInput(
        id=f"surface-{key}",
        name=f"{label} {dimension}",
        source=source,
        evidence_id=key,
        kind="inner" if mark["kind"] in ("hole", "tap") else "outer",
        axis="local",
        nominal_mm=size,
        lower_mm=mark["lower_mm"],
        upper_mm=mark["upper_mm"],
    )
    estimate = None
    if repeated:
        note = "Похожая выноска встречается повторно. Проверьте, разные ли это поверхности. Время не суммируется."
    elif limits := engineering_math.estimate_range(method, size):
        note = f"Оценка доступна только для диаметра {limits[0]}–{limits[1]} мм."
    elif not mark["length_mm"] or not mark["count"]:
        missing = []
        if not mark["length_mm"]:
            missing.append("длину обработки")
        if not mark["count"]:
            missing.append("количество")
        note = "Для оценки уточните " + " и ".join(missing) + "."
    else:
        estimate = engineering_math.SurfaceEstimateInput(
            length_mm=mark["length_mm"], count=mark["count"], source=source
        )
        note = "Проверьте применимость метода и длину рабочего участка."
    transition = engineering_math.TransitionInput(
        id=f"move-{key}",
        title=f"{action} · {raw}",
        setup=engineering_math.PENDING_SETUP,
        surface_id=surface.id,
        method=method,
        estimate=estimate,
    )
    return {
        "operation_id": step["id"],
        "surface": surface.model_dump(),
        "transition": transition.model_dump(),
        "note": note,
    }


def suggestions(card, plan, marks):
    """Offer additions only. The regular preview and save commands own all calculations."""
    warnings = []
    items = []
    if card.get("surface_marks") is None:
        warnings.append(
            "Для автоматического подбора нужен разбор полного листа. Для сохранённого маршрута используйте новый паспорт."
        )
    elif not card["surface_marks"]:
        warnings.append(
            "Не удалось однозначно связать размеры с этим рисунком. Укажите поверхности вручную."
        )
    elif len(marks) != len(card["surface_marks"]):
        warnings.append("Исправленные или спорные выноски пропущены. Сверьте их по оригиналу.")
    study = (plan.get("engineering") or {}).get("inputs", {})
    used = {s.get("evidence_id") for s in study.get("surfaces", [])}
    keys = {s["id"] for s in study.get("surfaces", [])}
    moves = {m["id"] for op in study.get("operations", []) for m in op["transitions"]}
    counts = Counter(_key(mark) for mark in marks)
    steps = {step["id"]: step for step in plan["operations"]}
    for mark in marks:
        key = mark["evidence_id"]
        if key in used or f"surface-{key}" in keys or f"move-{key}" in moves:
            continue
        step = steps.get(mark["operation_id"])
        if not step or key not in step["evidence_ids"]:
            warnings.append(
                "Часть выносок требует ручной сверки или соответствующей операции в маршруте."
            )
            continue
        if step.get("calculation") or step.get("timing"):
            warnings.append(
                f"Операция {step['number']} уже рассчитана. Её переходы можно изменить вручную."
            )
            continue
        items.append(_pair(mark, step, counts[_key(mark)] > 1))
    return {
        "version": plan["version"],
        "equipment_version_id": plan["equipment_version_id"],
        "suggestions": items,
        "warnings": list(dict.fromkeys(warnings)),
    }
