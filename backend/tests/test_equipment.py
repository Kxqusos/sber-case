"""Equipment imports, links and comparisons use only immutable, local PDF input."""

from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import text

from app.corpus import chunks
from app.equipment import import_equipment
from app.pdf import InvalidDocument
from app.render import read_region


def equipment_pdf(*, offset=0, second="804"):
    font = Path(__file__).parents[1] / "app" / "fonts" / "golos-regular.ttf"
    pdfmetrics.registerFont(TTFont("Equipment", str(font)))
    out = BytesIO()
    doc = Canvas(out, pagesize=(770, 650))
    doc.setFont("Equipment", 10)
    doc.drawString(40, 540, "Масса отливок от 3,5 кг до 659 кг.")
    doc.drawString(50, 478, "Табл. №31. Оборудование")
    bars = [30 + offset, 70 + offset, 220 + offset, 350 + offset, 444 + offset, 693 + offset]
    for page, data in enumerate(
        [
            [
                ["№", "Наименование", "Модель", "Количество, шт.", "Технические характеристики"],
                ["42", "Оборудование Z", "Q-102", "3", "Макс. длина обработки – 34 мм"],
                ["61", "Оборудование W", "Q-202", "7", "Макс. длина обработки – 451 мм"],
            ],
            [
                ["77", "Оборудование Z", "Q-102", "9", f"Макс длина обработки {second}мм"],
                ["91", "Агрегат", "Q-305", "2", "Макс. диаметр обработки – 615 мм"],
            ],
        ]
    ):
        offset_y = 448 if page == 0 else 540
        doc.setLineWidth(1)
        for x in bars:
            doc.line(x, offset_y, x, offset_y - len(data) * 62)
        doc.line(bars[0], offset_y, bars[-1], offset_y)
        for i, row in enumerate(data):
            y = offset_y - (i + 1) * 62
            doc.line(bars[0], y, bars[-1], y)
            for x, label in zip(bars, row):
                doc.drawString(x + 6, y + (12 if x == bars[-2] else 31), label)
        doc.showPage()
        doc.setFont("Equipment", 10)
    doc.save()
    return out.getvalue()


@pytest.mark.parametrize("offset", [0, 36])
def test_shifted_grid_headers_and_discrepant_limits(tmp_path, offset):
    path = tmp_path / "neutral.pdf"
    path.write_bytes(equipment_pdf(offset=offset))
    items = chunks(path, 2, kind="equipment")
    row = [r for r in items if r["kind"] == "equipment_row"]
    assert [r["metadata"]["row_number"] for r in row] == ["42", "61", "77", "91"]
    assert [r["metadata"]["quantity"] for r in row] == ["3", "7", "9", "2"]
    assert [r["metadata"]["max_length_mm"] for r in row[:3]] == ["34", "451", "804"]
    assert [r["metadata"].get("conflict_rows") for r in row] == ["42,77", None, "42,77", None]
    assert all(r["metadata"]["table"] == "31" for r in row)
    assert row[2]["metadata"]["model"] == "Q-102"
    assert row[2]["address"]["page"] == 2
    assert "max_length_mm" not in row[-1]["metadata"]
    addr = row[2]["address"]
    _, crop = read_region(path, addr["page"], addr["bbox"], 700)
    assert "804мм" in crop and "615" not in crop
    assert items[0]["metadata"] == {"min_casting_kg": "3.5", "max_casting_kg": "659"}
    assert len([r for r in items if r["kind"] == "equipment_header"]) == 2


@pytest.mark.parametrize("second", ["34", "34,0", "34.00"])
def test_same_model_same_limit_is_not_a_conflict(tmp_path, second):
    path = tmp_path / "unrelated.pdf"
    path.write_bytes(equipment_pdf(second=second))
    items = chunks(path, 2)
    assert sum(r["kind"] == "equipment_row" for r in items) == 4
    assert not any("conflict" in r["metadata"] for r in items)


def test_import_equipment_has_one_version_and_no_card(client):
    from app.db import engine, storage

    data = equipment_pdf()
    version, created = import_equipment(data, "Образец.pdf")
    assert created
    assert import_equipment(data, "renamed.pdf") == (version, False)
    with engine.connect() as conn:
        item = (
            conn.execute(
                text("""SELECT d.id,d.kind,d.pages,j.status,j.id AS task
            FROM documents d JOIN jobs j USING(project_id,version_id)
            WHERE d.version_id=:version"""),
                {"version": version},
            )
            .mappings()
            .one()
        )
    assert (item["kind"], item["pages"], item["status"]) == ("equipment", 2, "succeeded")
    assert (storage / f"{version}.pdf").read_bytes() == data
    root = "/api/v1/projects/demo"
    resource = f"{root}/document-versions/{version}"
    assert client.get(resource + "/content").status_code == 401
    client.headers["origin"] = "http://localhost:3000"
    assert client.post("/api/v1/demo/session").status_code == 200
    assert client.get(resource + "/content").content == data
    assert client.get(resource + "/preview").content.startswith(b"\x89PNG")
    assert client.get(resource + "/pages/2").content.startswith(b"\x89PNG")
    assert client.get(resource.replace("/demo/", "/other/") + "/preview").status_code == 404
    doc = client.get(f"{root}/documents/{item['id']}/versions").json()["items"][0]
    assert doc["kind"] == "equipment" and doc["id"] == version and doc["pages"] == 2
    assert (
        client.get(f"{root}/jobs/{item['task']}").json()["result"]["document_version_id"] == version
    )
    r = client.post(
        root + "/cards",
        headers={"Idempotency-Key": str(uuid4())},
        json={"name": "Test", "execution": "00", "figure": "1", "drawing_version_id": version},
    )
    assert r.status_code == 422


def test_failed_import_leaves_no_files(api, monkeypatch):
    from app import db

    before = set(db.storage.iterdir())
    with pytest.raises(InvalidDocument):
        import_equipment(b"%PDF-1.6\ninvalid\n%%EOF", "test.pdf")
    with pytest.raises(InvalidDocument):
        import_equipment(equipment_pdf(), "../test.pdf")
    monkeypatch.setattr(db, "demo_mode", False)
    with pytest.raises(InvalidDocument):
        import_equipment(equipment_pdf(), "test.pdf")
    assert set(db.storage.iterdir()) == before
