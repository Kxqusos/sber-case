"""Engineering decisions and validation shared by automated and manual readings."""

import re
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app import stock, thread_groups
from app.cards import Label
from app.drawing import CLAUSES, DEFAULT_FIELDS, TABLE_FIELDS
from app.evidence import get_linked
from app.http import Problem, current_user, utc

UNITS = {"length": "mm", "contact_patch": "%", "mass": "kg"}
FIELDS = (*UNITS, "material", "shaft_end", "thread", *TABLE_FIELDS, *CLAUSES)
Number = Annotated[
    str, StringConstraints(pattern=r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?$", max_length=100)
]
Reason = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=4000, pattern=r"^[^\x00]+$"),
]
Links = Annotated[list[Label], Field(min_length=1, max_length=24)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ValueDecision(Input):
    action: Literal["confirm", "correct"]
    field: Label
    value: Reason
    reason: Reason | None = None
    finding_id: Label | None = None
    unit: Label | None = None
    scope: Label | None = None
    evidence_ids: Links
    lower: Number | None = None
    upper: Number | None = None


class IssueDecision(Input):
    field: Label | None = None
    finding_id: Label
    evidence_ids: Links | None = None


class Disposition(IssueDecision):
    action: Literal["dismiss", "reopen"]
    reason: Reason


class Clarification(IssueDecision):
    action: Literal["request_clarification"]
    question: Reason
    assignee_id: Label


class Decisions(Input):
    items: list[
        Annotated[ValueDecision | Disposition | Clarification, Field(discriminator="action")]
    ] = Field(min_length=1, max_length=100)


class CheckRequest(Input):
    reason: Reason | None = None


def invalid(reason):
    return Problem(422, "invalid_field", reason)


def validate_value(field, value, unit, lower, upper):
    if field in UNITS:
        if (
            unit != UNITS[field]
            or len(value) > 100
            or not re.fullmatch(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?", value)
        ):
            raise invalid("Проверьте значение и единицу измерения.")
        numeric = Decimal(value)
        if (
            numeric < 0
            or (field == "contact_patch" and numeric > 100)
            or (field == "length" and numeric == 0)
        ):
            raise invalid("Значение вне допустимого диапазона.")
    if any(
        v is not None
        and (not isinstance(v, str) or not re.fullmatch(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?", v))
        for v in (lower, upper)
    ):
        raise invalid("Проверьте знаки и формат отклонений.")
    if (lower is not None or upper is not None) and (
        field != "length"
        or (lower is not None and upper is not None and Decimal(lower) > Decimal(upper))
    ):
        raise invalid("Проверьте нижнее и верхнее отклонения.")


def ensure_fields(row, extra=()):
    result = deepcopy(row["fields"])
    seen = {f["field"] for f in result}
    layout = row.get("drawing_layout") or {}
    profile = layout.get("fields") or DEFAULT_FIELDS
    for key in (*profile, *extra):
        if key not in seen:
            seen.add(key)
            result.append(
                {"field": key, "unit": UNITS.get(key), "raw_value": None, "confirmed": False}
            )
    return result


def same(a, b, field=None):
    if a is None or b is None:
        return a is b
    left, right = (s.strip().replace(",", ".").replace("−", "-") for s in (a, b))
    if field in {"diameter", "thread"}:
        # In a fit or thread tolerance, the letter's case is meaningful.
        alphabet = str.maketrans("МНХх", "MHXx")
        return left.translate(alphabet) == right.translate(alphabet)
    try:
        return Decimal(left) == Decimal(right)
    except ArithmeticError:
        return left.casefold() == right.casefold()


def accept(entry, change):
    if change.action == "correct" and not change.reason:
        raise invalid("Для исправления укажите основание.")
    validate_value(change.field, change.value, change.unit, change.lower, change.upper)
    if change.field == "thread" and len(change.evidence_ids) != 1:
        raise invalid("Выберите одну проверяемую выноску.")
    accepted = change.model_dump(
        include={"value", "unit", "evidence_ids", "scope", "lower", "upper"}, exclude_unset=True
    )
    accepted.update(source="manual", reading_status="read")
    if change.action == "confirm":
        proposed = entry.get("proposed")
        if proposed and proposed["value"] is not None:
            if not (
                all(
                    same(proposed.get(k), accepted.get(k), change.field)
                    for k in ("value", "lower", "upper")
                )
                and change.unit == proposed.get("unit")
                and set(change.evidence_ids) <= set(proposed["evidence_ids"])
                and (change.field == "thread" or proposed["evidence_ids"][0] in change.evidence_ids)
                and (not change.scope or change.scope == proposed.get("scope"))
            ):
                raise invalid("Для отличающегося значения укажите исправление и его основание.")
            accepted = {**proposed, "evidence_ids": change.evidence_ids}
        elif (
            not same(change.value, entry["raw_value"], change.field)
            or change.unit != entry.get("unit")
            or change.lower is not None
            or change.upper is not None
        ):
            raise invalid("Новое значение требует ручного исправления с основанием.")
    entry.update(
        accepted=accepted,
        confirmed=True,
        reading_status="read",
        confirmed_by=current_user()["id"],
        confirmed_at=utc(datetime.now(UTC)),
    )


def _accept_group(field, change):
    if len(change.evidence_ids) != 1:
        raise invalid("Укажите одну выноску для каждого решения о резьбе.")
    source = change.evidence_ids[0]
    group = next((g for g in field["thread_groups"] if g["evidence_id"] == source), None)
    if not group:
        raise invalid("Выноска не относится к этой группе резьбовых отверстий.")
    if change.unit or change.scope or change.lower is not None or change.upper is not None:
        raise invalid("Для группы укажите только обозначение резьбы по выбранной выноске.")
    mark = stock.marking(change.value)
    if not mark or not change.value.startswith(("M", "М")):
        raise invalid("Проверьте размер и поле допуска резьбы. Например, М8-6Н.")
    if change.action == "correct" and not change.reason:
        raise invalid("Укажите причину исправления обозначения резьбы.")
    if change.action == "confirm" and mark != stock.marking(group["value"] or ""):
        raise invalid("Маркировка отличается от выноски. Укажите исправление и его основание.")
    group.update(
        value=change.value if change.action == "correct" else group["value"],
        confirmed=True,
        confirmed_by=current_user()["id"],
        confirmed_at=utc(datetime.now(UTC)),
    )
    thread_groups.summarize(field)


def apply(db, row, items):
    """Build the whole batch before saving it. A single invalid item rejects all decisions."""
    fields = ensure_fields(row)
    findings = deepcopy(row["findings"])
    issues = {f["id"]: f for f in findings}
    touched = set()
    group_ids = set()
    revised = []
    for change in items:
        issue = issues.get(change.finding_id)
        if change.finding_id and (not issue or (change.field and issue["field"] != change.field)):
            raise invalid("Замечание не относится к выбранному полю.")
        key = change.field or issue["field"]
        matches = [f for f in fields if f["field"] == key]
        if len(matches) > 1:
            matches = [f for f in matches if f.get("scope") == getattr(change, "scope", None)]
        if len(matches) != 1:
            raise invalid("Укажите одно решение на каждое поле карточки.")
        field = matches[0]
        grouped = field.get("thread_groups") and isinstance(change, ValueDecision)
        if key in touched and (not grouped or not group_ids):
            raise invalid("Укажите одно решение на каждое поле карточки.")
        touched.add(key)
        if change.evidence_ids:
            get_linked(db, row, change.evidence_ids)
        if grouped:
            if change.evidence_ids[0] in group_ids:
                raise invalid("Выноска уже есть в этом списке решений.")
            group = next(
                (g for g in field["thread_groups"] if g["evidence_id"] == change.evidence_ids[0]),
                None,
            )
            if group and stock.marking(change.value) != stock.marking(group["value"] or ""):
                revised.append(group)
            _accept_group(field, change)
            group_ids.add(change.evidence_ids[0])
        elif isinstance(change, ValueDecision):
            accept(field, change)
        else:
            if isinstance(change, Clarification) and change.assignee_id != current_user()["id"]:
                raise invalid("Получатель отсутствует в проекте.")
            if change.action == "dismiss":
                if not change.evidence_ids:
                    raise invalid("Укажите основание отклонения.")
                issue["state"] = "dismissed"
            else:
                issue["state"] = "open"
                field.update(confirmed=False, accepted=None, confirmed_by=None, confirmed_at=None)
                for g in field.get("thread_groups", []):
                    g.update(confirmed=False, confirmed_by=None, confirmed_at=None)
            issue["updated_at"] = utc(datetime.now(UTC))
    result = {"fields": fields, "findings": findings}
    if touched == {"thread"} and revised and row.get("plan_edit"):
        result["plan_edit"] = thread_groups.revised_plan(db, row, fields, revised)
    if "thread" in touched and (
        not group_ids or (row.get("tool_request") or {}).get("evidence_id") in group_ids
    ):
        result.update(tool_request=None, selected_tool=None)
    return result
