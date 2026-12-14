"""Use new PDF geometry to prepare a draft and keep handbook estimates out of norms."""

from decimal import Decimal
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from test_calculation_api import INPUTS
from test_drawing import headers
from test_plan_edit import edit


def sheet(*marks):
    output = BytesIO()
    font = Path(__file__).parents[1] / "app" / "fonts" / "golos-regular.ttf"
    pdfmetrics.registerFont(TTFont("DimensionSheet", str(font)))
    pdf = Canvas(output, pagesize=(800, 550))
    pdf.setFont("DimensionSheet", 11)
    pdf.drawString(580, 110, "Фланец 563")
    pdf.drawString(660, 80, "Масса")
    pdf.drawString(730, 80, "Масштаб")
    pdf.drawCentredString(676, 60, "0,58")
    pdf.drawString(490, 38, "Сталь 40Х ГОСТ 4543-2016")
    pdf.circle(175, 300, 127)
    for i, label in enumerate(marks):
        y = 410 - 95 * i
        pdf.circle(175, y - 28, 8)
        pdf.line(181, y - 22, 335, y)
        pdf.drawString(336, y + 3, label)
    pdf.showPage()
    pdf.save()
    return output.getvalue()


@pytest.fixture
def project(client, monkeypatch):
    from app.http import PROJECT

    monkeypatch.delenv("MODEL_SOCKET", raising=False)
    monkeypatch.setitem(PROJECT, "id", uuid4().hex)
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200
    return "/api/v1/projects/" + PROJECT["id"]


def analyze(client, project, pdf, filename="Вал 1.pdf"):
    from app import worker

    upload = client.post(
        project + "/documents",
        files={"file": (filename, pdf, "application/pdf")},
        data={"kind": "drawing"},
        headers=headers(),
    )
    assert upload.status_code == 202 and worker.run_once()
    source = upload.json()["document_version_id"]
    card = client.post(
        project + "/cards",
        json={"drawing_version_id": source, "execution": "00", "figure": "1", "name": "Корпус 2"},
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
    assert plan["part_kind"] == "unknown" and plan["drawing_version_id"] == source
    return card, plan


def suggestions(client, card, plan):
    result = client.get(
        card + "/process-plan/engineering/suggestions", params={"version": plan["version"]}
    )
    assert result.status_code == 200, result.text
    assert "no-store" in result.headers["cache-control"]
    data = result.json()
    assert data["version"] == plan["version"]
    assert data["equipment_version_id"] == plan["equipment_version_id"]
    return data["suggestions"]


def request_body(plan, items):
    operations = {
        op["id"]: {"id": op["id"], "shop": "", "station": "", "code": "", "transitions": []}
        for op in plan["operations"]
    }
    for item in items:
        assert item["transition"]["surface_id"] == item["surface"]["id"]
        operations[item["operation_id"]]["transitions"].append(item["transition"])
    return {
        "version": plan["version"],
        "equipment_version_id": plan["equipment_version_id"],
        "inputs": {
            "surfaces": [item["surface"] for item in items],
            "operations": list(operations.values()),
        },
    }


def test_suggest_preview_save_and_reload_with_independent_estimates(client, project):
    marks = ["4 отв. Ø10 глуб. 12,5", "2 отв. М12x1,75-6H глуб. 20", "Ø45h6 L=30"]
    card, plan = analyze(client, project, sheet(*marks))
    before = client.get(card)
    url = card + "/process-plan/engineering"
    items = suggestions(client, card, plan)
    assert len(items) == 3
    expected = {
        "drilling": (marks[0], "10", "inner", "0.26", 146),
        "tapping": (marks[1], "12", "inner", "0.192", 147),
        "turning": (marks[2], "45", "outer", None, None),
    }
    assert {s["transition"]["method"] for s in items} == expected.keys()
    assert any("М12×1,75-6H" in s["surface"]["name"] for s in items)
    body = request_body(plan, items)
    preview = client.post(url + "/preview", json=body)
    assert preview.status_code == 200, preview.text
    study = preview.json()
    results = {t["id"]: t for op in study["operations"] for t in op["transitions"]}
    assert all(op["basic_min"] is None for op in study["operations"])
    for item in items:
        surface, move = item["surface"], item["transition"]
        label, size, kind, minutes, page = expected[move["method"]]
        assert surface["kind"] == kind and Decimal(surface["nominal_mm"]) == Decimal(size)
        assert surface["lower_mm"] is None and surface["upper_mm"] is None
        proof = client.get(project + "/evidence/" + surface["evidence_id"]).json()
        assert proof["document_version_id"] == plan["drawing_version_id"]
        assert proof["address"]["page"] == 1 and proof["address"]["bbox"] != [0, 0, 1, 1]
        assert proof["raw_text"].replace(" ", "") == label.replace(" ", "")
        result = results[move["id"]]
        assert result["time_min"] is None and not move.get("mode")
        if minutes:
            assert Decimal(result["estimate"]["time_min"]) == Decimal(minutes)
            assert result["estimate"]["page"] == page
        else:
            assert not move.get("estimate") and not result.get("estimate")
    assert client.get(card).json() == before.json()
    saved = client.put(url, json=body, headers=headers(before))
    assert saved.status_code == 200, saved.text
    current = client.get(card + "/process-plan").json()
    assert current["engineering"] == study and not current["route_check"]["complete"]
    assert not current.get("time_summary")
    assert not suggestions(client, card, current)
    assert client.get(url + "/suggestions", params={"version": plan["version"]}).status_code == 409


def test_renaming_does_not_change_dimensions_and_other_drawings_cannot_supply_proof(
    client, project
):
    pdf = sheet("3 отв. Ø11 глуб. 14", "2 отв. Ø9 глуб. 8")
    first, plan = analyze(client, project, pdf)
    second, copy = analyze(client, project, pdf, "housing.pdf")
    third, other = analyze(client, project, sheet("3 отв. Ø16 глуб. 9", "2 отв. Ø9 глуб. 8"))
    items = suggestions(client, first, plan)
    changed = suggestions(client, third, other)

    def dimensions(rows):
        return {
            (Decimal(s["surface"]["nominal_mm"]), Decimal(e["length_mm"]), e["count"])
            for s in rows
            if (e := s["transition"].get("estimate"))
        }

    assert (
        dimensions(items)
        == dimensions(suggestions(client, second, copy))
        == {
            (11, 14, 3),
            (9, 8, 2),
        }
    )
    assert dimensions(changed) == {(16, 9, 3), (9, 8, 2)}
    body = request_body(plan, items)
    body["inputs"]["surfaces"][0]["evidence_id"] = changed[0]["surface"]["evidence_id"]
    url = first + "/process-plan/engineering"
    assert client.post(url + "/preview", json=body).status_code == 422
    params = {"version": plan["version"]}
    path = url + "/suggestions"
    assert (
        client.get(path.replace(project, "/api/v1/projects/other"), params=params).status_code
        == 404
    )
    client.cookies.clear()
    assert client.get(path, params=params).status_code == 401


def test_suggestions_do_not_replace_existing_operation_calculation(client, project):
    card, plan = analyze(client, project, sheet("Ø45h6 L=30", "2 отв. Ø9 глуб. 8"))
    url = card + "/process-plan"
    initial = suggestions(client, card, plan)
    target = next(s["operation_id"] for s in initial if s["transition"]["method"] == "turning")
    steps = [edit(op) for op in plan["operations"]]
    operation = next(op for op in steps if op["id"] == target)
    operation["calculation"] = INPUTS | {"diameter_mm": "45", "length_mm": "30"}
    saved = client.put(
        url,
        json={"equipment_version_id": plan["equipment_version_id"], "operations": steps},
        headers=headers(client.get(card)),
    )
    assert saved.status_code == 200, saved.text
    current = client.get(url).json()
    assert next(op for op in current["operations"] if op["id"] == target)["calculation"]
    remaining = suggestions(client, card, current)
    assert [s["transition"]["method"] for s in remaining] == ["drilling"]
    assert client.get(card).json() == saved.json()


def test_repeated_numeric_callouts_do_not_generate_two_estimates(client, project):
    card, plan = analyze(
        client, project, sheet("4 отв. Ø10 глуб. 12,5", "4 отв. Ø10,0 глуб. 12,50")
    )
    items = suggestions(client, card, plan)
    assert len({s["surface"]["evidence_id"] for s in items}) == 2
    assert all(not s["transition"].get("estimate") and "повторно" in s["note"] for s in items)


def test_separate_thread_groups_keep_distinct_evidence_and_handbook_scope(client, project):
    card, plan = analyze(client, project, sheet("2 отв. М12-6H глуб. 20", "2 отв. M8-6H глуб. 8"))
    items = suggestions(client, card, plan)
    assert len(items) == 2
    taps = {i["surface"]["nominal_mm"]: i["transition"] for i in items}
    assert taps["12"]["estimate"]["length_mm"] == "20"
    assert not taps["8"].get("estimate")
    assert not plan["selected_tool"] and not plan["tool_matches"]


def test_first_geometry_save_keeps_norms_for_an_unrelated_operation(client, project):
    from test_timing_api import record, request_for

    card, plan = analyze(client, project, sheet("4 отв. Ø10 глуб. 12,5"))
    assert [op["kind"] for op in plan["operations"]] == ["preparation", "drilling"]
    data = request_for(plan)
    data["operations"][1]["items"] = []
    before = record(client, card, data)
    plan = client.get(card + "/process-plan").json()
    original = plan["operations"][0]["timing"]
    body = request_body(plan, suggestions(client, card, plan))
    saved = client.put(card + "/process-plan/engineering", json=body, headers=headers(before))
    assert saved.status_code == 200, saved.text
    plan = client.get(card + "/process-plan").json()
    assert plan["operations"][0]["timing"] == original
    assert plan["time_summary"]["timed_count"] == 1
    assert plan["operations"][1]["transition_basis"]["transitions"]
    assert any("установ перехода" in issue["message"] for issue in plan["engineering"]["issues"])


def test_manual_correction_cannot_be_undone_by_an_overlapping_source(client, project):
    from app import worker

    card, plan = analyze(client, project, sheet("2 отв. M12-6H глуб. 20"))
    (item,) = suggestions(client, card, plan)
    decision = {
        "action": "correct",
        "field": "thread",
        "value": "M14-6H",
        "reason": "Уточнено по выноске",
        "evidence_ids": [item["surface"]["evidence_id"]],
    }
    response = client.post(
        card + "/decisions", json={"items": [decision]}, headers=headers(client.get(card))
    )
    assert response.status_code == 202 and worker.run_once()
    updated = client.get(card + "/process-plan").json()
    assert not suggestions(client, card, updated)


def test_no_marks_survive_switch_to_another_execution(client, project):
    card, plan = analyze(client, project, sheet("4 отв. Ø10 глуб. 12,5"))
    assert suggestions(client, card, plan)
    response = client.patch(
        card, json={"execution": "02", "figure": "3"}, headers=headers(client.get(card))
    )
    assert response.status_code == 200
    updated = client.get(card + "/process-plan").json()
    assert not suggestions(client, card, updated)
    assert not updated["operations"]
