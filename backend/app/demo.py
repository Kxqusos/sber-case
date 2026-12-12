"""Opt-in local fixtures. These rows never represent an engineering approval."""

import hashlib
from datetime import datetime

from sqlalchemy import text

from app.cards import snapshot
from app.db import engine, storage
from app.http import CATALOG, PROJECT, USER
from app.pdf import make_sample, render_preview

SAMPLES = [
    (23, "Вал 2", "02", "review", "12T10:34"),
    (22, "Корпус 2", "Базовое", "draft", "11T17:20"),
    (21, "Корпус 1", "Базовое", "issued", "11T15:48"),
    (20, "Вал 2", "03", "ready", "11T14:23"),
    (19, "Вал 1", "01", "issued", "10T16:52"),
    (18, "Вал 2", "01", "archived", "10T12:07"),
]


def seed():
    with engine.begin() as db:
        db.execute(text("SELECT pg_advisory_xact_lock(13381)"))
        for number, name, execution, stage, stamp in SAMPLES:
            card_id = f"demo-{number:03}"
            if db.scalar(
                text("SELECT 1 FROM cards WHERE project_id=:project AND id=:id"),
                {"project": PROJECT["id"], "id": card_id},
            ):
                continue
            version = f"{card_id}-v1"
            source = storage / f"{version}.pdf"
            make_sample(source, f"TRAINING DRAWING {number}")
            render_preview(source, storage / f"{version}.png")
            if stage == "issued":
                make_sample(
                    storage / f"{card_id}-report.pdf",
                    f"SAMPLE ONLY / NOT FOR PRODUCTION / {number}",
                )
            params = {
                "project": PROJECT["id"],
                "doc": f"{card_id}-doc",
                "ver": version,
                "catalog": CATALOG["id"],
                "name": name,
                "file": f"{name} (демо {number}).pdf",
                "hash": hashlib.sha256(source.read_bytes()).hexdigest(),
                "size": source.stat().st_size,
                "author": USER["id"],
                "job": f"{card_id}-import",
                "id": card_id,
                "series": f"pr-{number:03}",
                "execution": execution,
                "stage": stage,
                "count": 3 if stage == "review" else 0,
                "date": datetime.fromisoformat(f"2026-12-{stamp}:00+03:00"),
            }
            db.execute(
                text("""INSERT INTO documents(project_id,id,version_id,filename,sha256,size_bytes,
                pages,uploaded_by,created_at) VALUES (:project,:doc,:ver,:file,:hash,:size,1,:author,:date)"""),
                params,
            )
            db.execute(
                text("""INSERT INTO jobs(project_id,id,version_id,status,attempt,updated_at)
                VALUES (:project,:job,:ver,'succeeded',1,:date)"""),
                params,
            )
            row = (
                db.execute(
                    text("""INSERT INTO cards(project_id,id,series_id,stage,name,execution,
                figure,author_id,drawing_version_id,catalog_snapshot_id,updated_at,open_findings,sample)
                VALUES (:project,:id,:series,:stage,:name,:execution,'1',:author,:ver,
                :catalog,:date,:count,true) RETURNING *"""),
                    params,
                )
                .mappings()
                .one()
            )
            snapshot(db, row)
