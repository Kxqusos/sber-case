"""Private PDF and DjVu indexes, exact pgvector retrieval and reciprocal-rank fusion."""

import argparse
import hashlib
import json
import math
import re
import unicodedata
from collections import defaultdict

from sqlalchemy import text

from app import handbook
from app.cards import get_row
from app.db import demo_mode, engine, storage
from app.documents import get_source
from app.evidence import EvidenceInput
from app.http import PROJECT, Problem, missing
from app.render import render_region

# Change on any incompatible chunk, rendering or lexical preprocessing change.
INDEX_VERSION = "pdf-2"
NEIGHBOURS = 12
TOP = 5
RRF_K = 60
MAX_CHUNKS = 2000

# Only successful original imports. Synthetic cards, generated reports and
# operator comments cannot become retrieval sources.
DOCUMENTS = f"""
    FROM documents d JOIN jobs j
      ON j.project_id=d.project_id AND j.version_id=d.version_id AND j.status='succeeded'
    LEFT JOIN search_documents s ON s.project_id=d.project_id
      AND s.document_version_id=d.version_id AND s.revision=CASE WHEN d.kind='handbook'
          THEN '{handbook.INDEX_VERSION}' ELSE :revision END
"""
ORIGINAL = """
    d.project_id=:project AND NOT EXISTS (
        SELECT 1 FROM cards c WHERE c.project_id=d.project_id
        AND c.drawing_version_id=d.version_id AND c.sample)
"""
FRAGMENTS = (
    DOCUMENTS
    + """
    JOIN search_fragments f ON f.project_id=d.project_id AND f.document_version_id=d.version_id
      AND f.revision=s.revision AND s.state='ready'
    JOIN evidence e ON e.project_id=f.project_id AND e.id=f.evidence_id
      AND e.document_version_id=d.version_id
"""
)
VECTORS = """
    LEFT JOIN search_vectors v ON v.project_id=f.project_id
       AND v.evidence_id=f.evidence_id AND v.profile=:profile
"""


def _params(project):
    from app import embeddings

    return {"project": project, "revision": INDEX_VERSION, "profile": embeddings.PROFILE}


def _extension(db):
    """Resolve the actual extension namespace even with a tenant-only search_path."""
    name = db.scalar(
        text("""
        SELECT n.nspname FROM pg_extension ext JOIN pg_namespace n ON n.oid=ext.extnamespace
        JOIN pg_type t ON t.typnamespace=n.oid AND t.typname='vector'
        JOIN pg_attribute a ON a.atttypid=t.oid AND a.attname='embedding' AND NOT a.attisdropped
        WHERE ext.extname='vector' AND a.attrelid='search_vectors'::regclass
        AND has_schema_privilege(n.oid,'USAGE')
    """)
    )
    return db.dialect.identifier_preparer.quote_schema(name) if name else None


def status(db, project_id: str) -> dict:
    from app import embeddings

    params = _params(project_id)
    docs = (
        db.execute(
            text(f"""
        SELECT count(*) AS documents,count(*) FILTER (WHERE s.state='ready') AS indexed,
               count(*) FILTER (WHERE s.state='failed') AS failed
        {DOCUMENTS} WHERE {ORIGINAL}
    """),
            params,
        )
        .mappings()
        .one()
    )
    counts = (
        db.execute(
            text(f"""
        SELECT count(*) AS chunks, count(*) FILTER (WHERE v.state='ready') AS vectors,
        count(*) FILTER (WHERE v.state='failed') AS failed_vectors
        {FRAGMENTS} {VECTORS} WHERE {ORIGINAL}
    """),
            params,
        )
        .mappings()
        .one()
    )
    has_book = db.scalar(
        text(f"SELECT EXISTS(SELECT 1 {DOCUMENTS} WHERE {ORIGINAL} AND d.kind='handbook')"), params
    )
    return {
        **docs,
        **counts,
        "index_version": INDEX_VERSION + (f" · {handbook.INDEX_VERSION}" if has_book else ""),
        "model_version": embeddings.PROFILE,
        "extension": bool(_extension(db)),
        "model_configured": embeddings.available(),
    }


def _tokens(value: str) -> list[str]:
    value = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    # Keep engineering codes and decimal digits. Never pass user syntax to tsquery.
    value = re.sub(r"(?<=\d),(?=\d)", ".", value)
    value = re.sub(r"м(?=\d)", "m", value)
    value = re.sub(r"(?<=\d)н(?=\W|$|\d)", "h", value)
    return re.findall(r"[a-zа-я0-9]+(?:\.\d+)?", value)


def _literal(vector) -> str:
    if len(vector) != 1024 or any(
        type(v) not in (int, float) or not math.isfinite(v) for v in vector
    ):
        raise ValueError("Invalid embedding")
    norm = math.hypot(*vector)
    if not norm or not math.isfinite(norm):
        raise ValueError("Empty embedding")
    return json.dumps([v / norm for v in vector], separators=(",", ":"), allow_nan=False)


def _scope(db, project_id, card_id, document_version_id, execution, scope="project"):
    """The card's execution and source revision are authoritative, even on free-form queries."""
    filters = [ORIGINAL]
    params = _params(project_id)
    if document_version_id:
        source = get_source(db, project_id, document_version_id)
        if source["kind"] == "handbook":
            scope = "handbook"
        elif scope == "handbook":
            raise Problem(422, "invalid_field", "Выберите методическое пособие.")
        filters.append("d.version_id=:version")
        params["version"] = document_version_id
    if scope == "handbook":
        if card_id:
            get_row(db, project_id, card_id)
        if execution:
            raise Problem(422, "invalid_execution", "Для методики исполнение не применяется.")
        filters.append("d.kind='handbook' AND f.kind='handbook'")
        return " AND ".join(filters), {**params, "revision": handbook.INDEX_VERSION}
    filters.append("d.kind <> 'handbook'")
    if card_id:
        card = get_row(db, project_id, card_id)
        if document_version_id and document_version_id != card["drawing_version_id"]:
            raise missing()
        if execution and execution != card["execution"]:
            raise Problem(422, "invalid_execution", "Исполнение отличается от карточки.")
        execution = card["execution"]
        filters.extend(
            [
                "(d.version_id=:drawing OR d.kind='equipment')",
                "(e.figure IS NULL OR e.figure=:figure)",
            ]
        )
        params.update(drawing=card["drawing_version_id"], figure=card["figure"])
    if execution:
        params["execution"] = execution
        filters.extend(
            [
                "(e.execution IS NULL OR e.execution=:execution)",
                """(coalesce(f.metadata->>'executions','')='' OR
            :execution = ANY(string_to_array(replace(f.metadata->>'executions',' ',''),',')))""",
            ]
        )
    return " AND ".join(filters), params


# Match existing document structures, including purely numeric labels whose
# meaning is given by geometry. These hints never replace the source text.
_HINTS = {
    "title": r"\b(?:масс|штамп|материал|надпис)",
    "thread": r"\b(?:резьб|выноск|отверсти|m\d|отв\b)",
    "length": r"\b(?:длин|габарит|размер|линейн)",
    "shaft_end": r"\b(?:шлиц|конец|конц)",
    "variant": r"\b(?:исполнен|вариант|покрыти|обозначени|сравн)",
    "contact_patch": r"\b(?:контакт|прилеган)",
    "nitriding": r"\bазотир",
    "casting_accuracy": r"\bточност",
    "substitutes": r"\bзаменител",
    "prohibited_defects": r"\b(?:запрещ|запрет|дефект|раковин|пор[аы]?\b)",
    "allowed_defects": r"\b(?:разреш|допуск|дефект|раковин|пор[аы]?\b)",
}


def _focus(db, where, params, query):
    """Match explicit designations against permitted PDF title blocks only."""
    natural = " ".join(_tokens(query))
    names = db.scalars(
        text(f"""
        WITH titles AS MATERIALIZED (
            SELECT DISTINCT f.metadata->>'designation' AS label
            {FRAGMENTS} WHERE {where} AND f.metadata->>'designation' IS NOT NULL
        )
        SELECT label FROM titles WHERE to_tsvector('pg_catalog.russian',:question)
            @@ phraseto_tsquery('pg_catalog.russian', label)
    """),
        {**params, "question": natural},
    ).all()
    if not names:
        return where, params
    # Retain plant-wide evidence on cross-document requests and comparisons.
    equipment = bool(
        re.search(
            r"\b(?:оборудован|станк|станок|ведомост|участ|цех|возможност|диапазон|литейн)", natural
        )
    )
    scope = "f.metadata->>'designation'=ANY(:names)"
    if equipment:
        scope += " OR d.kind='equipment'"
    return f"{where} AND ({scope})", {**params, "names": names}


def _lexical(db, where, params, query):
    tokens = _tokens(query)
    if not tokens:
        return []
    # The query is never interpreted as SQL or client-supplied tsquery syntax.
    natural = " ".join(tokens)
    codes = re.findall(r"(?:[-–—−]|исполнени\w*\s+)(\d{2,3})(?!\d)", query, flags=re.IGNORECASE)
    params = {
        **params,
        "codes": codes,
        "natural_query": natural,
        "hints": [key for key, pattern in _HINTS.items() if re.search(pattern, natural)],
        "topics": handbook.topics(query),
        "lexical": " OR ".join(dict.fromkeys(tokens)),
        "pool": NEIGHBOURS,
    }
    return (
        db.execute(
            text(f"""
        WITH eligible AS MATERIALIZED (
           SELECT f.evidence_id, f.terms, f.metadata, f.kind, e.execution
           {FRAGMENTS} WHERE {where}
        ), question AS (
           SELECT websearch_to_tsquery('pg_catalog.russian',:lexical) AS words,
                  to_tsvector('pg_catalog.russian',:natural_query) AS phrase
        ), scored AS (
           SELECT evidence_id, ts_rank(terms,words) AS relevance, terms @@ words AS matched,
                  phrase @@ phraseto_tsquery('pg_catalog.russian',metadata->>'designation') AS named,
                  (execution=ANY(CAST(:codes AS text[])) AND kind='variant') AS variant,
                  (length(metadata->>'model')>1 AND
                     strpos(:natural_query,lower(metadata->>'model')) > 0) AS machine,
                  coalesce(metadata->>'field',kind)=ANY(CAST(:hints AS text[])) AS hint,
                  (kind='handbook' AND metadata->>'topic'=ANY(CAST(:topics AS text[]))) AS topic,
                  metadata->>'anchor'='true' AS opening
           FROM eligible CROSS JOIN question
        )
        SELECT evidence_id, relevance
           + CASE WHEN named THEN 0.6 ELSE 0 END
           + CASE WHEN variant THEN 0.6 ELSE 0 END
           + CASE WHEN hint THEN 0.3 ELSE 0 END
           + CASE WHEN machine THEN 1 ELSE 0 END
           + CASE WHEN topic AND opening THEN 1 WHEN topic THEN 0.25 ELSE 0 END AS score
        FROM scored WHERE matched OR machine OR (named AND (hint OR variant)) OR (topic AND opening)
        ORDER BY score DESC, evidence_id LIMIT :pool
    """),
            params,
        )
        .mappings()
        .all()
    )


def _dense(db, where, params, query):
    from app import embeddings

    schema = _extension(db)
    if not schema:
        return [], "Расширение pgvector недоступно. Выполнен поиск по тексту."
    if not embeddings.available():
        return [], "Модель поиска недоступна. Выполнен поиск по тексту."
    pending = db.scalar(
        text(f"""
        SELECT count(*) = 0 OR count(*) FILTER (WHERE v.state='ready') <> count(*)
        {FRAGMENTS} {VECTORS} WHERE {where}
    """),
        params,
    )
    if pending:
        return [], "Нет полного векторного индекса для этих источников. Выполнен поиск по тексту."
    try:
        vector = _literal(embeddings.embed(query, query=True))
    except (OSError, ValueError, TypeError, OverflowError, embeddings.EmbeddingError):
        return [], "Не удалось получить вектор запроса. Выполнен поиск по тексту."
    # Exact distance on the isolated scope. Materialization prevents the optimizer
    # from taking a global nearest-neighbour sample and filtering it afterwards.
    rows = (
        db.execute(
            text(f"""
        WITH eligible AS MATERIALIZED (
            SELECT f.evidence_id,v.embedding
            {FRAGMENTS} {VECTORS} WHERE {where} AND v.state='ready'
        )
        SELECT evidence_id,
           1 - (embedding OPERATOR({schema}.<=>) CAST(:vector AS {schema}.vector(1024))) AS score
        FROM eligible
        ORDER BY score DESC, evidence_id LIMIT :pool
    """),
            {**params, "vector": vector, "pool": NEIGHBOURS},
        )
        .mappings()
        .all()
    )
    return rows, None


def _fuse(*rankings):
    scores = defaultdict(float)
    for ranking in rankings:
        for i, row in enumerate(ranking[:NEIGHBOURS], start=1):
            scores[row["evidence_id"]] += 1 / (RRF_K + i)
    return [
        {"evidence_id": k, "score": scores[k]}
        for k in sorted(scores, key=lambda k: (-scores[k], k))
    ]


def search(
    db,
    project_id: str,
    *,
    query: str,
    mode="text",
    card_id=None,
    document_version_id=None,
    execution=None,
    scope="project",
    handbook_section=None,
) -> dict:
    where, params = _scope(db, project_id, card_id, document_version_id, execution, scope)
    book = params["revision"] == handbook.INDEX_VERSION
    if handbook_section is not None:
        if not book or not document_version_id or scope != "handbook":
            raise Problem(422, "invalid_field", "Выберите версию пособия и его раздел.")
        where += " AND f.metadata->>'section'=:book_section"
        params["book_section"] = handbook_section
    if mode != "vector" and not book:
        where, params = _focus(db, where, params, query)
    used = mode
    warning = None
    dense = []
    if mode in ("hybrid", "vector"):
        dense, warning = _dense(db, where, params, query)
        if warning:
            used = "text"
            if mode == "vector" and not book:
                where, params = _focus(db, where, params, query)
    lexical = _lexical(db, where, params, query) if used != "vector" else []
    ranked = (
        _fuse(lexical, dense) if used == "hybrid" else (dense if used == "vector" else lexical)
    )[:TOP]
    scores = {r["evidence_id"]: r["score"] for r in ranked}
    items = []
    if ranked:
        # Reapply grants after inference. Never dereference a caller-provided hit ID.
        rows = (
            db.execute(
                text(f"""
             SELECT f.evidence_id,f.document_version_id,d.filename,e.raw_text AS text,
                    e.address,e.execution,e.figure,f.kind,f.metadata
             {FRAGMENTS} WHERE {where} AND f.evidence_id=ANY(:ids)
        """),
                {**params, "ids": list(scores)},
            )
            .mappings()
            .all()
        )
        lookup = {r["evidence_id"]: r for r in rows}
        items = [{**lookup[k], "score": value} for k, value in scores.items() if k in lookup]
    return {
        "mode": mode,
        "used_mode": used,
        "warning": warning,
        "index_version": params["revision"],
        "items": items,
        "answer": None,
    }


def _claim(db, params, *, vectors):
    """Claim a single unit under a row lock. No IO outside PostgreSQL while locked."""
    if vectors:
        # A failed local socket must not cause one timeout per unindexed
        # fragment. Pause this profile briefly before its next probe.
        if db.scalar(
            text("""
             SELECT EXISTS(SELECT 1 FROM search_vectors v JOIN search_fragments f
               ON f.project_id=v.project_id AND f.evidence_id=v.evidence_id
             WHERE v.project_id=:project AND v.profile=:profile AND f.revision IN (:revision,:book_revision)
               AND v.state='failed' AND v.lease_until>now()
               AND v.updated_at>now() - interval '30 seconds')
        """),
            {**params, "book_revision": handbook.INDEX_VERSION},
        ):
            return None
        table, keys, source, after, scope = (
            "search_vectors",
            "project_id,evidence_id,profile",
            ":project,:eid,:profile",
            "v",
            "f",
        )
        select = f"""SELECT d.version_id, d.kind AS document_kind, f.evidence_id AS eid,
              e.raw_text, e.address, f.metadata {FRAGMENTS} {VECTORS}"""
    else:
        table, keys, source, after, scope = (
            "search_documents",
            "project_id,document_version_id,revision",
            ":project,:version_id,:revision",
            "s",
            "d",
        )
        select = "SELECT d.version_id,d.kind AS document_kind,d.sha256,d.pages " + DOCUMENTS
    states = "('running','failed')" if vectors else "('running')"
    target = "AND d.version_id=:document_version_id" if params.get("document_version_id") else ""
    job = (
        db.execute(
            text(f"""{select} WHERE {ORIGINAL} {target} AND
          ({after}.state IS NULL OR ({after}.state IN {states} AND {after}.lease_until <= now()))
          ORDER BY {after}.lease_until NULLS LAST, d.created_at, d.version_id{",f.evidence_id" if vectors else ""}
          LIMIT 1 FOR UPDATE OF {scope} SKIP LOCKED
    """),
            params,
        )
        .mappings()
        .first()
    )
    if not job:
        return None
    data = {**params, **job}
    if data["document_kind"] == "handbook":
        data["revision"] = handbook.INDEX_VERSION
    claim = (
        db.execute(
            text(f"""
        INSERT INTO {table}({keys},state,lease_until)
        VALUES ({source},'running',now() + interval '180 seconds')
        ON CONFLICT ({keys}) DO UPDATE SET attempt=CASE
            WHEN {table}.state='failed' AND {table}.attempt>=3 THEN 1 ELSE {table}.attempt+1 END,
            state='running',lease_until=now()+interval '180 seconds',updated_at=now()
        WHERE {table}.state IN {states} AND {table}.lease_until<=now()
        RETURNING attempt,lease_until
    """),
            data,
        )
        .mappings()
        .first()
    )
    return {**data, **claim} if claim else None


def _parse(job: dict) -> list[dict]:
    from app import corpus

    book = job["document_kind"] == "handbook"
    path = storage / (job["version_id"] + (".djvu" if book else ".pdf"))
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != job["sha256"]:
            raise ValueError("Changed source")
    rows = []
    parts = (
        handbook.chunks(path, job["pages"])
        if book
        else corpus.chunks(path, job["pages"], kind=job["document_kind"])
    )
    for order, part in enumerate(parts):
        if book:
            addr = part["address"]
            if (
                part["kind"] != "handbook"
                or set(addr) != {"page", "type"}
                or addr["type"] != "djvu"
                or type(addr["page"]) is not int
                or addr["page"] < 1
            ):
                raise ValueError("Invalid handbook page")
            figure = execution = None
        else:
            region = EvidenceInput.model_validate(
                {k: part[k] for k in ("address", "figure", "execution") if part.get(k) is not None}
            )
            addr = region.address.model_dump()
            figure, execution = region.figure, region.execution
        body, meta = part["text"].strip(), part.get("metadata") or {}
        if (
            order >= MAX_CHUNKS
            or addr["page"] > job["pages"]
            or not body
            or len(body) > 4000
            or "\0" in body
            or not isinstance(meta, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in meta.items())
        ):
            raise ValueError("Invalid source fragment")
        digest = hashlib.sha256(
            json.dumps(
                [job["project"], job["version_id"], job["revision"], order, part], sort_keys=True
            ).encode()
        ).hexdigest()
        rows.append(
            {
                "project": job["project"],
                "version": job["version_id"],
                "revision": job["revision"],
                "eid": "src-" + digest,
                "kind": part["kind"],
                "body": body,
                "address": json.dumps(addr),
                "execution": execution,
                "figure": figure,
                "metadata": json.dumps(meta),
                "words": " ".join(_tokens(body)),
                "heading": " ".join(_tokens(meta.get("title" if book else "designation", ""))),
            }
        )
    if book and not rows:
        raise ValueError("Empty handbook")
    return rows


def _encode(job):
    from app import embeddings

    image = None
    if job["document_kind"] == "drawing":
        rect = job["address"]
        image = render_region(
            storage / (job["version_id"] + ".pdf"), rect["page"], rect["bbox"], 640
        )
    body = job["raw_text"]
    if job["document_kind"] == "handbook" and job["metadata"].get("title"):
        body = job["metadata"]["title"] + "\n" + body
    return _literal(embeddings.embed(body, image=image))


def _publish(db, job, *, vectors, schema, result):
    if vectors:
        table, match = "search_vectors", "evidence_id=:eid AND profile=:profile"
    else:
        table, match = "search_documents", "document_version_id=:version_id AND revision=:revision"
    # Replace neither a successor's completed result nor an expired attempt.
    value = f",embedding=CAST(:embedding AS {schema}.vector(1024))" if vectors and result else ""
    # For failed vectors the deadline doubles as the next allowed retry time.
    # After three attempts, leave the bad chunk alone for 15 minutes.
    deadline = "NULL"
    if vectors and result is None:
        deadline = """clock_timestamp() + CASE attempt WHEN 1 THEN interval '5 seconds'
               WHEN 2 THEN interval '30 seconds' ELSE interval '15 minutes' END"""
    updated = db.execute(
        text(f"""
        UPDATE {table} SET state=:state, lease_until={deadline},updated_at=clock_timestamp(){value}
        WHERE project_id=:project AND {match} AND state='running' AND attempt=:attempt
          AND lease_until=:lease_until AND lease_until>clock_timestamp() AND EXISTS(
              SELECT 1 FROM jobs WHERE project_id=:project
              AND version_id=:version_id AND status='succeeded')
    """),
        {**job, "state": "ready" if result is not None else "failed", "embedding": result},
    )
    if not updated.rowcount or vectors or not result:
        return
    db.execute(
        text("""
        INSERT INTO evidence(project_id,id,document_version_id,address,execution,figure,raw_text)
        VALUES (:project,:eid,:version,:address,:execution,:figure,:body)
        ON CONFLICT(project_id,id) DO NOTHING
    """),
        result,
    )
    db.execute(
        text("""
        INSERT INTO search_fragments(project_id,evidence_id,document_version_id,revision,kind,metadata,terms)
        VALUES (:project,:eid,:version,:revision,:kind,:metadata,
         setweight(to_tsvector('pg_catalog.russian',:words),'A') ||
         setweight(to_tsvector('pg_catalog.russian',:heading),'B'))
    """),
        result,
    )


def run_once(*, text_only: bool = False, document_version_id: str | None = None) -> bool:
    """Finish at most one document or vector. Review and import jobs take priority."""
    from app import embeddings

    if not demo_mode:
        return False
    params = dict(_params(PROJECT["id"]), document_version_id=document_version_id)
    with engine.begin() as db:
        job = _claim(db, params, vectors=False)
        vectors = job is None
        schema = None
        if not job and not text_only and embeddings.available():
            schema = _extension(db)
            if schema:
                job = _claim(db, params, vectors=True)
        if not job:
            return False
    result = None
    if job["attempt"] <= 3:
        try:
            result = _encode(job) if vectors else _parse(job)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, embeddings.EmbeddingError):
            # Do not log model payloads, user content, filesystem paths or input names.
            pass
    with engine.begin() as db:
        _publish(db, job, vectors=vectors, schema=schema, result=result)
    return True


def _retry(db, params, *, document_version=None, text_only=False):
    for table, scope in (
        ("search_documents", "revision IN (:revision,:book_revision)"),
        ("search_vectors", "profile=:profile"),
    ):
        if text_only and table == "search_vectors":
            continue
        if document_version:
            if table == "search_documents":
                scope += " AND document_version_id=:target_version"
            else:
                scope += """ AND evidence_id IN (
                    SELECT evidence_id FROM search_fragments WHERE project_id=:project
                    AND document_version_id=:target_version AND revision IN (:revision,:book_revision))"""
        db.execute(
            text(f"""
            UPDATE {table} SET state='running',lease_until=now(),attempt=0
            WHERE project_id=:project AND {scope} AND state='failed'
        """),
            {**params, "target_version": document_version, "book_revision": handbook.INDEX_VERSION},
        )


def main():
    parser = argparse.ArgumentParser(
        description="Индекс исходных PDF и пособий DjVu учебного проекта"
    )
    parser.add_argument("--limit", type=int)
    parser.add_argument("--document-version")
    parser.add_argument("--retry", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--text-only", action="store_true")
    args = parser.parse_args()
    if not demo_mode:
        parser.error("Нужен учебный проект")
    if args.retry and not args.status:
        with engine.begin() as db:
            _retry(
                db,
                _params(PROJECT["id"]),
                document_version=args.document_version,
                text_only=args.text_only,
            )
    count = 0
    while not args.status and (args.limit is None or count < args.limit):
        if not run_once(text_only=args.text_only, document_version_id=args.document_version):
            break
        count += 1
    with engine.connect() as db:
        print(json.dumps(status(db, PROJECT["id"]), ensure_ascii=False))


if __name__ == "__main__":
    main()
