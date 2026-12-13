"""Transactional, operator-only publication of immutable reference documents."""

import argparse
import hashlib
import os
import sys
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.pdf import MAX_BYTES, InvalidDocument


def publish(data, filename, *, kind, suffix, prepare):
    from app.db import demo_mode, engine, storage
    from app.http import PROJECT, USER

    if not demo_mode:
        raise InvalidDocument("Команда доступна только на учебном стенде.")
    if not (
        0 < len(filename) <= 300
        and filename.isprintable()
        and filename.lower().endswith(suffix)
        and "/" not in filename
        and "\\" not in filename
        and 0 < len(data) <= MAX_BYTES
    ):
        raise InvalidDocument("Укажите допустимое имя файла без пути и размер до 50 МБ.")
    storage.mkdir(mode=0o700, parents=True, exist_ok=True)
    version = uuid4().hex
    source = storage / f"{version}{suffix}"
    preview = storage / f"{version}.png"
    digest = hashlib.sha256(data).hexdigest()
    params = {
        "project": PROJECT["id"],
        "kind": kind,
        "action": "import_" + kind,
        "doc": uuid4().hex,
        "ver": version,
        "file": filename,
        "hash": digest,
        "size": len(data),
        "author": USER["id"],
        "job": uuid4().hex,
    }
    # Create exclusively before entering cleanup scope; never unlink an earlier object.
    output = source.open("xb")
    published = False
    try:
        # Keep the transaction short: no parsing or rendering while the lock is held.
        with output as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        params["pages"] = prepare(source, preview)
        with engine.begin() as db:
            db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:hash, 0))"), params)
            existing = db.scalar(
                text("""SELECT version_id FROM documents
                    WHERE project_id=:project AND kind=:kind AND sha256=:hash"""),
                params,
            )
            if existing is None:
                db.execute(
                    text("""INSERT INTO documents(project_id,id,version_id,filename,sha256,size_bytes,
                            pages,uploaded_by,kind) VALUES (:project,:doc,:ver,:file,:hash,:size,:pages,:author,:kind)"""),
                    params,
                )
                db.execute(
                    text("""INSERT INTO jobs(project_id,id,version_id,status,attempt)
                            VALUES (:project,:job,:ver,'succeeded',1)"""),
                    params,
                )
                db.execute(
                    text("""INSERT INTO audit_events(request_id,project_id,user_id,action,object_id,version)
                            VALUES (:job,:project,:author,:action,:ver,1)"""),
                    params,
                )
        published = existing is None
        return (version, True) if published else (existing, False)
    finally:
        if not published:
            source.unlink(missing_ok=True)
            preview.unlink(missing_ok=True)


def run_cli(importer, default_name):
    parser = argparse.ArgumentParser(
        description="Импортировать справочный документ учебного проекта."
    )
    parser.add_argument("file", help="Путь к документу или - для чтения из stdin")
    parser.add_argument("--filename", help="Отображаемое имя документа")
    args = parser.parse_args()
    try:
        if args.file == "-":
            data = sys.stdin.buffer.read(MAX_BYTES + 1)
            name = args.filename or default_name
        else:
            path = Path(args.file)
            with path.open("rb") as f:
                data = f.read(MAX_BYTES + 1)
            name = args.filename or path.name
        version, created = importer(data, name)
    except InvalidDocument as exc:
        parser.exit(1, f"{exc}\n")
    except (OSError, SQLAlchemyError):
        parser.exit(1, "Проверьте доступность файла, диска и базы данных.\n")
    print("Импортирована версия" if created else "Уже существует версия", version)
