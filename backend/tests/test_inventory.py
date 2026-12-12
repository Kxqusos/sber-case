"""AT-10–12 and FR-13. Only synthetic XLSX and PDF inputs enter these tests."""

from datetime import date
from io import BytesIO
from uuid import uuid4

import pytest
from openpyxl import Workbook

from app import stock
from app.pdf import make_sample

AS_OF = date(2026, 6, 15)
PROJECT = "/api/v1/projects/demo"
CATALOG = PROJECT + "/catalog-snapshots/s15"
ITEMS = [
    ("МЕТЧИК DC-1 M5 6H, шт", 1),
    ("МЕТЧИК DC-2 М5-6Н, шт", 14),
    ("МЕТЧИК M5 DIN371, шт", 3),
    ("МЕТЧИК бесстружечный M5×0,8 6Н, шт", 5),
    ("МЕТЧИК M52х1,5, шт", 1),
    ("МЕТЧИК Р6М5.1, шт", 4),
    ("МЕТЧИК М5 6Н, компл", 5),
    ("МЕТЧИК М56х2, шт", 4),
    ("КАЛИБР М5-6Н, шт", 1),
    ("МЕТЧИК М5 7H, шт", 6),
    ("Метчик М10x1.5 6H, шт", 9),
    ("Метчик М10x1.5 6H, шт", 11),
]


def workbook(items=ITEMS):
    book = Workbook()
    sheet = book.active
    sheet.title = "Лист1"
    sheet["A2"] = "Период: ... - 15.06.2026"
    sheet["A7"] = "Номенклатура, Базовая единица измерения"
    sheet["B7"] = "Конечный остаток"
    sheet["A9"] = "Склад инструмента №1"
    for row in items:
        sheet.append(row)
    sheet.append([None, None])
    sheet.append(["Итог", 100])
    output = BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


def test_metric_thread_without_false_positive():
    assert (
        stock.marking("7 отв. M5-6H")
        == stock.marking("М5 – 6Н")
        == {"diameter": "5", "tolerance_class": "6H"}
    )
    assert stock.marking("М10 × 1,50 6Н") == stock.marking("M10x1.5-6H")
    assert stock.marking("Р6М5-6Н") is None
    assert stock.marking("M5") is None
    assert not stock.attributes("МЕТЧИК Р6М5.1")
    assert not stock.attributes("СВЕРЛО М5-6Н")
    row = {"attributes": stock.attributes("Метчик M10x1.5 6H"), "available": "9", "unit": "pcs"}
    assert stock.classify(row, stock.marking("М10х1,5 6Н"), "pcs", "2")[0] == "matches"
    assert (
        stock.classify(row, stock.marking("М10х1 6Н"), "pcs", "2")[1]["reason"] == "different_pitch"
    )


@pytest.mark.parametrize(
    "data",
    [
        b"not xlsx",
        b"PK\x03\x04broken",
        workbook([("МЕТЧИК, шт", -1)]),
        workbook([("МЕТЧИК, шт", "=1+1")]),
        workbook([("МЕТЧИК, шт", None)]),
        workbook([]),
    ],
)
def test_bad_workbook(data):
    with pytest.raises(stock.InvalidInventory):
        stock.parse_inventory(data, AS_OF)


def test_wrong_as_of_is_rejected():
    with pytest.raises(stock.InvalidInventory):
        stock.parse_inventory(workbook(), date(2025, 1, 1))


def key(etag=None):
    headers = {"Idempotency-Key": str(uuid4())}
    if etag:
        headers["If-Match"] = etag
    return headers


@pytest.fixture(scope="module")
def published(api):
    from app.db import engine
    from app.inventory import import_snapshot

    data = workbook()
    with engine.begin() as db:
        with pytest.raises(stock.InvalidInventory):
            import_snapshot(db, b"broken", AS_OF)
        assert import_snapshot(db, data, AS_OF) == len(ITEMS)
        assert import_snapshot(db, data, AS_OF) == 0
        with pytest.raises(stock.InvalidInventory):
            import_snapshot(db, workbook(ITEMS[1:]), AS_OF)


@pytest.fixture
def signed_in(client, published):
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200
    return client


def test_source_rows_and_snapshot_are_immutable(signed_in):
    assert signed_in.get(CATALOG).json()["row_count"] == len(ITEMS)
    assert signed_in.get(PROJECT + "/catalog-snapshots").json()["items"][0]["id"] == "s15"
    url = CATALOG + "/rows"
    params = {"limit": 1, "q": "м10", "sheet": "Лист1"}
    first = signed_in.get(url, params=params).json()
    assert first["items"][0]["row_number"] == 20
    after = {**params, "cursor": first["next_cursor"]}
    second = signed_in.get(url, params=after).json()
    assert second["items"][0]["row_number"] == 21 and second["next_cursor"] is None
    assert first["items"][0]["raw_name"] == second["items"][0]["raw_name"]
    assert signed_in.get(url, params={**after, "q": "М5"}).status_code == 400
    row = signed_in.get(url, params={"row_number": 11}).json()["items"][0]
    assert row["available"] == "14" and row["attributes"]["tolerance_class"] == "6H"
    response = signed_in.get(f"{PROJECT}/evidence/{row['evidence_id']}")
    assert response.status_code == 200 and response.json()["address"] == {
        "type": "sheet",
        "sheet": "Лист1",
        "row_from": 11,
        "row_to": 11,
        "column_from": "A",
        "column_to": "B",
    }
    assert signed_in.get(PROJECT + "/evidence/stock-99999").status_code == 404
    assert signed_in.get(url.replace("/demo/", "/other/")).status_code == 404


@pytest.fixture
def review(signed_in, tmp_path):
    from app.worker import run_once

    pdf = tmp_path / "test.pdf"
    make_sample(pdf, "DEMO")
    upload = signed_in.post(
        PROJECT + "/documents",
        files={"file": ("test.pdf", pdf.read_bytes(), "application/pdf")},
        data={"kind": "drawing"},
        headers=key(),
    )
    assert upload.status_code == 202 and run_once()
    drawing = upload.json()["document_version_id"]
    created = signed_in.post(
        PROJECT + "/cards",
        headers=key(),
        json={
            "name": "Учебная заявка",
            "drawing_version_id": drawing,
            "execution": "00",
            "figure": "1",
            "catalog_snapshot_id": "s15",
            "fields": [{"field": "thread", "raw_value": "7 отв. M5-6H"}],
        },
    )
    path = created.headers["location"]
    manual = signed_in.post(path + "/manual-review", headers=key(created.headers["etag"]))
    assert manual.status_code == 200
    source = signed_in.post(
        f"{PROJECT}/document-versions/{drawing}/evidence",
        headers=key(),
        json={
            "address": {"type": "pdf", "page": 1, "bbox": [0.05, 0.2, 0.3, 0.3]},
            "execution": "00",
            "figure": "1",
        },
    )
    assert source.status_code == 201
    return path, source.json()["id"]


def test_search_uses_callout_and_preserves_input_version(signed_in, review):
    path, source = review
    query = {
        "kind": "tap",
        "marking": "М5-6Н",
        "unit": "pcs",
        "catalog_snapshot_id": "s15",
        "evidence_id": source,
        "quantity": "2",
    }
    before = signed_in.get(path)

    def search(**changes):
        return signed_in.post(path + "/tool-search", json={**query, **changes})

    data = search().json()
    assert data == search(marking="M5-6H").json()
    assert data["selection_confirmed"] is False
    assert [(r["row_number"], r["shortage"]) for r in data["matches"]] == [
        (10, "1"),
        (11, "0"),
        (13, "0"),
    ]
    assert "Бесстружечный" in data["matches"][2]["notes"][0]
    assert data["clarify"][0]["row_number"] == 12
    assert data["clarify"][0]["missing"] == ["tolerance_class"]
    assert {r["row_number"]: r["reason"] for r in data["excluded"]} == {
        14: "different_size",
        16: "different_unit",
        17: "different_size",
        19: "different_tolerance",
    }
    assert search(quantity="1").json()["matches"][0]["quantity_check"] == "sufficient"
    assert search(unit="set").json()["matches"][0]["row_number"] == 16
    for row in search(quantity=None).json()["matches"]:
        assert row["quantity_check"] == "not_checked" and row["shortage"] is None
    for invalid in ("0", "-1", "1.5", 2, True, "", "02"):
        assert search(quantity=invalid).status_code == 422
    assert search(evidence_id="stock-11").status_code == 422
    assert search(catalog_snapshot_id="different").status_code == 422
    assert signed_in.get(path).headers["etag"] == before.headers["etag"]


def test_selection_rechecks_source_and_qty_and_does_not_reserve(signed_in, review):
    from app.worker import run_once

    path, source = review
    payload = {
        "catalog_snapshot_id": "s15",
        "unit": "pcs",
        "quantity": "2",
        "confirmed": True,
        "row_id": "r11",
        "evidence_id": source,
    }

    def select(headers, **changes):
        return signed_in.put(path + "/tool-selection", json={**payload, **changes}, headers=headers)

    first = signed_in.get(path)
    assert select(key(first.headers["etag"])).status_code == 422
    response = signed_in.post(
        path + "/decisions",
        headers=key(first.headers["etag"]),
        json={
            "items": [
                {
                    "action": "confirm",
                    "field": "thread",
                    "value": "7 отв. M5-6H",
                    "evidence_ids": [source],
                }
            ]
        },
    )
    assert response.status_code == 202 and run_once()
    tag = signed_in.get(path).headers["etag"]
    assert select(key()).status_code == 428
    assert select(key(first.headers["etag"])).status_code == 412
    for changes in (
        {"row_id": "r10"},
        {"row_id": "r12"},
        {"row_id": "r14"},
        {"row_id": "r16"},
        {"evidence_id": "stock-11"},
        {"confirmed": False},
        {"quantity": "0"},
        {"unit": "set"},
    ):
        assert select(key(tag), **changes).status_code == 422
    headers = key(tag)
    ok = select(headers)
    assert ok.status_code == 202 and run_once()
    assert select(headers).json() == ok.json()
    assert signed_in.get(ok.headers["location"]).json()["status"] == "succeeded"
    selected = signed_in.get(path)
    card = selected.json()
    assert card["selected_tool"]["selection"] == payload
    assert card["tool_request"]["quantity"] == "2"
    events = signed_in.get(path + "/history").json()["items"]
    chosen = next(e for e in events if e["event_type"] == "tool_selected")
    assert chosen["evidence_ids"] == [source, "stock-11"]
    assert "строка 11" in chosen["reason"]
    assert signed_in.get(CATALOG + "/rows?row_number=11").json()["items"][0]["available"] == "14"
    patch = {"tool_request": {**card["tool_request"], "quantity": "15"}}
    response = signed_in.patch(path, json=patch, headers=key(selected.headers["etag"]))
    assert response.status_code == 200 and response.json()["selected_tool"] is None
    assert response.json()["input_version"] == card["input_version"] + 1
    assert response.json()["fields"] == card["fields"]
    assert not run_once()
