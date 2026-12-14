"""Novel synthetic PDFs use only their own legible features, irrespective of filename."""

from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from test_drawing import headers

from app import drawing, vision


def sheet(name="Втулка 719", diameter="Ø37H7", *, marks=True, blank=False, alternative=None):
    output = BytesIO()
    font = Path(__file__).parents[1] / "app" / "fonts" / "golos-regular.ttf"
    pdfmetrics.registerFont(TTFont("NovelDrawing", str(font)))
    pdf = Canvas(output, pagesize=(800, 550))
    pdf.setFont("NovelDrawing", 11)
    if not blank:
        pdf.drawString(580, 110, name)
        pdf.drawString(660, 80, "Масса")
        pdf.drawString(730, 80, "Масштаб")
    if not blank and marks:
        pdf.drawCentredString(676, 60, "0,84")
        pdf.drawString(490, 38, "Сталь 40Х ГОСТ 4543-2016")
        pdf.circle(155, 350, 90)
        pdf.circle(155, 350, 48)
        pdf.line(190, 385, 230, 425)
        pdf.line(230, 425, 285, 425)
        pdf.drawString(231, 430, diameter)
        if alternative:
            pdf.drawString(175, 300, alternative)
        pdf.drawString(120, 210, "4 отв. M8x1,25-6H")
        pdf.drawString(460, 380, "1. Азотировать указанные поверхности.")
        pdf.drawString(460, 358, "2. Покрытие наружной поверхности Хтв.11.")
        pdf.drawString(460, 336, "3. Поры на торце не допускаются.")
    pdf.showPage()
    pdf.save()
    return output.getvalue()


@pytest.mark.parametrize("name,diameter", [("Втулка 719", "Ø37H7"), ("Плита 285", "Ø62,5h8")])
def test_native_generic_features_do_not_depend_on_filename(tmp_path, monkeypatch, name, diameter):
    monkeypatch.delenv("MODEL_SOCKET", raising=False)
    data = sheet(name, diameter)
    copies = []
    for filename in ("shaft-file.pdf", "housing-1.pdf"):
        path = tmp_path / filename
        path.write_bytes(data)
        layout = drawing.describe(path)
        assert layout["kind"] == "unknown" and layout["designation"] == name
        assert {
            "mass",
            "diameter",
            "material",
            "thread",
            "nitriding",
            "coating",
            "prohibited_defects",
        } <= set(layout["fields"])
        readings = vision.extract(
            path, execution="00", figure="1", regions=[{"page": 1, "bbox": vision.FULL_PAGE}]
        )
        values = {r["field"]: r for r in readings}
        assert values["diameter"]["value"] == diameter[1:]
        assert values["diameter"]["raw_text"] == diameter
        assert values["thread"]["value"] == "M8X1.25-6H"
        assert values["material"]["value"] == "40Х" and values["mass"]["value"] == "0.84"
        assert "Хтв.11" in values["coating"]["value"]
        assert all(r["source"] == "import" and r["bbox"] != vision.FULL_PAGE for r in readings)
        copies.append(readings)
    assert copies[0] == copies[1]


@pytest.mark.parametrize(
    "changes",
    [
        {"diameter": "Ø48"},
        {"diameter": "Ø0H7"},
        {"diameter": "Ø52H7, Ø42H7"},
        {"diameter": "Не обрабатывать Ø37H7"},
        {"alternative": "Ø37H7"},
        {"alternative": "Ø68k6"},
    ],
)
def test_unqualified_in_note_and_competing_diameters_are_not_chosen(tmp_path, changes):
    path = tmp_path / "ambiguous.pdf"
    path.write_bytes(sheet(**changes))
    fields = drawing.describe(path)["fields"]
    assert "diameter" not in fields
    assert "thread" in fields and "material" in fields


@pytest.mark.parametrize("blank", [False, True])
def test_empty_or_stamp_alone_cannot_suggest_a_route(tmp_path, monkeypatch, blank):
    monkeypatch.delenv("MODEL_SOCKET", raising=False)
    path = tmp_path / "shaft.pdf"
    path.write_bytes(sheet(marks=False, blank=blank))
    layout = drawing.describe(path)
    assert layout["kind"] == "unknown" and layout["fields"] == []
    with pytest.raises(vision.VisionError, match="model_unavailable"):
        vision.extract(
            path, execution="00", figure="1", regions=[{"page": 1, "bbox": vision.FULL_PAGE}]
        )


def test_unknown_drawing_import_review_and_plan_backed_by_own_evidence(client, monkeypatch):
    from app import plan_model, worker
    from app.http import PROJECT

    monkeypatch.delenv("MODEL_SOCKET", raising=False)
    project = uuid4().hex
    monkeypatch.setitem(PROJECT, "id", project)
    root = f"/api/v1/projects/{project}"
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200
    upload = client.post(
        root + "/documents",
        files={"file": ("Вал 1.pdf", sheet(), "application/pdf")},
        data={"kind": "drawing"},
        headers=headers(),
    )
    assert upload.status_code == 202 and worker.run_once()
    source = upload.json()["document_version_id"]
    card = client.post(
        root + "/cards",
        json={"drawing_version_id": source, "execution": "00", "figure": "1", "name": "Корпус 12"},
        headers=headers(),
    ).headers["location"]
    job = client.post(
        card + "/extractions",
        json={"document_version_id": source, "pages": [1]},
        headers=headers(client.get(card)),
    )
    assert job.status_code == 202 and worker.run_once()
    assert client.get(job.headers["location"]).json()["status"] == "succeeded"
    plan = client.get(card + "/process-plan").json()
    assert plan["part_kind"] == "unknown"
    assert [s["kind"] for s in plan["operations"]] == [
        "preparation",
        "turning",
        "threading",
        "finishing",
        "finishing",
        "inspection",
    ]
    assert "37H7" in plan["operations"][1]["reason"]
    assert not plan["operations"][1]["machines"]
    for op in plan["operations"]:
        assert op["evidence_ids"]
        for eid in op["evidence_ids"]:
            proof = client.get(root + "/evidence/" + eid).json()
            assert proof["document_version_id"] == source and proof["raw_text"]
    monkeypatch.setenv("MODEL_SOCKET", "/test/unused")
    monkeypatch.setattr(
        plan_model, "_complete", lambda _, menus: {k: next(iter(v)) for k, v in menus.items()}
    )
    proposal = client.post(
        card + "/process-plan/proposal", json={"version": plan["version"]}
    ).json()
    assert proposal["status"] == "generated"
    assert [s["evidence_ids"] for s in proposal["steps"]] == [
        s["evidence_ids"] for s in plan["operations"]
    ]
