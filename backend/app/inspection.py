"""Pure checks and publication of readings after a successful, fenced extraction."""

from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

from app import evidence, rules, thread_groups, vision
from app.decisions import FIELDS, UNITS, ensure_fields, same, validate_value
from app.http import utc


def source_link(db, row, regions, source, *, related=False):
    address = evidence.Region(type="pdf", page=source["page"], bbox=source["bbox"])
    x, y, w, h = address.bbox
    for area in regions:
        if area["page"] != address.page:
            continue
        if id_ := area.get("id"):
            if area["bbox"] == address.bbox and source.get("evidence_id", id_) == id_:
                return id_
            continue
        if source.get("evidence_id"):
            continue
        left, top, width, height = area["bbox"]
        if x >= left and y >= top and x + w <= left + width and y + h <= top + height:
            figure = source.get("figure") if related else row["figure"]
            data = evidence.EvidenceInput(
                address=address,
                figure=figure,
                execution=row["execution"] if figure in (None, row["figure"]) else None,
            )
            raw = source.get("raw_text")
            if raw is not None and (not isinstance(raw, str) or len(raw) > 4000 or "\x00" in raw):
                raise ValueError
            return evidence.insert(db, row["project_id"], row["drawing_version_id"], data, raw)[
                "id"
            ]
    raise ValueError


def link_surfaces(db, row, regions, surfaces):
    """Only the live extraction attempt can publish its own PDF coordinates."""
    # Avoid a partial set of callouts when the editor cannot hold the full sheet.
    if len(surfaces) > 100:
        return []
    return [
        {
            **{k: v for k, v in mark.items() if k not in ("bbox", "raw_text", "page")},
            "evidence_id": source_link(db, row, regions, mark),
        }
        for mark in surfaces
    ]


def discrepancy(field, reading):
    value = reading["value"]
    raw = field["raw_value"]
    if groups := field.get("thread_groups"):
        from app import stock

        if not raw or any(stock.marking(raw) == stock.marking(g["value"]) for g in groups):
            return None
        return (
            "value_mismatch",
            "Сверьте обозначение из исходных данных с каждой группой отверстий.",
        )
    if value is None:
        if reading.get("issue") == "partial_view":
            return (
                "partial_view",
                "На выбранном виде нет отдельного габаритного размера. Проверьте ссылку на основной рисунок и укажите размер вручную.",
            )
        if reading.get("issue") == "choose_callout":
            return (
                "choose_callout",
                "Не удалось разделить обозначения резьбы. В разделе «Сверка» откройте «Резьбовые отверстия» и проверьте размер, шаг и поле допуска у каждой стрелки.",
            )
        return (
            "insufficient_evidence",
            "Не удалось однозначно прочитать запись. Проверьте фрагмент вручную.",
        )
    if not raw:
        if reading["field"] == "contact_patch":
            return (
                "missing_requirement",
                "В исходных данных нет условия прилегания. Сверьте его с требованием на чертеже.",
            )
        return None
    if same(raw, value, reading["field"]) and field.get("unit") in (None, reading["unit"]):
        return None
    if reading.get("other_figure") and same(raw, reading.get("other_value")):
        return (
            "execution_mismatch",
            f"Значение из заказа относится к рисунку {reading['other_figure']}. Сверьте исполнение и размер.",
        )
    return "value_mismatch", "Значение или единица в карточке отличается от записи на чертеже."


def compare(field, reading, links, version):
    problem = discrepancy(field, reading)
    if not problem:
        return None
    code, message = problem
    return {
        "id": uuid4().hex,
        "field": field["field"],
        "code": code,
        "message": message,
        "basis": "drawing",
        "blocking": True,
        "state": "open",
        "updated_at": utc(datetime.now(UTC)),
        "evidence_ids": links,
        "version": version,
    }


def merge(db, row, regions, readings):
    """Preserve raw data and every previous human approval. A quote never becomes a decision."""
    if not readings or len(readings) > len(FIELDS):
        raise ValueError
    fields = ensure_fields(row, (r["field"] for r in readings))
    findings = deepcopy(row["findings"])
    seen = set()
    for reading in readings:
        key = reading["field"]
        matches = [f for f in fields if f["field"] == key]
        if (
            key not in FIELDS
            or key in seen
            or len(matches) != 1
            or reading["unit"] != UNITS.get(key)
        ):
            raise ValueError
        seen.add(key)
        field = matches[0]
        if field["confirmed"] or (
            key == "thread"
            and field.get("thread_groups")
            and (thread_groups.accepted_groups(field) or any(r.get("id") for r in regions))
        ):
            continue
        value = reading["value"]
        if value is not None:
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > 4000
                or "\x00" in value
            ):
                raise ValueError
            validate_value(key, value, reading["unit"], reading.get("lower"), reading.get("upper"))
        primary = source_link(db, row, regions, reading)
        proposed_ids = [primary]
        alternate = []
        for related in reading.get("related", []):
            link = source_link(db, row, regions, related, related=True)
            if related.get("figure") and related["figure"] != row["figure"]:
                alternate.append(link)
            elif link not in proposed_ids:
                proposed_ids.append(link)
        if reading.get("other_figure") and not alternate:
            raise ValueError
        status = (
            "read"
            if value is not None and reading.get("issue") != "referenced_view"
            else "needs_review"
        )
        proposed = {
            k: reading[k] for k in ("value", "unit", "lower", "upper", "scope") if k in reading
        }
        proposed.update(
            evidence_ids=proposed_ids,
            source=reading.get("source", "model"),
            reading_status=status,
        )
        if proposed["source"] == "model":
            proposed["model_version"] = reading["model_version"]
        field.pop("thread_groups", None)
        field.update(proposed=proposed, reading_status=status)
        findings = [f for f in findings if f["field"] != key]
        issue = compare(field, reading, proposed_ids + alternate, row["version"] + 1)
        # A missing requirement only counts if the input explicitly requested
        # that check. Automatically created PDF fields are not an order.
        if issue and (
            issue["code"] != "missing_requirement"
            or any(item["field"] == key and not item.get("proposed") for item in row["fields"])
            and any(item.get("raw_value") for item in row["fields"])
            or any(
                i["code"] == "missing_requirement" and i["field"] == key and i["state"] == "open"
                for i in row["findings"]
            )
        ):
            findings.append(issue)
    return {"fields": fields, "findings": findings}


def check(row, fields, findings, *, db):
    """Keep engineering decisions separate from training checks and release authority."""
    stamp = utc(datetime.now(UTC))
    confirmed = {f["field"] for f in fields if f["confirmed"]}
    for issue in findings:
        if issue["state"] == "open" and issue["field"] in confirmed:
            issue.update(state="resolved", updated_at=stamp, version=row["version"] + 1)
    findings.sort(key=lambda i: (i["state"] != "open", not i["blocking"]))
    results = []
    for f in fields:
        value = f.get("accepted") if f["confirmed"] else f.get("proposed")
        results.append(
            {
                "field": f["field"],
                "code": "has_confirmation",
                "basis": "drawing",
                "status": "passed" if f["confirmed"] else "needs_review",
                "evidence_ids": (value or {}).get("evidence_ids", []),
                "message": "Подтверждено технологом."
                if f["confirmed"]
                else "Проверьте значение и его основание.",
            }
        )
    results.extend(rules.evaluate(row, fields, rules.sources(db, row, fields)))
    model = next(
        (
            f["proposed"]["model_version"]
            for f in fields
            if (f.get("proposed") or {}).get("model_version")
        ),
        None,
    )
    return {
        "id": uuid4().hex,
        "card_id": row["id"],
        "version": row["version"] + 1,
        "input_version": row["input_version"],
        "updated_at": stamp,
        "ruleset_id": rules.RULESET_ID,
        "catalog_snapshot_id": row["catalog_snapshot_id"],
        "status": "unavailable",
        "results": results,
        "model_version": model,
        "prompt_version": vision.PROMPT_VERSION if model else None,
    }
