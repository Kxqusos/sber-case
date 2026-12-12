"""Private search integration on synthetic, project-local PDF fragments."""

import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

import app
from app.pdf import make_sample

PROJECT = "/api/v1/projects/demo"


def document(version, project="demo"):
    from app.db import engine, storage

    path = storage / f"{version}.pdf"
    make_sample(path, "DRAFT")
    params = {
        "id": version,
        "project": project,
        "hash": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    with engine.begin() as db:
        db.execute(
            text("""INSERT INTO documents(project_id,id,version_id,filename,sha256,size_bytes,pages,uploaded_by)
             VALUES (:project,:id,:id,'hidden-filename.pdf',:hash,200,1,'anna')"""),
            params,
        )
        db.execute(
            text("""INSERT INTO jobs(project_id,id,version_id,status)
             VALUES (:project,:id,:id,'succeeded')"""),
            params,
        )


def block(i, body, **options):
    return {
        "text": body,
        "kind": "requirement",
        "address": {"type": "pdf", "page": 1, "bbox": [0.05, i / 20, 0.4, 0.04]},
        **options,
    }


@pytest.fixture
def prepared(client, monkeypatch):
    from app import corpus, retrieval

    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200
    version = uuid4().hex
    document(version)
    fake = SimpleNamespace(PROFILE="stub-v1", available=lambda: False, EmbeddingError=RuntimeError)
    monkeypatch.setattr(app, "embeddings", fake, raising=False)
    chunks = [
        block(
            1, "Проверить допуск. Шток 54-02. Упрочнение поверхности.", execution="02", figure="1"
        ),
        block(
            2, "Проверить допуск. Шток 54-03. Полировка поверхности.", execution="03", figure="1"
        ),
        block(3, "Проверить допуск. Общие требования к поверхности."),
        block(4, "Проверить допуск. Длина.", figure="1", metadata={"executions": "02,03"}),
        block(5, "Проверить допуск. Сечение.", figure="2", metadata={"executions": "00,01"}),
    ]
    monkeypatch.setattr(corpus, "chunks", lambda *a, **kw: chunks)
    assert retrieval.run_once(document_version_id=version, text_only=True)
    assert not retrieval.run_once(document_version_id=version, text_only=True)
    return version, fake, chunks


def test_access_and_scoped_russian_results(client, prepared):
    from app.db import engine

    version, _, _ = prepared
    body = {
        "query": "допуск",
        "mode": "hybrid",
        "document_version_id": version,
        "execution": "02",
        "answer": False,
    }
    url = PROJECT + "/search"
    assert client.post("/api/v1/projects/other/search", json=body).status_code == 404
    assert client.post(url, json={**body, "document_version_id": "missing"}).status_code == 404
    assert client.post(url, json={**body, "query": "  "}).status_code == 422
    assert client.post(url, json={**body, "query": "x" * 501}).status_code == 422
    assert client.post(url, json={**body, "project_id": "other"}).status_code == 422
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["warning"] and result["mode"] == "hybrid" and result["used_mode"] == "text"
    assert result["answer"] is None and "no-store" in response.headers["cache-control"]
    hits = result["items"]
    assert len(hits) == 3 and {h["execution"] for h in hits} == {"02", None}
    assert all(h["figure"] in (None, "1") for h in hits)
    for hit in hits:
        proof = client.get(PROJECT + "/evidence/" + hit["evidence_id"]).json()
        assert hit["text"] == proof["raw_text"] and hit["address"] == proof["address"]
        assert hit["document_version_id"] == proof["document_version_id"] == version
    hidden = client.post(url, json={**body, "query": "hidden-filename"}).json()
    assert hidden["items"] == []
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET status='failed' WHERE version_id=:id"), {"id": version})
    assert client.post(url, json=body).status_code == 409
    client.cookies.clear()
    assert client.get(url + "/status").status_code == 401
    assert client.post(url, json=body).status_code == 401


def test_card_scope_and_revoke_foreign_citations(client, prepared, monkeypatch):
    version, _, _ = prepared
    res = client.post(
        PROJECT + "/cards",
        json={"name": "Test", "execution": "03", "figure": "1", "drawing_version_id": version},
        headers={"Idempotency-Key": str(uuid4())},
    )
    card = res.json()["id"]
    request = {"query": "допуск", "card_id": card}
    monkeypatch.setattr(
        app,
        "answers",
        SimpleNamespace(
            synthesize=lambda *_: {
                "status": "grounded",
                "text": "Never send this answer",
                "evidence_ids": ["outside"],
            }
        ),
        raising=False,
    )
    result = client.post(PROJECT + "/search", json=request).json()
    assert result["answer"]["status"] == "unavailable" and not result["answer"]["evidence_ids"]
    assert len(result["items"]) == 3
    assert all(
        h["document_version_id"] == version and h["execution"] != "02" for h in result["items"]
    )
    assert client.post(PROJECT + "/search", json={**request, "execution": "02"}).status_code == 422
    other = uuid4().hex
    document(other)
    assert (
        client.post(PROJECT + "/search", json={**request, "document_version_id": other}).status_code
        == 404
    )


def test_stale_worker_cannot_duplicate_newer_results(prepared):
    from app import retrieval
    from app.db import engine

    version, _, _ = prepared
    params = dict(retrieval._params("demo"), revision="new", document_version_id=version)
    with engine.begin() as db:
        first = retrieval._claim(db, params, vectors=False)
        db.execute(text("UPDATE search_documents SET lease_until=now() WHERE revision='new'"))
        second = retrieval._claim(db, params, vectors=False)
        assert second["attempt"] == first["attempt"] + 1
        retrieval._publish(db, first, vectors=False, schema=None, result=None)
        assert (
            db.scalar(text("SELECT state FROM search_documents WHERE revision='new'")) == "running"
        )
        retrieval._publish(db, second, vectors=False, schema=None, result=[])
        assert db.scalar(text("SELECT state FROM search_documents WHERE revision='new'")) == "ready"


def test_model_revision_isolation_and_fusion(client, prepared):
    from app import retrieval
    from app.db import engine

    version, fake, chunks = prepared
    with engine.connect() as db:
        supported = bool(retrieval._extension(db))
    fake.available = lambda: True

    def embed(body, *, query=False, image=None):
        if not query:
            assert image.startswith(b"\x89PNG")
        return [1 if query or "Полировка" in body else -1] + [0] * 1023

    fake.embed = embed
    body = {"query": "допуск", "mode": "vector", "document_version_id": version, "answer": False}

    def search():
        result = client.post(PROJECT + "/search", json=body)
        assert result.status_code == 200, result.text
        return result.json()

    assert search()["used_mode"] == "text"
    if not supported:
        assert not retrieval.run_once(document_version_id=version)
        return
    for _ in chunks:
        assert retrieval.run_once(document_version_id=version)
    assert not retrieval.run_once(document_version_id=version)
    data = search()
    assert data["used_mode"] == "vector" and data["items"][0]["execution"] == "03"
    assert data["items"][0]["score"] == pytest.approx(1)
    body["mode"] = "hybrid"
    assert search()["used_mode"] == "hybrid"
    body["execution"] = "02"
    assert all(i["execution"] != "03" for i in search()["items"])
    fake.PROFILE = "stub-v2"
    assert search()["used_mode"] == "text" and search()["warning"]


def test_validation_and_rrf(api):
    from app import retrieval

    for vector in ([0] * 1024, [0] * 1023, [1] * 1023 + [float("nan")]):
        with pytest.raises(ValueError):
            retrieval._literal(vector)
    fused = retrieval._fuse([{"evidence_id": "a"}, {"evidence_id": "b"}], [{"evidence_id": "b"}])
    assert [r["evidence_id"] for r in fused] == ["b", "a"]
    assert fused[0]["score"] == pytest.approx(1 / 62 + 1 / 61)


def test_repeated_claim_after_failure_is_fenced_even_if_attempt_numbers_match(prepared):
    from app import retrieval
    from app.db import engine

    version, _, _ = prepared
    params = dict(retrieval._params("demo"), revision="revision-retry", document_version_id=version)
    with engine.begin() as db:
        initial = retrieval._claim(db, params, vectors=False)
        retrieval._publish(db, initial, vectors=False, schema=None, result=None)
        retrieval._retry(db, params, document_version="different")
        assert retrieval._claim(db, params, vectors=False) is None
        retrieval._retry(db, params, document_version=version)
    with engine.begin() as db:
        successor = retrieval._claim(db, params, vectors=False)
        assert successor["attempt"] == initial["attempt"]
        retrieval._publish(db, initial, vectors=False, schema=None, result=None)
        retrieval._publish(db, successor, vectors=False, schema=None, result=[])
        assert (
            db.scalar(text("SELECT state FROM search_documents WHERE revision='revision-retry'"))
            == "ready"
        )


def test_access_and_designation_before_retrieval(client, prepared):
    from app import retrieval

    _, _, parts = prepared
    for name in ("Вал 47", "Вал 48"):
        parts[:] = [block(1, "Толщина покрытия 9", metadata={"designation": name})]
        version = uuid4().hex
        document(version)
        assert retrieval.run_once(document_version_id=version, text_only=True)
    data = {"query": "Какова толщина покрытия Вала 47?", "answer": False}
    hits = client.post(PROJECT + "/search", json=data).json()["items"]
    assert hits and all(h["metadata"]["designation"] == "Вал 47" for h in hits)
    foreign = uuid4().hex
    document(foreign, project="other")
    assert not retrieval.run_once(document_version_id=foreign, text_only=True)
    assert (
        client.post(PROJECT + "/search", json={**data, "document_version_id": foreign}).status_code
        == 404
    )


def test_index_rejects_modified_file_without_publishing_partial_content(prepared):
    from app import retrieval
    from app.db import engine, storage

    version = uuid4().hex
    document(version)
    (storage / (version + ".pdf")).write_bytes(b"edited")
    assert retrieval.run_once(document_version_id=version, text_only=True)
    with engine.connect() as db:
        assert (
            db.scalar(
                text("SELECT state FROM search_documents WHERE document_version_id=:v"),
                {"v": version},
            )
            == "failed"
        )
        assert not db.scalar(
            text("SELECT count(*) FROM search_fragments WHERE document_version_id=:v"),
            {"v": version},
        )


def test_unknown_execution_is_not_shared(client, prepared):
    from app import retrieval

    _, _, parts = prepared
    parts[:] = [block(1, "Справка", metadata={"executions": "?"}), block(2, "Справка общая")]
    version = uuid4().hex
    document(version)
    assert retrieval.run_once(document_version_id=version, text_only=True)
    data = {"query": "справка", "document_version_id": version, "execution": "08", "answer": False}
    hits = client.post(PROJECT + "/search", json=data).json()["items"]
    assert [h["text"] for h in hits] == ["Справка общая"]


def test_embedding_retry_and_circuit_breaker(client, prepared):
    from app import retrieval
    from app.db import engine

    version, fake, _ = prepared
    with engine.connect() as db:
        if not retrieval._extension(db):
            return
    fake.PROFILE = "recoverable-vector"
    fake.available = lambda: True

    def failure(*args, **kwargs):
        raise fake.EmbeddingError("private contents")

    fake.embed = failure
    for attempt in (1, 2, 3):
        assert retrieval.run_once(document_version_id=version)
        assert not retrieval.run_once(document_version_id=version)
        assert client.get(PROJECT + "/search/status").json()["failed_vectors"] == 1
        with engine.begin() as db:
            row = db.execute(
                text("""
                SELECT attempt, EXTRACT(EPOCH FROM lease_until-updated_at)::int AS seconds
                FROM search_vectors WHERE profile='recoverable-vector'
            """)
            ).one()
            assert tuple(row) == (attempt, [5, 30, 900][attempt - 1])
            db.execute(
                text("""
                UPDATE search_vectors SET lease_until=now() WHERE profile='recoverable-vector'
            """)
            )
    fake.embed = lambda *a, **kw: [1] + [0] * 1023
    assert retrieval.run_once(document_version_id=version)
    status = client.get(PROJECT + "/search/status").json()
    assert status["vectors"] == 1 and not status["failed_vectors"]
