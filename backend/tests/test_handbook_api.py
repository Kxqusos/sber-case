"""Private DjVu imports, source isolation and operation references, without native decoders."""

from uuid import uuid4

import pytest
import test_process_api
from sqlalchemy import text

from app import djvu
from app.handbook import import_handbook
from app.pdf import InvalidDocument

draft = test_process_api.draft
DATA = b"AT&TFORM-synthetic-bound-book"
PAGES = 256
HEADINGS = {
    51: "3.1. Методические указания и выбор универсального оборудования",
    59: "4.1. Расчет припусков",
}


def scan(page):
    return b"\x89PNG\r\n\x1a\n" + str(page).encode()


@pytest.fixture
def decoder(monkeypatch):
    def inspect(path):
        assert path.suffix == ".djvu" and path.read_bytes() == DATA
        return PAGES

    def render(path, page, edge):
        assert path.read_bytes() == DATA and 1 <= page <= PAGES and edge > 0
        return scan(page)

    def read(path, pages):
        assert path.read_bytes() == DATA and pages == PAGES
        # A page without OCR is still a page in the original file.
        texts = [""] * pages
        texts[1] = "Синтетический контрольный маркер длинномерности."
        texts[50] = HEADINGS[51] + "\nСравнивают габариты, точность и оснащение станка."
        texts[58] = HEADINGS[59] + "\nИсходные данные берут из технологического маршрута."
        texts[59] = "Межоперационный припуск проверяют по исходному размеру."
        return texts

    monkeypatch.setattr(djvu, "inspect_book", inspect)
    monkeypatch.setattr(djvu, "render_page", render)
    monkeypatch.setattr(djvu, "read_text", read)
    monkeypatch.setattr(djvu, "outline", lambda path: list(HEADINGS.items()))


@pytest.fixture
def indexed(draft, decoder):
    from app import retrieval

    version, created = import_handbook(DATA, "reference.djvu")
    assert created and retrieval.run_once(document_version_id=version, text_only=True)
    assert not retrieval.run_once(document_version_id=version, text_only=True)
    return version


def test_book_import_is_idempotent_and_does_not_create_a_drawing(client, draft, decoder):
    from app.db import storage

    root, _, _ = draft
    before = set(storage.iterdir())
    version, created = import_handbook(DATA, "reference.djvu")
    assert created
    assert import_handbook(DATA, "renamed.djvu") == (version, False)
    assert set(storage.iterdir()) - before == {
        storage / f"{version}.djvu",
        storage / f"{version}.png",
    }
    books = [d for d in client.get(root + "/documents").json()["items"] if d["kind"] == "handbook"]
    (book,) = books
    detail = book["latest_version"]
    assert detail["id"] == version and detail["pages"] == PAGES
    assert detail["media_type"] == "image/vnd.djvu" and detail["filename"] == "reference.djvu"
    assert detail["searchable"] and detail["status"] == "succeeded"
    resource = root + "/document-versions/" + version
    downloaded = client.get(resource + "/content")
    assert downloaded.status_code == 200 and downloaded.content == DATA
    assert downloaded.headers["content-type"] == "image/vnd.djvu"
    assert client.get(resource + "/preview").content == scan(1)
    assert client.get(resource + f"/pages/{PAGES}").content == scan(PAGES)
    assert client.get(resource + f"/pages/{PAGES + 1}").status_code == 404
    assert client.get(resource + "/layout").status_code == 404
    for path, data in (
        (
            root + "/cards",
            {"name": "Book", "execution": "00", "figure": "1", "drawing_version_id": version},
        ),
        (
            resource + "/evidence",
            {"address": {"type": "pdf", "page": 1, "bbox": [0.1, 0.2, 0.2, 0.2]}},
        ),
        (resource + "/evidence", {"address": {"type": "djvu", "page": 1}}),
    ):
        response = client.post(path, headers={"Idempotency-Key": str(uuid4())}, json=data)
        assert response.status_code == 422
    assert (
        client.post(
            root + "/documents",
            files={"file": ("reference.djvu", DATA, "image/vnd.djvu")},
            data={"kind": "handbook"},
            headers={"Idempotency-Key": str(uuid4())},
        ).status_code
        == 415
    )


def test_invalid_book_does_not_leave_private_copies(client, draft, decoder, monkeypatch):
    from app.db import storage

    def broken(*args):
        raise InvalidDocument("Unreadable page")

    before = set(storage.iterdir())
    monkeypatch.setattr(djvu, "render_page", broken)
    for name in ("reference.djvu", "../book.djvu", "book.pdf"):
        with pytest.raises(InvalidDocument):
            import_handbook(DATA, name)
        assert set(storage.iterdir()) == before
    root, _, _ = draft
    assert not any(d["kind"] == "handbook" for d in client.get(root + "/documents").json()["items"])


def test_search_scopes_and_physical_page_after_missing_ocr(client, draft, indexed, monkeypatch):
    from test_search import block

    from app import corpus, handbook, retrieval

    root, card, drawing = draft
    url = root + "/search"
    card_id = card.rsplit("/", 1)[-1]
    monkeypatch.setattr(
        corpus, "chunks", lambda *a, **kw: [block(1, "Контрольная надпись чертежа.")]
    )
    assert retrieval.run_once(document_version_id=drawing, text_only=True)
    mixed = {"query": "контрольный", "card_id": card_id, "answer": False}
    for scope, version, revision in (
        ("project", drawing, retrieval.INDEX_VERSION),
        ("handbook", indexed, handbook.INDEX_VERSION),
    ):
        response = client.post(url, json=mixed | {"scope": scope}).json()
        assert response["index_version"] == revision
        assert [hit["document_version_id"] for hit in response["items"]] == [version]
    query = {"query": "длинномерности", "answer": False}
    for args in ({}, {"card_id": card_id}):
        assert client.post(url, json=query | args).json()["items"] == []
        for selected in ({"scope": "handbook"}, {"document_version_id": indexed}):
            res = client.post(url, json=query | args | selected)
            assert res.status_code == 200, res.text
            (hit,) = res.json()["items"]
            assert hit["kind"] == "handbook" and hit["document_version_id"] == indexed
            assert hit["address"] == {"type": "djvu", "page": 2}
            assert hit["execution"] is None and hit["figure"] is None
    assert (
        client.post(url, json=query | {"scope": "handbook", "execution": "03"}).status_code == 422
    )
    assert (
        client.post(url, json=query | {"scope": "handbook", "card_id": "unavailable"}).status_code
        == 404
    )
    assert (
        client.post(
            url, json=query | {"scope": "handbook", "document_version_id": drawing}
        ).status_code
        == 422
    )
    assert (
        client.post(
            url, json=query | {"document_version_id": indexed, "execution": "03"}
        ).status_code
        == 422
    )
    evidence = root + "/evidence/" + hit["evidence_id"]
    proof = client.get(evidence).json()
    assert proof["address"] == hit["address"] and proof["raw_text"] == hit["text"]
    img = client.get(evidence + "/image")
    assert img.content == scan(2) and img.headers["x-page-count"] == str(PAGES)
    assert img.headers["content-type"] == "image/png" and "no-store" in img.headers["cache-control"]
    resource = root + "/document-versions/" + indexed
    paths = [
        resource + "/content",
        resource + "/preview",
        resource + "/pages/2",
        evidence,
        evidence + "/image",
    ]
    for path in paths:
        assert client.get(path.replace(root, "/api/v1/projects/other")).status_code == 404
    assert (
        client.post(
            "/api/v1/projects/other/search", json=query | {"document_version_id": indexed}
        ).status_code
        == 404
    )
    client.cookies.clear()
    for path in paths:
        assert client.get(path).status_code == 401
    assert client.post(url, json=query | {"scope": "handbook"}).status_code == 401


def test_search_stays_in_the_selected_book_and_section(client, draft, indexed):
    root, card, drawing = draft
    request = {
        "query": "припуск",
        "card_id": card.rsplit("/", 1)[-1],
        "scope": "handbook",
        "document_version_id": indexed,
        "handbook_section": "4.1",
        "answer": False,
    }
    url = root + "/search"
    hits = client.post(url, json=request).json()["items"]
    assert {hit["address"]["page"] for hit in hits} == {59, 60}
    assert all(hit["metadata"]["section"] == "4.1" for hit in hits)
    assert client.post(url, json=request | {"handbook_section": "9.9"}).json()["items"] == []
    for fields in (
        {"scope": "project"},
        {"document_version_id": None},
        {"document_version_id": drawing},
        {"handbook_section": "4."},
    ):
        assert client.post(url, json=request | fields).status_code == 422


def test_tampered_book_cannot_publish_new_evidence(client, draft, decoder, monkeypatch):
    from app import retrieval
    from app.db import storage

    version, _ = import_handbook(DATA, "reference.djvu")
    (storage / f"{version}.djvu").write_bytes(b"edited")
    monkeypatch.setattr(
        djvu, "read_text", lambda *_: pytest.fail("Unverified source reached parser")
    )
    assert retrieval.run_once(document_version_id=version, text_only=True)
    root, _, _ = draft
    assert client.get(root + "/search/status").json()["failed"] == 1
    assert client.get(f"{root}/document-versions/{version}/evidence").json()["items"] == []


def test_plan_references_open_handbook_scans_without_changing_drawing_evidence(
    client, draft, indexed
):
    from app.db import engine

    root, card, _ = draft
    with engine.begin() as db:
        test_process_api.provisional_fields(db, draft)
    query = {"query": "припуск", "scope": "handbook", "answer": False}
    items = client.post(root + "/search", json=query).json()["items"]
    anchor = next(item for item in items if item["address"]["page"] == 59)
    assert anchor["metadata"]["section"] == "4.1"
    assert anchor["metadata"]["title"] == "Расчет припусков"
    assert anchor["metadata"]["topic"] == "allowance"
    assert anchor["metadata"]["anchor"] == "true"
    assert any(
        hit["address"]["page"] == 60 and hit["metadata"]["section"] == "4.1" for hit in items
    )
    before = client.get(card)
    steps = client.get(card + "/process-plan").json()["operations"]
    turning = next(s for s in steps if s["kind"] == "turning")
    assert 0 < len(turning["references"]) <= 3
    assert any(r["page"] == 51 for r in turning["references"])
    refs = [ref for step in steps for ref in step["references"]]
    assert any(r["page"] == 59 for r in refs)
    for ref in refs:
        assert ref["document_version_id"] == indexed and ref["reason"] and ref["title"]
        assert ref["page"] in HEADINGS
        assert all(ref["evidence_id"] not in step["evidence_ids"] for step in steps)
        path = root + "/evidence/" + ref["evidence_id"]
        assert client.get(path).json()["address"] == {"type": "djvu", "page": ref["page"]}
        assert client.get(path + "/image").content == scan(ref["page"])
    assert client.get(card).json() == before.json()
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET status='failed' WHERE version_id=:id"), {"id": indexed})
    assert not any(s["references"] for s in client.get(card + "/process-plan").json()["operations"])
    assert client.post(root + "/search", json=query).json()["items"] == []
