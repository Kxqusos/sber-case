"""Read-only planning uses one drawing, one optional register and the card's stock snapshot."""

import json
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_equipment import equipment_pdf
from test_inventory import AS_OF, workbook
from test_search import document


@pytest.fixture
def draft(client, monkeypatch):
    from app.http import PROJECT

    # Other modules publish immutable s15 and equipment PDFs in the shared test schema.
    # A separate project keeps the single-register case independent of collection order.
    project = uuid4().hex
    monkeypatch.setitem(PROJECT, "id", project)
    root = f"/api/v1/projects/{project}"
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200
    drawing = uuid4().hex
    document(drawing, project=project)
    created = client.post(
        root + "/cards",
        headers={"Idempotency-Key": str(uuid4())},
        json={
            "name": "Вал на неизвестном чертеже",
            "execution": "03",
            "figure": "2",
            "drawing_version_id": drawing,
            "catalog_snapshot_id": "s15",
        },
    )
    assert created.status_code == 201
    return root, created.headers["location"], drawing


def set_readings(db, drawing, kind, fields):
    db.execute(
        text("UPDATE documents SET drawing_layout=:layout WHERE version_id=:drawing"),
        {"drawing": drawing, "layout": json.dumps({"kind": kind, "variants": []})},
    )
    db.execute(
        text("UPDATE cards SET stage='review',fields=:fields WHERE drawing_version_id=:drawing"),
        {"drawing": drawing, "fields": json.dumps(fields)},
    )


def test_unknown_drawing_and_private_access(client, draft):
    from app.db import engine

    root, card, drawing = draft
    url = card + "/process-plan"
    response = client.get(url)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    plan = response.json()
    assert plan["part_kind"] == "unknown" and plan["operations"] == [] and plan["warnings"]
    assert plan["equipment_sources"] == [] and plan["equipment_version_id"] is None
    assert client.get(url, params={"equipment_version_id": drawing}).status_code == 404
    review = f"{root}/document-versions/{drawing}/equipment-review"
    assert client.get(review).status_code == 404
    assert client.get(url.replace(root, "/api/v1/projects/other")).status_code == 404
    with engine.begin() as db:
        db.execute(
            text("UPDATE cards SET sample=true WHERE drawing_version_id=:drawing"),
            {"drawing": drawing},
        )
    assert client.get(url).status_code == 404


def test_legacy_card_uses_pdf_layout_without_modifying_the_saved_version(
    client, draft, monkeypatch
):
    from app import drawing
    from app.db import engine
    from app.evidence import EvidenceInput, insert

    root, card, version = draft
    address = {"type": "pdf", "page": 1, "bbox": [0.2, 0.3, 0.1, 0.1]}
    with engine.begin() as db:
        ref = insert(db, root.split("/")[-1], version, EvidenceInput(address=address), "нет")
        # A manual value from another variant must not override this PDF's table.
        fields = [
            {
                "field": key,
                "confirmed": True,
                "accepted": {"value": value, "evidence_ids": [ref["id"]]},
            }
            for key, value in (("material", "Сталь"), ("coating", "Хтв.24"))
        ]
        db.execute(
            text("UPDATE cards SET stage='review',fields=:fields WHERE drawing_version_id=:v"),
            {"v": version, "fields": json.dumps(fields)},
        )

    def describe(path, page):
        assert path.stem == version and page == 1
        return {
            "kind": "shaft",
            "variants": [{"execution": "03", "figure": "2", "coating": "нет", "address": address}],
        }

    monkeypatch.setattr(drawing, "describe", describe)
    before = client.get(card)
    plan = client.get(card + "/process-plan").json()
    assert plan["part_kind"] == "shaft"
    assert [op["kind"] for op in plan["operations"]] == ["preparation"]
    assert any("Покрытие" in note for note in plan["warnings"])
    assert client.get(card).json() == before.json()
    with engine.connect() as db:
        assert db.scalar(
            text("SELECT drawing_layout IS NULL FROM documents WHERE version_id=:v"), {"v": version}
        )


def test_register_selection_never_pools_conflicts_across_pdfs(client, draft):
    from app.db import engine
    from app.equipment import import_equipment
    from app.evidence import EvidenceInput, insert
    from app.retrieval import run_once

    root, card, drawing = draft
    # Each synthetic register contains the same foundry range. Its evidence must still
    # belong to exactly the selected version, even though the text is identical.
    with engine.begin() as db:
        region = EvidenceInput(address={"type": "pdf", "page": 1, "bbox": [0.1, 0.1, 0.2, 0.2]})
        ref = insert(db, root.split("/")[-1], drawing, region, "Точность отливки 10")
        reading = {"value": ref["raw_text"], "evidence_ids": [ref["id"]]}
        fields = [{"field": "casting_accuracy", "confirmed": False, "proposed": reading}]
        set_readings(db, drawing, "housing", fields)
    url = card + "/process-plan"
    first, _ = import_equipment(equipment_pdf(second="804"), "equipment.pdf")
    path = f"{root}/document-versions/{first}/equipment-review"
    pending = client.get(path).json()
    assert not pending["source"]["ready"] and pending["conflicts"] == []
    assert run_once(document_version_id=first, text_only=True)
    assert client.get(url).json()["equipment_version_id"] == first
    second, _ = import_equipment(equipment_pdf(second="34"), "equipment.pdf")
    assert run_once(document_version_id=second, text_only=True)
    plan = client.get(url).json()
    assert plan["equipment_version_id"] is None and plan["warnings"]
    assert plan["operations"] and not any(op["machines"] for op in plan["operations"])
    assert {s["id"] for s in plan["equipment_sources"] if s["ready"]} == {first, second}
    for version in (first, second):
        chosen = client.get(url, params={"equipment_version_id": version}).json()
        assert chosen["equipment_version_id"] == version
        casting = next(op for op in chosen["operations"] if op["kind"] == "casting")
        (foundry,) = casting["machines"]
        proof = client.get(root + "/evidence/" + foundry["evidence_id"]).json()
        assert proof["document_version_id"] == version and foundry["status"] == "unknown"
        response = client.get(f"{root}/document-versions/{version}/equipment-review")
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        review = response.json()
        assert review["source"]["id"] == version and review["source"]["ready"]
        rows = review["conflicts"]
        if version == second:
            assert rows == []
            continue
        assert {(r["row_number"], r["max_length_mm"]) for r in rows} == {
            ("42", "34"),
            ("77", "804"),
        }
        for row in rows:
            assert row["status"] == "conflict"
            proof = client.get(root + "/evidence/" + row["evidence_id"]).json()
            assert proof["document_version_id"] == first
            assert proof["address"]["page"] == row["page"]
    assert client.get(path.replace(root, "/api/v1/projects/other")).status_code == 404
    client.cookies.clear()
    assert client.get(url).status_code == client.get(path).status_code == 401


@pytest.mark.parametrize("confirm_thread", [False, True])
def test_plan_keeps_scoped_evidence_and_never_approves_tools(client, draft, confirm_thread):
    from app.db import engine
    from app.evidence import EvidenceInput, insert
    from app.inventory import import_snapshot

    root, card, drawing = draft
    project = root.split("/")[-1]
    with engine.begin() as db:
        import_snapshot(db, workbook(), AS_OF)

        def fragment(raw, execution="03", figure="2"):
            region = EvidenceInput(
                address={"type": "pdf", "page": 1, "bbox": [0.2, 0.3, 0.3, 0.1]},
                execution=execution,
                figure=figure,
            )
            return insert(db, project, drawing, region, raw)["id"]

        length = fragment("125")
        thread = fragment("M5-6H")
        other_execution = fragment("Grade-Q", execution="02")
        other_figure = fragment("999", figure="1")
        fields = []
        for key, value, unit, source in (
            ("length", "125", "mm", length),
            ("thread", "M5-6H", None, thread),
            ("material", "Grade-Q", None, other_execution),
            ("mass", "999", "kg", other_figure),
        ):
            confirmed = key == "thread" and confirm_thread
            reading = {
                "value": value,
                "unit": unit,
                "evidence_ids": [source],
                "reading_status": "read",
            }
            fields.append(
                {
                    "field": key,
                    "confirmed": confirmed,
                    "raw_value": None,
                    "accepted" if confirmed else "proposed": reading,
                }
            )
        set_readings(db, drawing, "shaft", fields)
    before = client.get(card)
    response = client.get(card + "/process-plan")
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["part_kind"] == "shaft" and plan["drawing_version_id"] == drawing
    assert (plan["execution"], plan["figure"]) == ("03", "2")
    assert plan["version"] == before.json()["version"]
    assert plan["input_version"] == before.json()["input_version"]
    links = {ref for op in plan["operations"] for ref in op["evidence_ids"]}
    assert length in links and links <= {length, thread}
    assert "Grade-Q" not in response.text
    assert plan["selected_tool"] is None and plan["catalog_snapshot_id"] == "s15"
    if confirm_thread:
        assert thread in links
        assert {r["row_number"] for r in plan["tool_matches"]} == {10, 11, 13}
        assert all(
            r["quantity_check"] == "not_checked" and r["shortage"] is None
            for r in plan["tool_matches"]
        )
    else:
        assert plan["tool_matches"] == []
    after = client.get(card)
    assert before.headers["etag"] == after.headers["etag"]
    assert before.json() == after.json()


def test_conflicting_manual_values_and_cross_execution_clauses_are_excluded(client, draft):
    from app.db import engine
    from app.evidence import EvidenceInput, insert

    root, card, drawing = draft
    project = root.split("/")[-1]
    region = {"type": "pdf", "page": 1, "bbox": [0.2, 0.2, 0.4, 0.1]}
    fields = []
    with engine.begin() as db:
        for key, value, raw in (
            ("coating", "Хтв.24", "нет"),
            ("nitriding", "2. Азотировать поверхность.", "2. Азотировать для исполнения 02."),
            ("contact_patch", "80", "5. Пятно контакта 80%."),
        ):
            link = insert(
                db, project, drawing, EvidenceInput(address=region, execution="03", figure="2"), raw
            )
            accepted = {"value": value, "evidence_ids": [link["id"]]}
            if key == "contact_patch":
                accepted.update(unit="%", scope="8 сфер Ø23,5H6")
            fields.append({"field": key, "confirmed": True, "accepted": accepted})
        set_readings(db, drawing, "shaft", fields)
        layout = {
            "kind": "shaft",
            "variants": [{"execution": "03", "figure": "2", "address": region, "coating": "нет"}],
        }
        db.execute(
            text("UPDATE documents SET drawing_layout=:layout WHERE version_id=:drawing"),
            {"layout": json.dumps(layout), "drawing": drawing},
        )
    plan = client.get(card + "/process-plan").json()
    assert [op["kind"] for op in plan["operations"]] == ["inspection"]
    control = plan["operations"][0]
    assert control["surface"] == "8 сфер Ø23,5H6" and "80 %" in control["reason"]
    assert any("Покрытие" in warning for warning in plan["warnings"])
    assert "Хтв.24" not in str(plan) and "Азотировать" not in str(plan)
