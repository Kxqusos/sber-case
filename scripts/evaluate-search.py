"""AT-22: compare the top five source locations, without generation or indexing.

Run with backend/.venv/bin/python and --split dev, then freeze the configuration
before --split check. Only the operator's pre-indexed five-PDF demo is accepted.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "docs" / "architecture" / "eval"
sys.path.insert(0, str(ROOT / "backend"))
MODES = ("text", "vector", "hybrid")
TOP = 5
# Prevent a matching filename or another revision from being scored as a control.
DOCUMENTS = {
    "8272b77318e5cd7ce2d8ba6bf9c30f19379553b08b87a5929d8fb8e8db608454": "Вал 1",
    "fa713629a8464436d58ae8a2fba3c4d300ff2f880c1c79cfd69813504208e99c": "Вал 2",
    "54efa302991047b2ccc5dd3ea42f95cc4873bc7b12082179c339a1d3c884246b": "Корпус 1",
    "afef51489e20e5b8c8d040d1462dc1fe7d2b95cd813cc101436afd46f4575280": "Корпус 2",
    "24d751033fabab8f217e61f87d928c6506378d22c43b9f02e13ad478594bce7d": "Оборудование",
}


def suite(split):
    questions, references = {}, {}
    for file in ("queries", "expected"):
        for line in (SUITE / f"{file}.jsonl").read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            if file == "queries":
                questions[item["id"]] = item["question"]
            elif item["split"] == split and item["path"] == "rag":
                # Discard answer text entirely. Never pass references to retrieval.
                references[item["id"]] = item["required"]
    ids = (
        [f"D{i:02}" for i in range(1, 5)]
        if split == "dev"
        else [f"E{i:02}" for i in range(1, 13)]
    )
    if set(references) != set(ids) or set(ids) - questions.keys():
        raise SystemExit("Нарушена комплектность выбранной серии AT-22.")
    return [(qid, questions[qid], references[qid]) for qid in ids]


def matches(qid, section, item):
    """Match the printed section, never the numerical answer or a retrieval score."""
    meta, kind = item["metadata"], item["kind"]
    if section.startswith("таблица исполнений"):
        if section == "таблица исполнений":
            expected = {"D01": "00", "D04": "01"}[qid]
        else:
            expected = section.split("/-")[1]
        return kind == "variant" and item["execution"] == expected
    if section.startswith("требования/"):
        clause = section.split("/")[1]
        return (
            kind == "requirement"
            and meta.get("clause") == clause.rstrip("б")
            and (
                not clause.endswith("б")
                or re.search(r"(?<!\w)б\)", item["text"], re.IGNORECASE)
            )
        )
    if section == "основная надпись":
        return kind == "title" and bool(
            meta.get("material" if qid == "E07" else "mass")
        )
    if section.endswith("/длина"):
        return (
            kind == "dimension"
            and meta.get("field") == "length"
            and item["figure"] == section[4:-6]
        )
    if section.endswith("/выноски М5"):
        return kind == "thread" and re.search(
            r"(?<!\w)[MМ]5(?!\d|[,.]\d)", item["text"], re.IGNORECASE
        )
    if section.startswith("стр."):
        page, _, tail = section.partition("/")
        if item["address"]["page"] != int(page[4:]):
            return False
        if tail == "масса отливок":
            return (
                kind == "equipment_paragraph"
                and "min_casting_kg" in meta
                and "max_casting_kg" in meta
            )
        table, number = tail.split("/")
        return (
            kind == "equipment_row"
            and meta.get("table") == table[5:]
            and meta.get("row_number") == number
        )
    raise ValueError("Unknown source section")


def ranks(qid, required, items, names):
    result = {}
    for source in required:
        name, section = source.split("/", 1)
        if name not in names.values():
            result[source] = "absent_from_index"
            continue
        needed = 2 if qid == "D03" else 1
        found = {}
        for rank, item in enumerate(items[:TOP], 1):
            if names[item["document_version_id"]] != name or not matches(
                qid, section, item
            ):
                continue
            address = item["address"]
            found.setdefault((address["page"], tuple(address["bbox"])), rank)
            if len(found) == needed:
                break
        result[source] = list(found.values()) + [None] * (needed - len(found))
    return result


def query(db, retrieval, project, names, qid, question, required, mode):
    start = time.monotonic()
    with db.begin_nested():
        result = retrieval.search(db, project, query=question, mode=mode)
    entry = {
        "ms": round((time.monotonic() - start) * 1000, 1),
        "used_mode": result["used_mode"],
    }
    if result["used_mode"] != mode:
        return {**entry, "status": "unavailable"}
    if not required:
        return {
            **entry,
            "status": "no_expected_source",
            "returned": len(result["items"]),
        }
    found = ranks(qid, required, result["items"], names)
    hit = all(isinstance(places, list) and all(places) for places in found.values())
    return {**entry, "status": "hit" if hit else "miss", "ranks": found}


def evaluate(split):
    from app import retrieval
    from app.db import engine
    from app.http import PROJECT

    project = PROJECT["id"]
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as db:
        db.exec_driver_sql("SET TRANSACTION READ ONLY")
        status = retrieval.status(db, project)
        rows = db.execute(
            text(f"""SELECT d.version_id,d.sha256
            {retrieval.DOCUMENTS} WHERE {retrieval.ORIGINAL} AND s.state='ready'"""),
            {"project": project, "revision": retrieval.INDEX_VERSION},
        ).all()
        if (
            status["documents"] != len(DOCUMENTS)
            or {r.sha256 for r in rows} != set(DOCUMENTS)
            or not status["chunks"]
            or retrieval.TOP != TOP
        ):
            raise SystemExit(
                "Нужны только пять исходных PDF учебного комплекта и готовый текстовый индекс."
            )
        names = {r.version_id: DOCUMENTS[r.sha256] for r in rows}
        cases = suite(split)
        results = []
        for qid, question, required in cases:
            row = {"id": qid}
            for mode in MODES:
                try:
                    row[mode] = query(
                        db, retrieval, project, names, qid, question, required, mode
                    )
                except (SQLAlchemyError, OSError, RuntimeError):
                    row[mode] = {"status": "error"}
            results.append(row)
        summary = {}
        for mode in MODES:
            scored = [row for row in results if row["id"] != "E12"]
            success = [r["id"] for r in scored if r[mode]["status"] == "hit"]
            summary[mode] = {
                "hits": len(success),
                "total": len(scored),
                "hit_ids": success,
                "unavailable_ids": [
                    r["id"]
                    for r in scored
                    if r[mode]["status"] in ("error", "unavailable")
                ],
            }
        return {
            "split": split,
            "top": TOP,
            "neighbours": retrieval.NEIGHBOURS,
            "rrf_k": retrieval.RRF_K,
            "index": status,
            "corpus_sha256": hashlib.sha256(
                "".join(sorted(DOCUMENTS)).encode()
            ).hexdigest(),
            "summary": summary,
            "results": results,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", required=True, choices=["dev", "check"])
    args = parser.parse_args()
    if os.getenv("DEMO_MODE", "").lower() != "true" or not os.getenv("DATABASE_URL"):
        parser.error("Задайте DEMO_MODE=true и DATABASE_URL для тестовой базы.")
    try:
        report = evaluate(args.split)
    except (SQLAlchemyError, OSError, ValueError):
        parser.exit(
            1, "Проверьте доступ к локальной базе и конфигурацию учебной серии.\n"
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
