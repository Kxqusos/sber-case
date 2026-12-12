"""Public contract and AT-06 without a model server, fixture hash or real client files."""

from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from app import drawing, vision
from app.layout import Span

PROJECT = "/api/v1/projects/demo"


def headers(response=None):
    value = {"Idempotency-Key": str(uuid4())}
    if response is not None:
        value["If-Match"] = response.headers["etag"]
    return value


def drawing_pdf():
    stream = BytesIO()
    font = Path(__file__).parents[1] / "app" / "fonts" / "golos-regular.ttf"
    pdfmetrics.registerFont(TTFont("DrawingAPI", str(font)))
    page = Canvas(stream, pagesize=(680, 480))
    page.setFont("DrawingAPI", 10)
    for x, name in enumerate(["Обозначение", "Размер Ø Д", "Покрытие поверхности Л", "Рис"]):
        page.drawCentredString(112 + 142 * x, 350, name)
    page.drawCentredString(112, 320, "Вал 73-09")
    page.drawCentredString(112, 290, "Вал 73-11")
    page.drawCentredString(254, 305, "49h8")
    page.drawCentredString(396, 320, "нет")
    page.drawCentredString(396, 290, "Никель")
    page.drawCentredString(538, 305, "Рис. 6")
    page.showPage()
    page.setFont("DrawingAPI", 10)
    page.drawString(35, 310, "Произвольное примечание")
    page.save()
    return stream.getvalue()


def test_variant_change_invalidates_human_evidence_and_updates_shared_figure(client, monkeypatch):
    from app import worker

    monkeypatch.setenv("MODEL_SOCKET", "/test/unused")
    monkeypatch.setattr(vision, "_infer", lambda *_: pytest.fail("A literal table is not OCR"))
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200
    upload = client.post(
        PROJECT + "/documents",
        files={"file": ("unrelated-name.pdf", drawing_pdf(), "application/pdf")},
        data={"kind": "drawing"},
        headers=headers(),
    )
    assert upload.status_code == 202
    assert worker.run_once()
    version = upload.json()["document_version_id"]
    layout_path = PROJECT + f"/document-versions/{version}/layout"
    response = client.get(layout_path)
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    layout = response.json()
    assert layout["fields"] == ["diameter", "coating"]
    assert [
        (v["execution"], v["figure"], v["diameter"], v["coating"]) for v in layout["variants"]
    ] == [("09", "6", "49h8", "нет"), ("11", "6", "49h8", "Никель")]
    assert client.get(layout_path + "?page=2").json()["variants"] == []
    assert client.get(layout_path + "?page=3").status_code == 404
    assert client.get(layout_path.replace("/demo/", "/other/")).status_code == 404

    card = {"name": "Вал 73", "drawing_version_id": version, "execution": "09", "figure": "6"}
    err = client.post(PROJECT + "/cards", json={**card, "figure": "5"}, headers=headers())
    assert err.status_code == 422 and err.json()["error"]["code"] == "invalid_execution"
    url = client.post(PROJECT + "/cards", json=card, headers=headers()).headers["location"]

    def extract():
        job = client.post(
            url + "/extractions",
            json={"document_version_id": version, "pages": [1]},
            headers=headers(client.get(url)),
        )
        assert job.status_code == 202
        assert worker.run_once()
        assert client.get(job.headers["location"]).json()["status"] == "succeeded"
        return {f["field"]: f for f in client.get(url).json()["fields"]}

    first = extract()
    coating = first["coating"]["proposed"]
    assert coating["value"] == "нет" and coating["source"] == "import"
    assert "model_version" not in coating
    assert len(coating["evidence_ids"]) == 2
    decision = {
        "action": "confirm",
        "field": "coating",
        "value": "нет",
        "evidence_ids": coating["evidence_ids"],
    }
    assert (
        client.post(
            url + "/decisions", json={"items": [decision]}, headers=headers(client.get(url))
        ).status_code
        == 202
    )
    assert worker.run_once()
    before = client.get(url)
    assert any(f["confirmed"] for f in before.json()["fields"])
    assert client.patch(url, json={"figure": "1"}, headers=headers(before)).status_code == 422
    changed = client.patch(url, json={"execution": "11"}, headers=headers(before))
    assert changed.status_code == 200 and changed.json()["check_run_id"] is None
    assert not any(f["confirmed"] or f.get("proposed") for f in changed.json()["fields"])
    second = extract()
    assert second["diameter"]["proposed"]["value"] == first["diameter"]["proposed"]["value"]
    assert second["coating"]["proposed"]["value"] == "Никель"
    assert (
        client.post(
            url + "/decisions", json={"items": [decision]}, headers=headers(client.get(url))
        ).status_code
        == 422
    )
    historical = client.get(url + "/versions/" + str(before.json()["version"])).json()
    assert historical["execution"] == "09" and any(f["confirmed"] for f in historical["fields"])
    client.cookies.clear()
    assert client.get(layout_path).status_code == 401


def test_different_callouts_are_not_combined_into_one_confirmable_value(monkeypatch):
    marks = [Span("M6-6H", [0.1, 0.2, 0.06, 0.02]), Span("M9-7H", [0.4, 0.7, 0.06, 0.02])]
    sheet = drawing.Drawing(2, {"thread": marks}, [], {})

    def scan(path, region, key, deadline):
        return [
            {
                **region,
                "field": key,
                "value": region["raw_text"],
                "unit": None,
                "model_version": "test",
            }
        ]

    monkeypatch.setattr(vision, "_scan", scan)
    (item,) = vision._layout(Path("unused"), sheet, "00", "1", 100)
    assert item["value"] is None and item["issue"] == "choose_callout"
    assert item["page"] == 2 and item["related"][0]["raw_text"] == "M9-7H"


def test_repeated_layout_errors_do_not_block_the_manual_path(monkeypatch):
    def fail(*_):
        raise TimeoutError

    monkeypatch.setattr(drawing, "read_spans", fail)
    layout = drawing.describe(Path("unreadable"))
    assert layout["kind"] == "unknown" and not layout["variants"] and not layout["fields"]


def test_full_page_does_not_move_a_dimension_between_unrelated_views(tmp_path, monkeypatch):
    from app.dimensions import Dimension

    view = Dimension(length=Span("131,9", [0.25, 0.4, 0.06, 0.02]))
    sheet = drawing.Drawing(1, {}, [], {"1": view})
    monkeypatch.setenv("MODEL_SOCKET", "/test/unused")
    monkeypatch.setattr(drawing, "analyze", lambda *_: sheet)
    monkeypatch.setattr(vision, "_scan", lambda *_: pytest.fail("Wrong source used"))
    with pytest.raises(vision.VisionError, match="invalid_evidence"):
        vision.extract(
            tmp_path / "unrelated.pdf",
            execution="03",
            figure="2",
            regions=[{"page": 1, "bbox": [0, 0, 1, 1]}],
        )


def test_diameter_tolerance_case_matters_for_comparison_and_approval(api):
    from app.decisions import ValueDecision, accept
    from app.http import Problem
    from app.inspection import discrepancy

    entry = {
        "field": "diameter",
        "raw_value": "25K5",
        "proposed": {"value": "25k5", "evidence_ids": ["cell"]},
    }
    issue = discrepancy(entry, {"field": "diameter", "value": "25k5", "unit": None})
    assert issue[0] == "value_mismatch"
    confirm = ValueDecision(action="confirm", field="diameter", value="25K5", evidence_ids=["cell"])
    with pytest.raises(Problem):
        accept(entry, confirm)


def test_thread_case_and_stacked_callouts_are_preserved():
    from app.stock import marking

    assert marking("М8-6g") is None
    item = {"field": "thread", "value": "M8-6G", "quote": "M8-6G"}
    assert vision._normalize(item, "М8-6g")["value"] is None
    assert vision._normalize(item, "М8-6G 3 отв.")["value"] == "M8-6G"
