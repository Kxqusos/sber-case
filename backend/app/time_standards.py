"""Local, versioned time inputs. Examples and handbook rows are immutable references."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator
from sqlalchemy import text

from app import machining
from app.http import Access, Problem, command, missing, utc
from app.operations import OperationKind
from app.search import Identifier

router = APIRouter()


class TimeRule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: Literal[
        "basic", "auxiliary", "service", "rest", "service_rest", "setup", "finish", "setup_total"
    ]
    label: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$"
        ),
    ]
    value: machining.Measure
    unit: Literal["min", "percent"]
    source: machining.Source

    @model_validator(mode="after")
    def check_value(self):
        amount = Decimal(self.value)
        if self.category == "basic" and amount <= 0:
            raise ValueError
        if self.unit == "percent" and (
            self.category not in ("service", "rest", "service_rest") or amount > 100
        ):
            raise ValueError
        return self


class TimeStandardCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: OperationKind | None
    rule: TimeRule
    previous_id: Identifier | None = None


_EXAMPLES = (
    ("auxiliary", "Вспомогательное время", "0.5", "min"),
    ("service", "Обслуживание рабочего места", "5", "percent"),
    ("rest", "Отдых и личные надобности", "3", "percent"),
    ("setup", "Наладка", "8", "min"),
    ("finish", "Завершение работы с партией", "2", "min"),
)
_BASIC = {
    "preparation": ("Подготовка заготовки", "1"),
    "casting": ("Литьё", "1"),
    "turning": ("Точение", "1.5"),
    "milling": ("Фрезерование", "1"),
    "drilling": ("Сверление", "1.2"),
    "threading": ("Обработка резьбы", "1"),
    "finishing": ("Отделка и упрочнение", "1"),
    "inspection": ("Контроль", "1"),
}
_DEMO_SOURCE = "Условный учебный пример для демонстрации расчёта."

# Each triplet follows the handbook's machine capacity columns. The drill
# column describes the machine, not the current hole or the selected tool.
_BOOK = (
    (
        "turning",
        "service-rest",
        "Обслуживание и отдых, высота центров",
        ("6", "6.5", "7"),
        "6.1",
        214,
    ),
    (
        "drilling",
        "service-rest",
        "Вертикально- и радиально-сверлильные, мех. подача, Ømax сверления по паспорту",
        ("5.5", "6", "6.5"),
        "6.1",
        214,
    ),
    (
        "turning",
        "setup-centres",
        "В центрах, 2 инструмента, высота центров",
        ("6", "7", "8"),
        "6.3",
        215,
    ),
    (
        "turning",
        "setup-chuck",
        "Самоцентрирующий патрон, 2 инструмента, высота центров",
        ("7", "8", "12"),
        "6.3",
        216,
    ),
    (
        "drilling",
        "setup-table",
        "На столе без крепления, 1–5 инструментов, Ømax сверления по паспорту",
        ("3", "4", "5"),
        "6.4",
        216,
    ),
)


def _builtin(key, kind, category, label, value, unit, source=_DEMO_SOURCE, page=None):
    rule = TimeRule(category=category, label=label, value=value, unit=unit, source=source)
    return {
        "id": key,
        "series_id": key,
        "kind": kind,
        "version": 1,
        "rule": rule.model_dump(),
        "example": page is None,
        "page": page,
        "created_at": None,
    }


def _references():
    for kind, group, label, values, appendix, page in _BOOK:
        limits = (125, 200, 300) if kind == "turning" else (12, 50, 75)
        combined = group == "service-rest"
        for i, (limit, value) in enumerate(zip(limits, values, strict=True)):
            lower = f"св. {limits[i - 1]} " if i else ""
            yield _builtin(
                f"book-{kind}-{group}-{limit}",
                kind,
                "service_rest" if combined else "setup",
                f"{label} {lower}до {limit} мм вкл.",
                value,
                "percent" if combined else "min",
                f"Горбацевич, Шкред, 2007, прил. {appendix}, с. {page}",
                page,
            )
    for category, label, value, unit in _EXAMPLES:
        yield _builtin(f"demo-{category}", None, category, label, value, unit)
    for kind, (label, value) in _BASIC.items():
        yield _builtin(f"demo-basic-{kind}", kind, "basic", label, value, "min")


def _standard(row):
    return {
        "id": row["id"],
        "series_id": row["series_id"],
        "version": row["version"],
        "kind": row["kind"],
        "rule": row["rule"],
        "created_at": utc(row["created_at"]),
        "example": False,
        "page": None,
    }


def catalogue(db, project_id: str, kind: OperationKind | None = None) -> list[dict]:
    """Include older revisions so an operation can still resolve its pinned ID."""
    sql = "SELECT * FROM time_standards WHERE project_id=:project"
    params = {"project": project_id}
    if kind is not None:
        sql += " AND (kind IS NULL OR kind=:kind)"
        params["kind"] = kind
    sql += " ORDER BY created_at DESC, version DESC, id DESC"
    items = [_standard(row) for row in db.execute(text(sql), params).mappings()]
    items.extend(r for r in _references() if kind is None or r["kind"] in (None, kind))
    return items


@router.get("/time-standards", operation_id="listTimeStandards")
def list_time_standards(project_id: str, db: Access, kind: OperationKind | None = None):
    return {
        "items": catalogue(db, project_id, kind),
        "handbook_id": machining.handbook_id(db, project_id),
    }


@router.post("/time-standards", operation_id="createTimeStandard", status_code=201)
def create_time_standard(project_id: str, db: Access, request: Request, data: TimeStandardCreate):
    def execute():
        new_id = uuid4().hex
        series, version = new_id, 1
        if data.previous_id is not None:
            if any(row["id"] == data.previous_id for row in _references()):
                raise Problem(
                    422,
                    "invalid_field",
                    "Встроенные записи доступны только для чтения. Создайте свою запись.",
                )
            previous = (
                db.execute(
                    text("SELECT * FROM time_standards WHERE project_id=:project AND id=:id"),
                    {"project": project_id, "id": data.previous_id},
                )
                .mappings()
                .first()
            )
            if not previous:
                raise missing()
            if previous["kind"] != data.kind or previous["rule"]["category"] != data.rule.category:
                raise Problem(
                    422,
                    "invalid_field",
                    "Для другого вида операции или категории создайте отдельную запись.",
                )
            series, version = previous["series_id"], previous["version"] + 1
        # A stale or concurrent edit targets the same unique successor. Only
        # one insert wins and an idempotent retry still replays the original.
        row = (
            db.execute(
                text("""
                INSERT INTO time_standards(project_id,id,series_id,version,kind,rule)
                VALUES (:project,:id,:series,:version,:kind,:rule)
                ON CONFLICT (project_id,series_id,version) DO NOTHING RETURNING *
            """),
                {
                    "project": project_id,
                    "id": new_id,
                    "series": series,
                    "version": version,
                    "kind": data.kind,
                    "rule": data.rule.model_dump_json(),
                },
            )
            .mappings()
            .first()
        )
        if not row:
            raise Problem(
                409, "version_conflict", "У записи уже есть новая версия. Обновите справочник."
            )
        return 201, _standard(row), {}

    return command(db, request, data.model_dump(), execute)
