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


@pytest.mark.parametrize(
    "field,value,raw,confirmed",
    [
        ("length", "367", "", True),
        ("length", "367", "367", False),
        ("material", "БрАЖ9", "", False),
        ("diameter", "62H7", "", False),
        ("diameter", "62h7", "Ø62H7", False),
        ("thread", "M8-6H", "M8-6g", False),
        ("coating", "Хтв.50", "Покрытие не требуется.", False),
        ("nitriding", "Азотировать поверхность.", "Другая запись", False),
    ],
)
def test_unknown_drawing_rejects_empty_or_irrelevant_marks(
    client, draft, field, value, raw, confirmed
):
    from app.db import engine
    from app.evidence import EvidenceInput, insert

    root, card, drawing = draft
    with engine.begin() as db:
        region = EvidenceInput(address={"type": "pdf", "page": 1, "bbox": [0.2, 0.3, 0.06, 0.02]})
        ref = insert(db, root.rsplit("/", 1)[-1], drawing, region, raw)
        source = {"value": value, "evidence_ids": [ref["id"]]}
        if field == "length":
            source["unit"] = "mm"
        reading = {
            "field": field,
            "confirmed": confirmed,
            "accepted" if confirmed else "proposed": source,
        }
        set_readings(db, drawing, "unknown", [reading])
    plan = client.get(card + "/process-plan").json()
    assert not plan["operations"] and plan["part_kind"] == "unknown"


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
    assert plan["length_basis"] == "proposed"
    if confirm_thread:
        assert thread in links
        assert plan["tool_previews"] == []
        assert {r["row_number"] for r in plan["tool_matches"]} == {10, 11, 13}
        assert all(
            r["quantity_check"] == "not_checked" and r["shortage"] is None
            for r in plan["tool_matches"]
        )
    else:
        assert plan["tool_matches"] == []
        assert {r["row_number"] for r in plan["tool_previews"]} == {10, 11, 13}
        assert all(
            r["quantity_check"] == "not_checked" and r["shortage"] is None
            for r in plan["tool_previews"]
        )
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


def provisional_fields(db, draft, lengths=("125−0,2",), threads=("М5-6Н",)):
    from app.evidence import EvidenceInput, insert

    root, _, drawing = draft
    fields = []
    for key, value, texts in (("length", "125", lengths), ("thread", "M5-6H", threads)):
        ids = []
        for i, raw in enumerate(texts):
            region = EvidenceInput(
                address={"type": "pdf", "page": 1, "bbox": [0.2, 0.2 + i * 0.1, 0.3, 0.08]},
                execution="03",
                figure="2",
            )
            ids.append(insert(db, root.split("/")[-1], drawing, region, raw)["id"])
        proposed = {"value": value, "evidence_ids": ids, "reading_status": "read"}
        if key == "length":
            proposed.update(unit="mm", lower="-0.2")
        fields.append({"field": key, "confirmed": False, "proposed": proposed})
    set_readings(db, drawing, "shaft", fields)


@pytest.mark.parametrize("case", ["findings", "mismatched", "ambiguous"])
def test_suspect_dimensions_and_thread_callouts_do_not_drive_screening(client, draft, case):
    from app.db import engine
    from app.inventory import import_snapshot

    _, card, drawing = draft
    with engine.begin() as db:
        import_snapshot(db, workbook(), AS_OF)
        if case == "findings":
            provisional_fields(db, draft)
            issues = [{"state": "open", "field": k} for k in ("length", "thread")]
            db.execute(
                text("UPDATE cards SET findings=:issues WHERE drawing_version_id=:drawing"),
                {"drawing": drawing, "issues": json.dumps(issues)},
            )
        elif case == "mismatched":
            provisional_fields(db, draft, ("145−0,2",), ("М52-6Н",))
        else:
            provisional_fields(db, draft, ("125 или 145",), ("М5-6Н", "М8-6Н"))
    plan = client.get(card + "/process-plan").json()
    assert plan["length_basis"] == "missing"
    assert plan["tool_previews"] == plan["tool_matches"] == []
    assert plan["selected_tool"] is None


@pytest.mark.parametrize("lengths", [("125−0,2", "140−0,2"), ("125+0,2",), ("125",), ("",)])
def test_auto_screen_requires_unambiguous_dimension_and_signed_deviation(client, draft, lengths):
    from app.db import engine

    _, card, _ = draft
    with engine.begin() as db:
        provisional_fields(db, draft, lengths=lengths)
    plan = client.get(card + "/process-plan").json()
    assert plan["length_basis"] == "missing"


def test_proposal_preserves_card_and_only_uses_the_selected_register(client, draft, monkeypatch):
    from app import plan_model
    from app.db import engine
    from app.equipment import import_equipment
    from app.retrieval import run_once

    root, card, drawing = draft
    with engine.begin() as db:
        provisional_fields(db, draft)
        db.execute(
            text("UPDATE cards SET batch_size=57 WHERE drawing_version_id=:drawing"),
            {"drawing": drawing},
        )
    first, _ = import_equipment(equipment_pdf(second="120"), "first.pdf")
    second, _ = import_equipment(equipment_pdf(second="400"), "second.pdf")
    for version in (first, second):
        assert run_once(document_version_id=version, text_only=True)
    before = client.get(card)
    url = card + "/process-plan"
    plan = client.get(url, params={"equipment_version_id": second}).json()
    assert plan["length_basis"] == "proposed" and plan["batch_size"] == 57

    def choose(current, menus):
        assert "route_check" not in current
        assert current == {k: v for k, v in plan.items() if k != "route_check"}
        assert current["equipment_version_id"] == second
        return {key: next(iter(options)) for key, options in menus.items()}

    monkeypatch.setenv("MODEL_SOCKET", "/test/unused")
    monkeypatch.setattr(plan_model, "_complete", choose)
    response = client.post(
        url + "/proposal", json={"version": plan["version"], "equipment_version_id": second}
    )
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    proposal = response.json()
    assert proposal["status"] == "generated" and proposal["model"] and proposal["prompt_version"]
    for key in ("card_id", "version", "input_version", "equipment_version_id"):
        assert proposal[key] == plan[key]
    assert proposal["blank"]["evidence_ids"] == plan["operations"][0]["evidence_ids"]
    assert [(s["number"], s["evidence_ids"]) for s in proposal["steps"]] == [
        (op["number"], op["evidence_ids"]) for op in plan["operations"]
    ]
    for step in proposal["steps"]:
        for evidence_id in step["evidence_ids"]:
            assert (
                client.get(root + "/evidence/" + evidence_id).json()["document_version_id"]
                == drawing
            )
    after = client.get(card)
    assert after.headers["etag"] == before.headers["etag"] and after.json() == before.json()
    with engine.connect() as db:
        assert (
            db.scalar(
                text("SELECT count(*) FROM card_versions WHERE card_id=:id"),
                {"id": plan["card_id"]},
            )
            == 1
        )
        assert (
            db.scalar(
                text("SELECT count(*) FROM review_jobs WHERE card_id=:id"), {"id": plan["card_id"]}
            )
            == 0
        )


def test_proposal_checks_access_version_and_register_before_inference(client, draft, monkeypatch):
    from app import plan_model

    root, card, drawing = draft
    url = card + "/process-plan/proposal"
    monkeypatch.setattr(plan_model, "propose", lambda _: pytest.fail("Unexpected model invocation"))
    assert (
        client.post(
            url, headers={"Origin": "https://other.invalid"}, json={"version": 1}
        ).status_code
        == 403
    )
    assert (
        client.post(url.replace(root, "/api/v1/projects/other"), json={"version": 1}).status_code
        == 404
    )
    assert client.post(url, json={"version": 1, "equipment_version_id": drawing}).status_code == 404
    for invalid in (
        {"version": True},
        {"version": 0},
        {"version": "1"},
        {"version": 1, "operations": []},
    ):
        assert client.post(url, json=invalid).status_code == 422
    changed = client.patch(
        card,
        json={"batch_size": 8},
        headers={"Idempotency-Key": str(uuid4()), "If-Match": client.get(card).headers["etag"]},
    )
    assert changed.status_code == 200 and changed.json()["input_version"] == 1
    stale = client.post(url, json={"version": 1})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    client.cookies.clear()
    assert client.post(url, json={"version": changed.json()["version"]}).status_code == 401


@pytest.mark.parametrize("change,status", [("session", 401), ("version", 409), ("register", 409)])
def test_proposal_discards_model_output_when_access_or_inputs_change(
    client, draft, monkeypatch, change, status
):
    from app import plan_model
    from app.db import engine
    from app.equipment import import_equipment
    from app.http import fingerprint

    _, card, _ = draft
    with engine.begin() as db:
        provisional_fields(db, draft)
    token = fingerprint(client.cookies["session"])

    def while_model_runs(plan):
        assert plan["operations"]
        with engine.begin() as db:
            if change == "session":
                db.execute(text("DELETE FROM sessions WHERE token_hash=:token"), {"token": token})
            elif change == "version":
                db.execute(
                    text("UPDATE cards SET version=version+1 WHERE id=:card"),
                    {"card": plan["card_id"]},
                )
            else:
                import_equipment(equipment_pdf(), "added.pdf")
        return {"model": "do-not-return", "status": "generated"}

    monkeypatch.setattr(plan_model, "propose", while_model_runs)
    response = client.post(card + "/process-plan/proposal", json={"version": 1})
    assert response.status_code == status
    assert response.json()["error"]["code"] == (
        "session_required" if status == 401 else "version_conflict"
    )
    assert "do-not-return" not in response.text


def test_proposal_keeps_fallback_separate_from_insufficient_input(client, draft, monkeypatch):
    from threading import BoundedSemaphore

    from app import plan_model, process_plan
    from app.db import engine

    _, card, _ = draft
    url = card + "/process-plan/proposal"
    monkeypatch.delenv("MODEL_SOCKET", raising=False)
    empty = client.post(url, json={"version": 1, "equipment_version_id": None}).json()
    assert empty["status"] == "insufficient" and not empty["steps"] and empty["blank"] is None
    with engine.begin() as db:
        provisional_fields(db, draft)
    fallback = client.post(url, json={"version": 1}).json()
    assert fallback["status"] == "fallback" and fallback["model"] is None
    assert fallback["blank"]["evidence_ids"] and fallback["steps"] == []

    monkeypatch.setattr(process_plan, "_slots", BoundedSemaphore(0))
    monkeypatch.setattr(plan_model, "propose", lambda _: pytest.fail("No free inference slots"))
    assert client.post(url, json={"version": 1}).json() == fallback
