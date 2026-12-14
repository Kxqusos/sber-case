"""One approval per PDF region, even if several regions carry the same marking."""

from copy import deepcopy

from app import stock
from app.http import Problem
from app.surface_marks import thread_callout


def _overlap(a, b):
    """Fraction of the smaller rectangle covered, for older one-line surface anchors."""
    if a["page"] != b["page"]:
        return 0
    x, y, w, h = a["bbox"]
    u, v, p, q = b["bbox"]
    dx = max(0, min(x + w, u + p) - max(x, u))
    dy = max(0, min(y + h, v + q) - max(y, v))
    return dx * dy / min(w * h, p * q)


def build_groups(sources, surfaces):
    """Never split competing interpretations of one region into distinct physical holes."""
    groups = []
    for i, source in enumerate(sources):
        raw = source.get("raw_text") or ""
        address = source["address"]
        parsed = thread_callout(raw)
        if not parsed or not stock.marking(parsed[0]) or address["type"] != "pdf":
            return []
        if any(_overlap(address, other["address"]) >= 0.5 for other in sources[:i]):
            return []
        value, count = parsed
        matches = [
            s["id"]
            for s in surfaces
            if s["address"]["type"] == "pdf"
            and _overlap(address, s["address"]) >= 0.8
            and (other := thread_callout(s.get("raw_text") or ""))
            and stock.marking(other[0]) == stock.marking(value)
            and (not count or not other[1] or count == other[1])
        ]
        groups.append(
            {
                "evidence_id": source["id"],
                "surface_evidence_id": matches[0] if len(matches) == 1 else None,
                "raw_text": raw,
                "value": value,
                "count": count,
                "confirmed": False,
            }
        )
    # One large surface rectangle cannot identify two separate callouts.
    for group in groups:
        key = group["surface_evidence_id"]
        if key and sum(g["surface_evidence_id"] == key for g in groups) > 1:
            for g in groups:
                if g["surface_evidence_id"] == key:
                    g["surface_evidence_id"] = None
    return groups


def accepted_groups(field):
    return [g for g in field.get("thread_groups", []) if g["confirmed"]]


def summarize(field):
    """Keep the original proposal intact. Legacy readers see a summary, never a global tap."""
    accepted = accepted_groups(field)
    complete = len(accepted) == len(field["thread_groups"])
    field.update(confirmed=complete, reading_status="read" if complete else "needs_review")
    if accepted:
        field["accepted"] = {
            "value": " · ".join(g["value"] for g in accepted),
            "unit": None,
            "source": "manual",
            "reading_status": field["reading_status"],
            "evidence_ids": [g["evidence_id"] for g in accepted],
        }
    else:
        field.pop("accepted", None)
    if complete:
        last = max(accepted, key=lambda g: g.get("confirmed_at") or "")
        field.update(confirmed_at=last.get("confirmed_at"), confirmed_by=last.get("confirmed_by"))
    else:
        field.pop("confirmed_at", None)
        field.pop("confirmed_by", None)


def materialize(db, row):
    """Project legacy multi-anchor readings without rewriting cards or immutable history."""
    from app.evidence import get_linked

    if row["stage"] not in ("processing", "review") or (row.get("plan_edit") or {}).get(
        "finalization"
    ):
        return row
    entries = [f for f in row["fields"] if f["field"] == "thread"]
    if len(entries) != 1:
        return row
    field = entries[0]
    proposal = field.get("proposed") or {}
    ids = proposal.get("evidence_ids", [])
    if not 2 <= len(ids) <= 24 or proposal.get("scope") or not proposal.get("source"):
        return row
    taps = [s["evidence_id"] for s in row.get("surface_marks") or [] if s["kind"] == "tap"]
    existing = field.get("thread_groups")
    if existing and all(
        not g["surface_evidence_id"] or g["surface_evidence_id"] in taps for g in existing
    ):
        return row
    keys = list(dict.fromkeys([*ids, *taps]))
    try:
        refs = {s["id"]: s for s in get_linked(db, row, keys)}
    except Problem as exc:
        if exc.code != "invalid_evidence":
            raise
        return row
    groups = build_groups([refs[key] for key in ids], [refs[key] for key in taps])
    if not groups:
        return row
    if existing:
        current = {g["evidence_id"]: g for g in existing}
        for g in groups:
            if old := current.get(g["evidence_id"]):
                g.update({**old, "surface_evidence_id": g["surface_evidence_id"]})
    elif field["confirmed"]:
        prev = field["accepted"]
        if len(prev["evidence_ids"]) != 1 or prev["evidence_ids"][0] not in ids:
            return row
        groups[ids.index(prev["evidence_ids"][0])].update(
            value=prev["value"],
            confirmed=True,
            confirmed_by=field.get("confirmed_by"),
            confirmed_at=field.get("confirmed_at"),
        )
    revised = deepcopy(field)
    revised["thread_groups"] = groups
    summarize(revised)
    findings = []
    for finding in row["findings"]:
        if (
            finding["field"] == "thread"
            and finding["state"] == "open"
            and finding["code"] in ("choose_callout", "insufficient_evidence")
        ):
            raw = field.get("raw_value")
            if not raw or any(stock.marking(raw) == stock.marking(g["value"]) for g in groups):
                continue
            finding = {
                **finding,
                "code": "value_mismatch",
                "message": "Обозначение из исходных данных не совпадает с выносками. Сверьте каждую группу с чертежом.",
            }
        findings.append(finding)
    return {
        **row,
        "fields": [revised if f is field else f for f in row["fields"]],
        "findings": findings,
        "open_findings": sum(f["state"] == "open" for f in findings),
    }


def revised_plan(db, row, fields, changed):
    """Keep independent surfaces. Never carry a calculation onto a different thread."""
    from app import engineering, process_plan, timing

    saved = deepcopy(row["plan_edit"])
    anchors = {
        ref
        for group in changed
        for ref in (group["evidence_id"], group.get("surface_evidence_id"))
        if ref
    }
    study = saved.get("engineering")
    operations = {}
    affected = set()
    if study:
        inputs = study["inputs"]
        operations = {op["id"]: op for op in inputs["operations"]}
        affected = {s["id"] for s in inputs["surfaces"] if s.get("evidence_id") in anchors}
        inputs["surfaces"] = [s for s in inputs["surfaces"] if s["id"] not in affected]
    for step in saved["operations"]:
        removed = {
            t["row_id"] for t in step.get("tools", []) if t.get("drawing_evidence_id") in anchors
        }
        step["tools"] = [t for t in step.get("tools", []) if t["row_id"] not in removed]
        op = operations.get(step["id"])
        dirty = bool(removed)
        if op:
            for move in op["transitions"]:
                # Preserve the title, sequence and setup as editable work. The
                # former surface and its dimensions are in the previous version.
                if move.get("surface_id") in affected:
                    move.update(
                        surface_id=None,
                        mode=None,
                        allowance=None,
                        tool_row_id=None,
                        manual_min=None,
                        manual_source=None,
                    )
                    move.pop("estimate", None)
                    dirty = True
                elif move.get("tool_row_id") in removed:
                    move.update(tool_row_id=None, mode=None)
                    dirty = True
        if dirty:
            step.pop("timing", None)
            step.pop("calculation", None)
    if study:
        current = {**row, "fields": fields, "plan_edit": saved}
        _, options = process_plan._assemble(db, current, saved["equipment_version_id"])
        if options is None:
            raise Problem(409, "version_conflict", "Обновите маршрут перед исправлением выноски.")
        engineering.reconcile(db, current, saved, options, editing=True)
    timing.refresh(saved, row["batch_size"])
    return saved
