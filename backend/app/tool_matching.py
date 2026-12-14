"""Read one immutable stock snapshot and rank possible tools without reserving them."""

from collections import Counter, defaultdict
from decimal import Decimal
from heapq import nsmallest

from sqlalchemy import text

from app import cutting, inventory, operation_tools, stock, tool_needs

LIMIT = 6
# Wording can affect order but cannot establish a working diameter or allow a stock row.
_TERMS = (
    ("резьб", "резьб"),
    ("расточ", "расточ"),
    ("канав", "канав"),
    ("отрез", "отрез"),
    ("проход", "прох"),
    ("обточ", "прох"),
    ("фаск", "фас"),
    ("торц", "торц"),
    ("концев", "концев"),
    ("центрир", "центр"),
    ("сфер", "сфер"),
    ("зенков", "зенков"),
    ("зенкер", "зенкер"),
)


def compatible(need, tool, move, fields):
    """Also check the target diameter when reusing an existing operation assignment."""
    if need.kind != tool["kind"]:
        return False
    if need.fit and tool_needs.reamer_fits(tool["raw_name"]) != {need.fit}:
        return False
    if need.diameter_mm is not None:
        return bool(tool["diameter_mm"]) and Decimal(tool["diameter_mm"]) == Decimal(
            need.diameter_mm
        )
    if need.kind == "tap":
        if not need.searchable or not operation_tools.same_thread(
            fields, tool.get("drawing_evidence_id"), need.drawing_evidence_id
        ):
            return False
        pitch = (move or {}).get("mode") or {}
        step = stock.attributes(tool["raw_name"]).get("pitch")
        if step and pitch.get("pitch_mm") and Decimal(pitch["pitch_mm"]) != Decimal(step):
            return False
    return True


def _index(db, card, plan, fields, requirements, quantity, unit):
    """Parse each relevant row once, even when the route has hundreds of transitions."""
    grouped = defaultdict(list)
    kinds = {need.kind for need in requirements if need.searchable}
    if not kinds:
        return grouped
    taps = defaultdict(list)
    for anchor in dict.fromkeys(
        n.drawing_evidence_id for n in requirements if n.searchable and n.kind == "tap"
    ):
        if thread := operation_tools.confirmed_thread(fields, anchor):
            taps[stock.marking(thread["value"])["diameter"]].append(thread)
    snapshot = {"id": plan["catalog_snapshot_id"], "as_of": plan["as_of"]}
    requests = {k: operation_tools.ToolInput(kind=k, unit=unit, quantity=quantity) for k in kinds}
    prefixes = {stock.normalize(prefix): kind for kind in kinds for prefix in cutting.NAMES[kind]}
    rows = db.execute(
        text(
            inventory.ROWS
            + """ AND unit=:unit
        AND replace(normalized,'Ё','Е') LIKE ANY(CAST(:prefixes AS text[]))"""
        ),
        {
            "project": card["project_id"],
            "snapshot": snapshot["id"],
            "unit": unit,
            "prefixes": [name + "%" for name in prefixes],
        },
    ).mappings()
    for row in rows:
        label = row["normalized"].replace("Ё", "Е")
        kind = next(k for prefix, k in prefixes.items() if label.startswith(prefix))
        targets = taps.get(row["attributes"].get("diameter"), ()) if kind == "tap" else (None,)
        for thread in targets:
            tool = operation_tools.match_row(row, requests[kind], snapshot, thread)
            if tool:
                grouped[kind, tool["drawing_evidence_id"]].append(tool)
    return grouped


def _caution(need, tool):
    if need.kind != "tap":
        return False
    attrs = stock.attributes(tool["raw_name"])
    return attrs.get("type") == "forming" or (
        "pitch" in attrs and "pitch" not in (stock.marking(need.marking or "") or {})
    )


def _rank(need, rows, used, assigned, move, fields):
    # The same row can be used in several transitions of one operation. Demand on
    # every other operation is still counted against the very same warehouse row.
    terms = {term for key, term in _TERMS if key in need.query.casefold()}
    for row in rows:
        old = assigned.get(row["row_id"])
        if (
            need.diameter_mm
            and row["diameter_mm"]
            and Decimal(need.diameter_mm) != Decimal(row["diameter_mm"])
        ):
            continue
        if need.kind == "tap" and not compatible(need, old or row, move, fields):
            continue
        if not old and len(assigned) >= 20:
            continue
        tool = old or row
        if old and need.kind == "tap":
            # The stock allocation is shared, but this candidate refers to its own callout.
            tool = {**old, "drawing_evidence_id": need.drawing_evidence_id}
        if need.fit and tool_needs.reamer_fits(tool["raw_name"]) != {need.fit}:
            tool = {
                **tool,
                "status": "clarify",
                "shortage": None,
                "notes": [f"В строке нет однозначного совпадения с полем допуска {need.fit}."],
            }
        elif need.diameter_mm and not tool["diameter_mm"]:
            tool = {
                **tool,
                "status": "clarify",
                "shortage": None,
                "notes": ["Диаметр не указан однозначно. Сверьте его с паспортом инструмента."],
            }
        elif not old and tool["status"] != "clarify":
            missing = used[row["row_id"]] + int(row["quantity"]) - int(Decimal(row["available"]))
            if missing > 0:
                tool = {
                    **row,
                    "status": "shortage",
                    "shortage": str(missing),
                    "notes": [
                        *row["notes"],
                        f"На маршрут не хватает {missing} с учётом сохранённых назначений.",
                    ],
                }
        label = tool["raw_name"].casefold()
        score = sum(term in label for term in terms)
        # Forming taps are not interchangeable with cutting taps.
        caution = _caution(need, tool)
        rank = (
            {"candidate": 0, "shortage": 1, "clarify": 2}[tool["status"]],
            not old,
            caution,
            -score,
            not tool["diameter_mm"],
            -Decimal(tool["available"]),
            tool["row_number"],
        )
        yield rank, tool


def _suggest(need, rows, used, assigned, move, fields):
    if not need.searchable:
        return need.status or "clarify", need.reason, [], None
    best = nsmallest(
        LIMIT, _rank(need, rows, used, assigned, move, fields), key=lambda entry: entry[0]
    )
    options = [r for _, r in best]
    good = [r for r in options if r["status"] == "candidate"]
    if not good:
        if len(assigned) >= 20:
            return (
                "clarify",
                "На операции уже 20 позиций. Проверьте назначения вручную.",
                options,
                None,
            )
        if any(t["status"] == "shortage" for t in options):
            return (
                "unavailable",
                need.reason + " Остатка на весь маршрут недостаточно.",
                options,
                None,
            )
        if options:
            return "clarify", need.reason + " Нет строки с полными данными.", options, None
        return "unavailable", need.reason + " В выбранных единицах подходящих строк нет.", [], None
    if need.kind == "turning_tool":
        return "clarify", need.reason, options, None
    if len(good) > 1:
        return "choice", need.reason + " Несколько позиций. Проверьте применимость.", options, None
    if (
        need.kind in {"countersink", "wheel"}
        or (need.kind == "reamer" and not need.fit)
        or _caution(need, good[0])
    ):
        return "clarify", need.reason + " Уточните тип инструмента и параметры.", options, None
    return (
        "matched",
        need.reason + " По заданным признакам и остатку подходит одна позиция.",
        options,
        good[0]["row_id"],
    )


def preview(db, card, plan, fields, requirements, quantity, unit):
    operations = {s["id"]: s for s in plan["operations"]}
    moves = {
        t["id"]: t
        for op in (plan.get("engineering") or {}).get("inputs", {}).get("operations", [])
        for t in op["transitions"]
    }
    assigned = {
        op: {tool["row_id"]: tool for tool in step["tools"]} for op, step in operations.items()
    }
    used = Counter()
    for tools in assigned.values():
        for key, row in tools.items():
            used[key] += int(row["quantity"])
    index = _index(db, card, plan, fields, requirements, quantity, unit)
    running = used.copy()
    selected = {op: set(rows) for op, rows in assigned.items()}
    items = []
    for need in requirements:
        op = need.operation_id
        step = operations[op]
        move = moves.get(need.transition_id)
        status, reason, candidates, row_id = _suggest(
            need, index[need.kind, need.drawing_evidence_id], used, assigned[op], move, fields
        )
        if row_id and row_id not in selected[op]:
            total = running[row_id] + int(quantity)
            if total > Decimal(candidates[0]["available"]):
                status, reason, row_id = (
                    "choice",
                    "Эта позиция уже предложена в другой операции. На обе остатка не хватает.",
                    None,
                )
            elif len(selected[op]) >= 20:
                status, reason, row_id = (
                    "choice",
                    "На операцию уже предложено 20 позиций. Снимите часть назначений.",
                    None,
                )
            else:
                selected[op].add(row_id)
                running[row_id] = total
        items.append(
            {
                "operation_id": op,
                "title": step["title"],
                "number": step["number"],
                "transition_id": need.transition_id,
                "transition_title": move["title"] if move else None,
                "kind": need.kind,
                "diameter_mm": need.diameter_mm,
                "can_set_diameter": need.can_set_diameter,
                "status": status,
                "query": need.query,
                "reason": reason,
                "candidates": candidates,
                "selected_row_id": row_id,
            }
        )
    warnings = []
    if any(
        (step.get("timing") or step.get("calculation"))
        and any(item["operation_id"] == step["id"] and item["candidates"] for item in items)
        for step in operations.values()
    ):
        warnings.append(
            "При смене инструмента прежний расчёт операции и нормы останутся в истории. Проверьте их заново."
        )
    return {
        k: plan[k] for k in ("version", "equipment_version_id", "catalog_snapshot_id", "as_of")
    } | {"items": items, "models": [], "warnings": warnings}
