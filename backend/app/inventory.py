"""Publish the demo warehouse once. Revalidate each selection against immutable rows."""

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import stock
from app.cards import Label, get_row, require_edit
from app.db import demo_mode, engine
from app.evidence import get_linked
from app.http import (
    CATALOG,
    PROJECT,
    Access,
    Limit,
    Problem,
    command,
    current_user,
    fingerprint,
    missing,
    utc,
)

router = APIRouter()
SNAPSHOT = CATALOG["id"]
ROWS = """SELECT * FROM inventory_rows WHERE project_id=:project AND snapshot_id=:snapshot"""
Quantity = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,14}$", strict=True)]


class ToolBase(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    evidence_id: Label
    catalog_snapshot_id: Label
    unit: Literal["pcs", "set"]


class ToolRequest(ToolBase):
    kind: Literal["tap"]
    marking: Label
    quantity: Quantity | None = None


class Selection(ToolBase):
    row_id: Label
    quantity: Quantity
    confirmed: bool


def import_snapshot(db, data: bytes, as_of: date) -> int:
    """One transaction, including revision and hash. Zero rows written on replay."""
    if not demo_mode or as_of.isoformat() != CATALOG["as_of"]:
        raise stock.InvalidInventory("Проверьте разрешение на импорт склада и дату снимка.")
    params = {"project": PROJECT["id"], "snapshot": SNAPSHOT}
    digest = hashlib.sha256(data).hexdigest()
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:snapshot, 0))"), params)
    existing = db.scalar(
        text("""
        SELECT sha256 FROM inventory_snapshots WHERE project_id=:project AND id=:snapshot
    """),
        params,
    )
    if existing is not None:
        if existing == digest:
            return 0
        raise stock.InvalidInventory("Снимок уже опубликован. Замена его данных запрещена.")
    rows = stock.parse_inventory(data, as_of)
    db.execute(
        text("""
        INSERT INTO inventory_snapshots (project_id,id,sha256,as_of,row_count)
        VALUES (:project,:snapshot,:hash,:as_of,:count)
    """),
        {**params, "hash": digest, "as_of": as_of, "count": len(rows)},
    )
    insert = text("""
        INSERT INTO inventory_rows
          (project_id,snapshot_id,row_number,raw_name,normalized,unit,available,attributes)
        VALUES (:project,:snapshot,:row_number,:raw_name,:normalized,:unit,:available,:attributes)
    """)
    for start in range(0, len(rows), 1000):
        db.execute(
            insert,
            [
                {**params, **row, "attributes": json.dumps(row["attributes"])}
                for row in rows[start : start + 1000]
            ],
        )
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description="Загрузить снимок склада.")
    parser.add_argument("file", help="Путь к XLSX или - для чтения из stdin")
    parser.add_argument("--as-of", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    try:
        if args.file == "-":
            data = sys.stdin.buffer.read(stock.MAX_BYTES + 1)
        else:
            with Path(args.file).open("rb") as file:
                data = file.read(stock.MAX_BYTES + 1)
        with engine.begin() as db:
            count = import_snapshot(db, data, args.as_of)
    except stock.InvalidInventory as exc:
        parser.exit(1, f"{exc}\n")
    except (OSError, SQLAlchemyError):
        parser.exit(1, "Проверьте доступ к файлу и базе данных. Снимок не изменён.\n")
    print(f"Загружено строк — {count}." if count else "Этот снимок уже загружен.")


def metadata(db, project, id):
    if id != SNAPSHOT:
        raise missing()
    row = (
        db.execute(
            text("""
        SELECT as_of,row_count,updated_at FROM inventory_snapshots
        WHERE project_id=:project AND id=:snapshot
    """),
            {"project": project, "snapshot": id},
        )
        .mappings()
        .first()
    )
    if not row:
        return CATALOG
    return {
        **CATALOG,
        "as_of": row["as_of"].isoformat(),
        "row_count": row["row_count"],
        "importer_version": "xlsx-1",
        "updated_at": utc(row["updated_at"]),
    }


@router.get("/catalog-snapshots", operation_id="listCatalogSnapshots")
def snapshots(project_id: str, db: Access, limit: Limit = 25, cursor: str | None = None):
    if cursor:
        raise Problem(400, "invalid_request", "Сбросьте фильтры и повторите поиск.")
    published = metadata(db, project_id, SNAPSHOT)
    return {"items": [published] if published["row_count"] else [], "next_cursor": None}


@router.get("/catalog-snapshots/{id}", operation_id="getCatalogSnapshot")
def catalog(project_id: str, id: str, db: Access):
    return metadata(db, project_id, id)


def present(row):
    number = row["row_number"]
    return {
        "row_id": f"r{number}",
        "row_number": number,
        "evidence_id": f"stock-{number}",
        "raw_name": row["raw_name"],
        "unit": row["unit"],
        "available": format(row["available"], "f"),
    }


@router.get("/catalog-snapshots/{id}/rows", operation_id="listCatalogRows")
def list_rows(
    project_id: str,
    id: str,
    db: Access,
    limit: Limit = 25,
    cursor: str | None = None,
    sheet: Label | None = None,
    row_number: Annotated[int | None, Query(ge=1, le=2_147_483_647)] = None,
    q: Label | None = None,
):
    metadata(db, project_id, id)
    if sheet is not None and sheet != stock.SHEET:
        return {"items": [], "next_cursor": None}
    params = {"project": project_id, "snapshot": id, "limit": limit + 1}
    query = ROWS
    if row_number is not None:
        query += " AND row_number=:row_number"
        params["row_number"] = row_number
    if q is not None:
        query += " AND strpos(normalized,:q)>0"
        params["q"] = stock.normalize(q)
    signature = fingerprint(params)
    if cursor is not None:
        if not re.fullmatch(signature + r"-[1-9][0-9]{0,5}", cursor):
            raise Problem(400, "invalid_request", "Сбросьте фильтры и повторите поиск.")
        query += " AND row_number>:after"
        params["after"] = int(cursor.split("-")[1])
    rows = db.execute(text(query + " ORDER BY row_number LIMIT :limit"), params).mappings().all()
    after = f"{signature}-{rows[limit - 1]['row_number']}" if len(rows) > limit else None
    items = []
    for row in rows[:limit]:
        item = present(row)
        item.update(
            id=item.pop("row_id"),
            sheet=stock.SHEET,
            catalog_snapshot_id=id,
            attributes=row["attributes"],
        )
        items.append(item)
    return {"items": items, "next_cursor": after}


def fetch_row(db, project, id, prefix):
    if not re.fullmatch(prefix + r"[1-9][0-9]{0,5}", id):
        raise missing()
    number = int(id.removeprefix(prefix))
    row = (
        db.execute(
            text(ROWS + " AND row_number=:number"),
            {"project": project, "snapshot": SNAPSHOT, "number": number},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise missing()
    return row


def row_evidence(db, project_id, id):
    row = fetch_row(db, project_id, id, "stock-")
    number = row["row_number"]
    snapshot = metadata(db, project_id, SNAPSHOT)
    return {
        "id": id,
        "document_version_id": snapshot["document_version_id"],
        "address": {
            "type": "sheet",
            "sheet": stock.SHEET,
            "row_from": number,
            "row_to": number,
            "column_from": "A",
            "column_to": "B",
        },
        "raw_text": f"{row['raw_name']}\t{row['available']:f}",
        "updated_at": snapshot["updated_at"],
    }


def check_request(db, card, data):
    if data.catalog_snapshot_id != card["catalog_snapshot_id"]:
        raise Problem(422, "invalid_snapshot", "Снимок не связан с карточкой.")
    get_linked(db, card, [data.evidence_id])
    snapshot = metadata(db, card["project_id"], data.catalog_snapshot_id)
    if not snapshot["row_count"]:
        raise Problem(422, "inventory_unavailable", "Снимок склада ещё не загружен.")
    target = stock.marking(data.marking)
    if target is None:
        raise Problem(422, "invalid_marking", "Укажите размер и поле допуска, например М5-6Н.")
    return target, snapshot


def validate_request(db, current, raw):
    if raw is None:
        return None
    try:
        data = ToolRequest.model_validate(raw)
    except ValidationError:
        raise Problem(422, "invalid_field", "Проверьте параметры заявки.") from None
    check_request(db, current, data)
    return data.model_dump()


@router.post("/cards/{card_id}/tool-search", operation_id="searchTools")
def search(project_id: str, card_id: str, db: Access, data: ToolRequest):
    card = get_row(db, project_id, card_id)
    target, snapshot = check_request(db, card, data)
    buckets = {"matches": [], "clarify": [], "excluded": []}
    rows = db.execute(
        text(ROWS + " AND attributes->>'kind'='tap' ORDER BY row_number"),
        {"project": project_id, "snapshot": snapshot["id"]},
    ).mappings()
    for row in rows:
        classified = stock.classify(row, target, data.unit, data.quantity)
        if classified:
            bucket, fields = classified
            buckets[bucket].append({**present(row), **fields})
    return {
        **buckets,
        "catalog_snapshot_id": snapshot["id"],
        "as_of": snapshot["as_of"],
        "sheet": stock.SHEET,
        "unit": data.unit,
        "selection_confirmed": False,
    }


@router.put("/cards/{card_id}/tool-selection", operation_id="selectTool", status_code=202)
def select_tool(project_id: str, card_id: str, db: Access, request: Request, data: Selection):
    from app.review import enqueue_check

    card = get_row(db, project_id, card_id, lock=True)

    def execute():
        require_edit(card, request)
        if card["stage"] != "review" or not data.confirmed:
            raise Problem(422, "invalid_field", "Подтвердите выбор в режиме сверки.")
        # Never trust a previous search response. The accepted callout owns the marking.
        thread = None
        for field in card["fields"]:
            if field["field"] != "thread":
                continue
            if groups := field.get("thread_groups"):
                thread = next(
                    (
                        group
                        for group in groups
                        if group["confirmed"] and group["evidence_id"] == data.evidence_id
                    ),
                    None,
                )
            elif field["confirmed"] and field["accepted"]["evidence_ids"] == [data.evidence_id]:
                thread = field["accepted"]
            if thread:
                break
        if not thread:
            raise Problem(422, "invalid_evidence", "Сначала подтвердите выбранную выноску резьбы.")
        try:
            tool = ToolRequest(
                kind="tap",
                marking=thread["value"],
                **data.model_dump(exclude={"row_id", "confirmed"}),
            )
        except ValidationError:
            raise Problem(
                422, "invalid_marking", "Уточните маркировку резьбы на чертеже."
            ) from None
        target, _ = check_request(db, card, tool)
        row = fetch_row(db, project_id, data.row_id, "r")
        result = stock.classify(row, target, data.unit, data.quantity)
        if not result or result[0] != "matches" or result[1]["quantity_check"] != "sufficient":
            raise Problem(
                422, "invalid_selection", "Проверьте маркировку, единицу и остаток позиции."
            )
        selected = {
            "selection": data.model_dump(),
            "confirmed_by": current_user()["id"],
            "confirmed_at": utc(datetime.now(UTC)),
            "available": format(row["available"], "f"),
            "raw_name": row["raw_name"],
        }
        unit = "шт." if data.unit == "pcs" else "компл."
        return enqueue_check(
            db,
            card,
            changes={"tool_request": tool.model_dump(), "selected_tool": selected},
            event={
                "evidence_ids": [data.evidence_id, f"stock-{row['row_number']}"],
                "reason": f"{stock.SHEET}, строка {row['row_number']} · "
                f"Потребность {data.quantity} {unit} · Остаток {row['available']:f} {unit}",
            },
        )

    return command(db, request, data.model_dump(), execute)


if __name__ == "__main__":
    main()
