import json
from copy import deepcopy
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import Connection, text

from app import db as database
from app import operations, rules, stock, thread_groups
from app.documents import get_source
from app.drawing import check_variant
from app.http import CATALOG, Access, Limit, Problem, command, current_user, missing, paginate, utc

router = APIRouter()
Label = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=300, pattern="^[^\\x00]+$"),
]
Stage = Literal["draft", "processing", "review", "ready", "issued", "archived"]
BatchSize = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]


class InputField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(pattern="^[a-z][a-z0-9_]*$")
    raw_value: str | None = Field(max_length=4000, pattern="^[^\\x00]*$")
    unit: Label | None = None
    scope: Label | None = None
    evidence_ids: list[Label] | None = Field(default=None, min_length=1, max_length=24)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Label
    drawing_version_id: Label
    execution: Label
    figure: Label
    batch_size: BatchSize | None = None
    start_analysis: bool = Field(default=False, strict=True)
    catalog_snapshot_id: Label | None = None
    fields: list[InputField] = Field(default_factory=list, max_length=100)
    ruleset_id: None = None
    assignee_id: None = None
    tool_request: None = None


class Patch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Label | None = None
    execution: Label | None = None
    figure: Label | None = None
    batch_size: BatchSize | None = None
    tool_request: dict | None = None
    fields: list[InputField] | None = Field(default=None, max_length=100)


def summary(row):
    return {
        **{
            k: row[k]
            for k in (
                "id",
                "series_id",
                "revision",
                "version",
                "input_version",
                "stage",
                "sample",
                "name",
                "execution",
                "figure",
                "author_id",
                "assignee_id",
                "open_findings",
            )
        },
        "latest_job": row["latest_job"],
        "updated_at": utc(row["updated_at"]),
    }


def detail(row, *, viewer_id=None):
    card = summary(row)
    checked = row["stage"] in ("ready", "issued")
    card.update(
        drawing_version_id=row["drawing_version_id"],
        batch_size=row["batch_size"],
        plan_edit=row["plan_edit"],
        catalog_snapshot_id=row["catalog_snapshot_id"],
        ruleset_id="demo-rules" if checked else row.get("applied_ruleset"),
        fields=row["fields"],
        findings=list(row["findings"]),
        tool_request=row["tool_request"],
        selected_tool=row["selected_tool"],
        check_run_id=f"check-{row['id']}" if checked else row["check_run_id"],
        blockers=[] if checked else ["not_checked"],
        available_actions=[],
    )
    if not row["sample"]:
        actions = card["available_actions"]
        actions.append("history")
        if (row["plan_edit"] or {}).get("finalization"):
            return card
        owner = row["author_id"] == (viewer_id or current_user()["id"])
        if owner and row["stage"] == "processing":
            actions.append("manual_review")
        elif owner and row["stage"] in ("review", "draft") and not active(row):
            actions.extend(["edit", "extract", "manual_review", "export_draft"])
            if row["stage"] == "review":
                actions.extend(["decide", "check"])
                if row["catalog_snapshot_id"]:
                    actions.append("search_tool")
        if row["stage"] in ("review", "processing"):
            blockers = ["rules_unavailable"]
            blockers.extend(
                code for code in row.get("rule_blockers") or [] if code in rules.BLOCKERS
            )
            if row["open_findings"]:
                blockers.append("open_findings")
            if not row["fields"] or any(not f["confirmed"] for f in row["fields"]):
                blockers.append("unconfirmed_fields")
            if row["tool_request"] and not row["selected_tool"]:
                blockers.append("tool_selection_required")
            if active(row):
                blockers.append("job_pending")
            card["blockers"] = blockers
    if row["sample"]:
        for field in ("material", "length", "mass")[: row["open_findings"]]:
            card["findings"].append(
                {
                    "id": f"{row['id']}-{field}",
                    "code": "demo_review",
                    "field": field,
                    "state": "open",
                    "evidence_ids": [],
                    "basis": "drawing",
                    "message": "Архивная запись. Сверьте значение с источником.",
                    "blocking": True,
                    "updated_at": card["updated_at"],
                }
            )
        if row["stage"] == "issued":
            card.update(
                report_id="demo-report",
                content_url=(
                    f"/api/v1/projects/{row['project_id']}/cards/{row['id']}/reports/demo-report/content"
                ),
            )
    return card


def etag(row):
    return f'"{row["id"]}-v{row["version"]}"'


def snapshot(
    db: Connection, row, event_type="created", *, event=None, system=False, check_run=None
):
    # A worker has no browser session. Keep the author's view in the snapshot.
    # Reads of older versions explicitly remove all possible actions.
    data = detail(row, viewer_id=row["author_id"])
    actor = None if system else current_user()["id"]
    metadata = {"evidence_ids": [], **(event or {}), "event_type": event_type, "actor_id": actor}
    db.execute(
        text("""INSERT INTO card_versions(project_id,card_id,version,snapshot,event,check_run)
        VALUES (:project,:card,:version,:snapshot,:event,:run)"""),
        {
            "project": row["project_id"],
            "card": row["id"],
            "version": row["version"],
            "snapshot": json.dumps(data),
            "event": json.dumps(metadata),
            "run": json.dumps(check_run) if check_run else None,
        },
    )
    return data


def active(row):
    return (row["latest_job"] or {}).get("status") in ("queued", "running", "retry_wait")


def require_edit(row, request: Request, *, manual=False, reopen=False):
    if row["author_id"] != current_user()["id"]:
        raise Problem(403, "forbidden", "Вы не можете изменить эту карточку.")
    expected = request.headers.get("if-match")
    if not expected:
        raise Problem(428, "precondition_required", "Передайте метку актуальной версии.")
    if expected != etag(row):
        raise Problem(412, "version_conflict", "Карточка изменилась. Сравните изменения.")
    if row["sample"] or row["stage"] not in ("draft", "review", "processing"):
        raise Problem(409, "invalid_stage", "Доступен только просмотр.")
    if (row["plan_edit"] or {}).get("finalization") and not reopen:
        raise Problem(409, "invalid_stage", "Маршрут зафиксирован. Сначала верните его в работу.")
    if active(row) and not (manual and row["latest_job"]["type"] == "extract"):
        raise Problem(409, "job_pending", "Дождитесь завершения задания.")


def _plan_inputs(fields):
    """Compare drawing values and links independently of reviewer, timestamp or approval."""
    data = {}
    for field in fields:
        if groups := field.get("thread_groups"):
            # Confirming a reading does not change the surface or invalidate
            # manually planned steps. An actual correction still does.
            data[field["field"], field.get("scope")] = (
                field.get("raw_value"),
                tuple(
                    (g["evidence_id"], stock.marking(g["value"] or "") or g["value"])
                    for g in groups
                ),
            )
            continue
        reading = (field.get("accepted") if field["confirmed"] else field.get("proposed")) or {}
        if not (field.get("raw_value") or field.get("evidence_ids") or reading):
            continue
        data[field["field"], field.get("scope")] = (
            field.get("raw_value"),
            field.get("unit"),
            field.get("evidence_ids") or [],
            reading.get("value", field.get("raw_value")),
            reading.get("unit", field.get("unit")),
            reading.get("lower"),
            reading.get("upper"),
            reading.get("scope") or field.get("scope"),
            reading.get("evidence_ids") or field.get("evidence_ids") or [],
        )
    return data


def _invalidate_plan(row, state, event_type):
    """Keep earlier snapshots intact, including their original machine references."""
    plan = row["plan_edit"]
    if not plan:
        return None
    if row["execution"] != state["execution"] or row["figure"] != state["figure"]:
        state["plan_edit"] = None
        return "Изменено исполнение или рисунок. Прежний маршрут сохранён в истории."

    def confirmed(fields):
        return {(f["field"], f.get("scope")) for f in fields if f["confirmed"]}

    def blockers(findings):
        return {f["id"] for f in findings if f["state"] == "open" and f.get("blocking")}

    before, after = _plan_inputs(row["fields"]), _plan_inputs(state["fields"])
    changed = {key[0] for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    changed.update(key[0] for key in confirmed(row["fields"]) - confirmed(state["fields"]))
    reopened = blockers(state["findings"]) - blockers(row["findings"])
    changed.update(f.get("field") for f in state["findings"] if f.get("id") in reopened)
    if plan.get("engineering") and (changed or event_type == "extraction_completed"):
        # A chain can span several operations. Never retain its dimensions or time
        # against a superseded drawing. Sources remain in the previous version.
        steps = []
        for step in plan["operations"]:
            cleared = {**step, "machine": None, "tools": []}
            for name in ("transition_basis", "transition_time_min", "calculation", "timing"):
                cleared.pop(name, None)
            steps.append(cleared)
        state["plan_edit"] = {
            "equipment_version_id": plan["equipment_version_id"],
            "operations": steps,
        }
        return "Изменились данные чертежа. Прежняя геометрия, назначения и расчёты сохранены в истории."
    if event_type != "extraction_completed" and changed == {"thread"}:
        # Selecting one callout must not discard a previously planned turning
        # or milling step. Only the threading setup depends on this decision.
        thread = next((f for f in state["fields"] if f["field"] == "thread"), {})
        reading = (
            thread.get("accepted") if thread.get("confirmed") else thread.get("proposed")
        ) or {}
        ambiguous = not reading.get("value") or len(reading.get("evidence_ids", [])) != 1
        previous = operations.thread_text(not ambiguous)
        steps = []
        for step in plan["operations"]:
            if step["kind"] == "threading":
                step = {**step, "machine": None, "tools": []}
                step.pop("timing", None)
                if step["id"].startswith("auto-") and all(
                    step[k] == v for k, v in previous.items()
                ):
                    step.update(operations.thread_text(ambiguous))
            steps.append(step)
        if steps != plan["operations"]:
            state["plan_edit"] = {**plan, "operations": steps}
            return "Изменена выноска. Проверьте назначения и нормы времени резьбовых операций."
        return None
    if not any(
        step["machine"] or step.get("tools") or step.get("calculation") or step.get("timing")
        for step in plan["operations"]
    ):
        return None
    if event_type == "extraction_completed" or changed:
        steps = []
        for step in plan["operations"]:
            cleared = {**step, "machine": None, "tools": []}
            cleared.pop("calculation", None)
            cleared.pop("timing", None)
            steps.append(cleared)
        state["plan_edit"] = {
            **plan,
            "operations": steps,
        }
        return "Данные чертежа обновлены. Назначения станков, инструмента, расчёты и нормы времени сняты. Порядок операций сохранён."
    return None


def save_version(
    db, row, changes, event_type, *, inputs=False, event=None, system=False, check_run=None
):
    """Update a locked current row and append its immutable representation together."""
    state = {**row, **changes}
    if "plan_edit" not in changes:
        note = _invalidate_plan(row, state, event_type)
        if note:
            event = {"reason": note, **(event or {})}
        if state["plan_edit"] and (note or row["batch_size"] != state["batch_size"]):
            from app import timing

            # Refresh only the new version, including any unaffected operations
            # after a thread callout change. Never modify a shared snapshot.
            state["plan_edit"] = deepcopy(state["plan_edit"])
            timing.refresh(state["plan_edit"], state["batch_size"])
    for key in (
        "fields",
        "latest_job",
        "findings",
        "selected_tool",
        "tool_request",
        "plan_edit",
        "surface_marks",
    ):
        if state[key] is not None:
            state[key] = json.dumps(state[key])
    state["delta"] = int(inputs)
    state["count"] = sum(f["state"] == "open" for f in changes.get("findings", row["findings"]))
    updated = (
        db.execute(
            text("""UPDATE cards SET
        stage=:stage, name=:name, execution=:execution, figure=:figure, batch_size=:batch_size,
        latest_job=:latest_job, fields=:fields, findings=:findings, open_findings=:count,
        selected_tool=:selected_tool, tool_request=:tool_request, check_run_id=:check_run_id,
        plan_edit=:plan_edit, surface_marks=:surface_marks,
        version=version+1,input_version=input_version+:delta,updated_at=clock_timestamp()
        WHERE project_id=:project_id AND id=:id AND version=:version RETURNING *"""),
            state,
        )
        .mappings()
        .one()
    )
    if check_run:
        statuses = {entry["status"] for entry in check_run["results"] if entry.get("rule_code")}
        updated = {
            **updated,
            "applied_ruleset": check_run["ruleset_id"],
            "rule_blockers": [
                code for code in rules.BLOCKERS if code.removeprefix("rule_") in statuses
            ],
        }
    elif updated["check_run_id"] and updated["check_run_id"] == row["check_run_id"]:
        # A PDF job or display-name change preserves the exact previous run.
        updated = {
            **updated,
            "applied_ruleset": row.get("applied_ruleset"),
            "rule_blockers": row.get("rule_blockers"),
        }
    snapshot(db, updated, event_type, event=event, system=system, check_run=check_run)
    return updated


@router.get("/cards", operation_id="listCards")
def cards(
    project_id: str,
    db: Access,
    limit: Limit = 25,
    cursor: str | None = None,
    q: Label | None = None,
    stage: Stage | None = None,
    author_id: Label | None = None,
    assignee_id: Label | None = None,
):
    query = """SELECT c.* FROM cards c WHERE c.project_id=:project
        AND NOT EXISTS (
            SELECT FROM registry_hidden_cards h
            WHERE h.project_id=c.project_id AND h.card_id=c.id
        )"""
    if not database.demo_seed:
        query += " AND NOT c.sample"
    params = {"project": project_id}
    for key, value in (("stage", stage), ("author_id", author_id), ("assignee_id", assignee_id)):
        if value is not None:
            query += f" AND {key}=:{key}"
            params[key] = value
    if q is not None:
        # PostgreSQL with the C locale only lowercases ASCII.
        upper = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"
        query += """ AND (strpos(translate(lower(name),:upper,:lower),:name)>0
                        OR strpos(series_id,:number)>0)"""
        params.update(
            upper=upper, lower=upper.lower(), name=q.lower(), number=q.lower().replace("пр-", "pr-")
        )

    def current_summary(row):
        if any(f.get("field") == "thread" and f["state"] == "open" for f in row["findings"]):
            row = thread_groups.materialize(db, row)
        return summary(row)

    return paginate(db, query, params, limit, cursor, current_summary)


def merge_inputs(db, row, fields, patch):
    from app.evidence import get_linked

    entries = {(f["field"], f.get("scope")): f for f in fields}
    seen = set()
    changed = set()
    for raw in patch:
        key = raw["field"], raw.get("scope")
        if key in seen:
            raise Problem(422, "invalid_field", "Поле в одной области указано несколько раз.")
        seen.add(key)
        if raw.get("evidence_ids"):
            get_linked(db, row, raw["evidence_ids"])
        previous = entries.get(key, {})
        original = {
            k: previous[k]
            for k in ("field", "raw_value", "scope", "unit", "evidence_ids")
            if k in previous
        }
        current = original | raw
        if current == original:
            continue
        if not current.get("evidence_ids"):
            current.pop("evidence_ids", None)
        for k in ("proposed", "reading_status", "thread_groups"):
            if k in previous:
                current[k] = deepcopy(previous[k])
        for group in current.get("thread_groups", []):
            group.update(confirmed=False, confirmed_at=None, confirmed_by=None)
        entries[key] = {**current, "confirmed": False}
        changed.add(key[0])
    if len(entries) > 100:
        raise Problem(422, "invalid_field", "Превышено допустимое число полей.")
    return list(entries.values()), changed


@router.post("/cards", operation_id="createCard", status_code=201)
def create(project_id: str, db: Access, request: Request, draft: Draft):
    document = get_source(db, project_id, draft.drawing_version_id)
    if document.get("kind", "drawing") != "drawing":
        raise Problem(422, "invalid_document", "Выберите чертёж детали.")
    if draft.catalog_snapshot_id not in (None, CATALOG["id"]):
        raise missing()

    def execute():
        check_variant(document["drawing_layout"], draft.execution, draft.figure)
        fields = merge_inputs(
            db,
            {**draft.model_dump(), "project_id": project_id},
            [],
            [item.model_dump(exclude_unset=True) for item in draft.fields],
        )[0]
        number = db.scalar(text("SELECT nextval('series_number')"))
        params = {
            **draft.model_dump(),
            "id": uuid4().hex,
            "series": f"pr-{number:03}",
            "project": project_id,
            "user": current_user()["id"],
            "fields": json.dumps(fields),
        }
        row = (
            db.execute(
                text("""INSERT INTO cards(project_id,id,series_id,name,execution,figure,
            author_id,drawing_version_id,catalog_snapshot_id,fields,batch_size)
            VALUES (:project,:id,:series,:name,:execution,:figure,
                :user,:drawing_version_id,:catalog_snapshot_id,:fields,:batch_size) RETURNING *"""),
                params,
            )
            .mappings()
            .one()
        )
        snapshot(db, row)
        if draft.start_analysis:
            from app.review import enqueue

            # Keep both versions and the first-page job in the create transaction.
            enqueue(
                db,
                row,
                "extract",
                "extraction_started",
                {},
                regions=[{"page": 1, "bbox": [0, 0, 1, 1]}],
            )
            row = get_row(db, project_id, row["id"])
        body = {
            k: row[k] for k in ("id", "series_id", "revision", "version", "input_version", "stage")
        }
        return 201, body, {"ETag": etag(row), "Location": f"{request.url.path}/{row['id']}"}

    # Preserve the command fingerprint of clients that predate automatic analysis.
    payload = draft.model_dump()
    if not draft.start_analysis:
        del payload["start_analysis"]
    if draft.batch_size is None:
        del payload["batch_size"]
    return command(db, request, payload, execute)


def get_row(db: Connection, project: str, id: str, *, lock=False):
    query = """SELECT c.*,d.drawing_layout, v.snapshot->>'ruleset_id' AS applied_ruleset,
                      v.snapshot->'blockers' AS rule_blockers FROM cards c
           JOIN documents d ON c.project_id=d.project_id AND c.drawing_version_id=d.version_id
           LEFT JOIN card_versions v ON v.project_id=c.project_id AND v.card_id=c.id AND v.version=c.version
           WHERE c.project_id=:project AND c.id=:id"""
    if lock:
        query += " FOR UPDATE OF c"
    row = db.execute(text(query), {"project": project, "id": id}).mappings().first()
    if not row:
        raise missing()
    return thread_groups.materialize(db, row)


@router.get("/cards/{card_id}", operation_id="getCard")
def card(project_id: str, card_id: str, db: Access, response: Response):
    row = get_row(db, project_id, card_id)
    response.headers["ETag"] = etag(row)
    return detail(row)


@router.get("/cards/{card_id}/versions/{version}", operation_id="getCardVersion")
def historical_card(project_id: str, card_id: str, version: Annotated[int, Path(ge=1)], db: Access):
    data = db.scalar(
        text("""SELECT snapshot FROM card_versions
        WHERE project_id=:project AND card_id=:card AND version=:version"""),
        {"project": project_id, "card": card_id, "version": version},
    )
    if not data:
        raise missing()
    return {**data, "available_actions": []}


@router.patch("/cards/{card_id}", operation_id="updateCard")
def change(project_id: str, card_id: str, db: Access, request: Request, patch: Patch):
    changes = patch.model_dump(exclude_unset=True)
    if not changes or any(
        v is None and k not in ("tool_request", "batch_size") for k, v in changes.items()
    ):
        raise Problem(422, "invalid_field", "Укажите изменённые значения карточки.")
    current = get_row(db, project_id, card_id, lock=True)

    def execute():
        require_edit(current, request)
        modified = changes.copy()
        # Batch size is planning context. Editing it increments version only,
        # preserving the checked drawing inputs and the independent tool request.
        inputs = any(modified.get(k, current[k]) != current[k] for k in ("execution", "figure"))
        if "tool_request" in modified:
            from app.inventory import validate_request

            if len(modified) > 1:
                raise Problem(422, "invalid_field", "Сохраните заявку отдельно от реквизитов.")
            tool = validate_request(db, current, modified["tool_request"])
            inputs = tool != current["tool_request"]
            modified["tool_request"] = tool
            if inputs:
                modified.update(selected_tool=None, check_run_id=None)
        elif inputs:
            check_variant(
                current["drawing_layout"],
                changes.get("execution", current["execution"]),
                changes.get("figure", current["figure"]),
            )
            # Raw draft values survive. Proposals and approvals refer to the former figure.
            modified.update(
                fields=[
                    {
                        **{k: f[k] for k in ("field", "raw_value", "scope", "unit") if k in f},
                        "confirmed": False,
                    }
                    for f in current["fields"]
                ],
                tool_request=None,
                selected_tool=None,
                check_run_id=None,
                findings=[],
                latest_job=None,
                surface_marks=None,
            )
        if "fields" in changes:
            from app.inspection import compare

            previous = modified.get("fields") if inputs else current["fields"]
            state = {**current, **modified}
            merged, touched = merge_inputs(db, state, previous, changes["fields"])
            modified["fields"] = merged
            if touched:
                inputs = True
                issues = [f for f in state["findings"] if f["field"] not in touched]
                for field in merged:
                    prop = field.get("proposed")
                    if prop and field["field"] in touched:
                        reading = {**prop, "field": field["field"]}
                        issue = compare(
                            field, reading, prop["evidence_ids"], current["version"] + 1
                        )
                        if issue:
                            issues.append(issue)
                modified.update(check_run_id=None, findings=issues)
                if "thread" in touched:
                    modified.update(selected_tool=None, tool_request=None)
        updated = save_version(db, current, modified, "updated", inputs=inputs)
        return 200, detail(updated), {"ETag": etag(updated)}

    return command(db, request, changes, execute)
