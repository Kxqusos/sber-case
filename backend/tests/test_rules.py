"""FR-19, AT-07. Deterministic training observations never imply a release decision."""

from dataclasses import replace
from uuid import uuid4

import pypdfium2 as pdf
import pytest

from app.pdf import make_sample

PROJECT = "/api/v1/projects/demo"


def key(tag=None):
    return {"Idempotency-Key": str(uuid4()), **({"If-Match": tag} if tag else {})}


def sign_in(client):
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200


def test_private_catalogue_and_edition(client):
    path = PROJECT + "/rulesets"
    assert client.get(path).status_code == 401
    sign_in(client)
    response = client.get(path)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    body = response.json()
    (profile,) = body["items"]
    assert body["next_cursor"] is None
    assert profile["id"] == "eskd-training-v1" and profile["edition"] == "2026.12.13-r1"
    assert client.get(path + "/" + profile["id"]).json() == profile
    assert client.get(path + "/unapproved").status_code == 404
    assert client.get(path + "?cursor=unknown").status_code == 400
    assert client.get(path + "?limit=0").status_code == 422
    assert client.get(path.replace("/demo/", "/other/")).status_code == 404
    assert len({r["code"] for r in profile["rules"]}) == len(profile["rules"])
    for rule in profile["rules"]:
        assert rule["status"] in {"training", "unavailable"}
        assert rule["edition"] and rule["clause"] and rule["exceptions"] and rule["applies_to"]


def field(code, value, unit=None, source_id="e"):
    return {
        "field": code,
        "confirmed": True,
        "accepted": {"value": value, "unit": unit, "evidence_ids": [source_id]},
    }


def example(figure="2"):
    return {
        "execution": "03",
        "figure": figure,
        "drawing_layout": {
            "variants": [
                {
                    "execution": "02",
                    "figure": "2",
                    "diameter": "25k5",
                    "coating": "нет",
                    "address": {"page": 1, "bbox": [0.1, 0.2, 0.3, 0.1]},
                },
                {
                    "execution": "03",
                    "figure": "2",
                    "diameter": "25k5",
                    "coating": "Хтв.24",
                    "address": {"page": 1, "bbox": [0.1, 0.4, 0.3, 0.1]},
                },
            ]
        },
    }


@pytest.mark.parametrize(
    ("key_", "value", "unit", "source", "status"),
    [
        ("length", "179.6", "mm", "179,6−0,2", "passed"),
        ("length", "179.6", "mm", "179,6 см", "needs_review"),
        ("length", "179.6", "mm", "Участок 179,6", "needs_review"),
        ("length", "179.6", "mm", "179,61", "needs_review"),
        ("length", "179.6", "cm", "179,6", "failed"),
        ("mass", "3.59", "kg", "13,59", "needs_review"),
        ("material", "ВЧ50", None, "Материал-заменитель ВЧ50", "needs_review"),
        ("material", "ВЧ45", None, "ВЧ45", "needs_review"),
        ("mass", "80", "kg", "Пятно контакта 80%", "needs_review"),
        ("mass", "1", "kg", "Вал 1 Масса 3,59", "needs_review"),
        ("diameter", "25k5", None, "25k5", "passed"),
        ("diameter", "25K5", None, "25k5", "failed"),
        ("coating", "Хтв.24", None, "Хтв.24", "passed"),
        ("coating", "нет", None, "нет", "failed"),
        ("contact_patch", "80", "%", "5. Пятно контакта 80%.", "passed"),
        ("contact_patch", "80", "%", "Пятно контакта 80%.", "needs_review"),
        ("contact_patch", "80", "%", "5. Пятно контакта 70%.", "needs_review"),
        ("contact_patch", "80", "%", "5. Пятно контакта 80%. 6. Примечание", "needs_review"),
        ("allowed_defects", "10. Допускаются поры", None, "10. Допускаются поры", "passed"),
        ("allowed_defects", "10. Допускаются поры", None, "9. Не допускаются поры", "needs_review"),
        ("prohibited_defects", "9. Допускаются поры", None, "9. Не допускаются поры", "failed"),
        (
            "nitriding",
            "2. Азотировать",
            None,
            "Техническая характеристика 2. Азотировать",
            "needs_review",
        ),
    ],
)
def test_specific_scope_and_exceptions(api, key_, value, unit, source, status):
    from app.rules import evaluate

    refs = {"e": {"raw_text": source, "address": {"page": 1}}}
    results = evaluate(example(), [field(key_, value, unit)], refs)
    report = next(r for r in results if r["field"] == key_)
    assert report["status"] == status
    assert report["evidence_ids"] == ["e"] and report["basis"] == "standard"
    assert report["rule_code"]
    assert all(r["field"] != "inventory" for r in results)


def test_matching_variant_needs_its_specific_table_row(api):
    from app.rules import evaluate

    row = example()
    data = row["drawing_layout"]["variants"]
    refs = {"other": {"address": data[0]["address"]}, "mine": {"address": data[1]["address"]}}
    match = evaluate(row, [], refs)[0]
    assert match["status"] == "passed" and match["evidence_ids"] == ["mine"]
    assert evaluate(example("1"), [], refs)[0]["status"] == "failed"
    assert evaluate(example(), [], {})[0]["status"] == "needs_review"
    assert evaluate({"drawing_layout": None}, [], {})[0]["status"] == "unavailable"
    absent = evaluate(row, [field("coating", "Хтв.24", source_id="outside")], refs)
    coating = next(r for r in absent if r["field"] == "coating")
    assert coating["status"] == "needs_review" and coating["evidence_ids"] == []


def test_title_checks_use_the_matching_page_stamp_and_exact_attribute(
    client, tmp_path, monkeypatch
):
    from app import corpus, retrieval, rules, worker
    from app.db import engine
    from app.evidence import EvidenceInput, insert

    sign_in(client)
    sample = tmp_path / "drawing.pdf"
    make_sample(sample, "TITLE")
    response = client.post(
        PROJECT + "/documents",
        headers=key(),
        data={"kind": "drawing"},
        files={"file": (sample.name, sample.read_bytes(), "application/pdf")},
    )
    assert response.status_code == 202 and worker.run_once()
    version = response.json()["document_version_id"]
    row = {**example(), "project_id": "demo", "drawing_version_id": version}
    box = {"type": "pdf", "page": 1, "bbox": [0.6, 0.6, 0.3, 0.3]}
    part = {
        "kind": "title",
        "text": "Вал 1 Масса 3,59 ВЧ45",
        "address": box,
        "metadata": {"designation": "Вал 1", "mass": "3,59", "material": "ВЧ45"},
    }
    monkeypatch.setattr(corpus, "chunks", lambda *a, **k: [part])
    assert retrieval.run_once(document_version_id=version, text_only=True)
    with engine.begin() as db:

        def verify(key_, value, raw, *, x=0.7):
            address = {**box, "bbox": [x, 0.75, 0.06, 0.03]}
            link = insert(db, "demo", version, EvidenceInput(address=address), raw)
            entry = field(key_, value, "kg" if key_ == "mass" else None, link["id"])
            evidence = rules.sources(db, row, [entry])
            results = rules.evaluate(row, [entry], evidence)
            return next(r for r in results if r["field"] == key_)

        assert verify("mass", "80", "Пятно контакта 80%")["status"] == "needs_review"
        assert verify("mass", "1", part["text"])["status"] == "needs_review"
        assert verify("mass", "3.59", part["text"])["status"] == "needs_review"
        assert verify("mass", "3.59", "3,59", x=0.1)["status"] == "needs_review"
        assert verify("material", "ВЧ50", "ВЧ50")["status"] == "needs_review"
        assert verify("material", "ВЧ45", "ВЧ45")["status"] == "passed"
        mass = verify("mass", "3.59", "3,59")
        assert mass["status"] == "passed" and len(mass["evidence_ids"]) == 2
        assert not rules._contains(box, {**box, "page": 2})


def test_run_and_report_keep_the_exact_edition_until_inputs_change(client, tmp_path, monkeypatch):
    from app import rules, vision, worker

    sign_in(client)
    path = tmp_path / "test.pdf"
    make_sample(path, "DRAFT")
    upload = client.post(
        PROJECT + "/documents",
        files={"file": ("a.pdf", path.read_bytes(), "application/pdf")},
        data={"kind": "drawing"},
        headers=key(),
    )
    assert upload.status_code == 202 and worker.run_once()
    drawing = upload.json()["document_version_id"]
    create = client.post(
        PROJECT + "/cards",
        headers=key(),
        json={"name": "Деталь", "drawing_version_id": drawing, "execution": "00", "figure": "1"},
    )
    url = create.headers["location"]

    def post(action, request):
        current = client.get(url)
        res = client.post(url + "/" + action, headers=key(current.headers["etag"]), json=request)
        assert res.status_code == 202, res.text
        assert worker.run_once()
        job = client.get(res.headers["location"]).json()
        assert job["status"] == "succeeded", job.get("error")
        return client.get(url).json()

    monkeypatch.setattr(
        vision,
        "extract",
        lambda *a, **kw: [
            {
                "field": "length",
                "value": "27.4",
                "unit": "mm",
                "model_version": "test",
                "raw_text": "27,4",
                "page": 1,
                "bbox": [0.2, 0.4, 0.08, 0.05],
            }
        ],
    )
    first = post("extractions", {"document_version_id": drawing, "pages": [1]})
    assert first["ruleset_id"] == rules.RULESET_ID
    assert "rule_needs_review" in first["blockers"]
    length = next(f for f in first["fields"] if f["field"] == "length")
    report = post(
        "decisions",
        {
            "items": [
                {
                    "action": "confirm",
                    "field": "length",
                    "value": "27.4",
                    "unit": "mm",
                    "evidence_ids": length["proposed"]["evidence_ids"],
                }
            ]
        },
    )
    before = client.get(url + "/checks").json()["items"][0]
    result = next(t for t in before["results"] if t.get("rule_code") == "dimension_units")
    assert (
        result["status"] == "passed"
        and result["evidence_ids"] == length["proposed"]["evidence_ids"]
    )
    assert before["ruleset_id"] == rules.RULESET_ID and before["status"] == "unavailable"
    assert report["stage"] == "review" and "rules_unavailable" in report["blockers"]
    after = post("reports", {"mode": "draft"})
    assert after["ruleset_id"] == report["ruleset_id"] and after["blockers"] == report["blockers"]
    file = client.get(url + "/reports").json()["items"][0]
    assert file["check_run_id"] == before["id"]
    with pdf.PdfDocument(client.get(file["content_url"]).content) as doc:
        pages = []
        for page in doc:
            layer = page.get_textpage()
            pages.append(layer.get_text_bounded())
            layer.close()
            page.close()
        text = " ".join(" ".join(pages).split())
        for label in (
            "Черновик",
            rules.EDITION,
            "ГОСТ 2.307-2011",
            "4.7–4.8",
            "Проверено",
            "Недоступно",
        ):
            assert label in text

    monkeypatch.setattr(
        rules,
        "RULES",
        tuple(
            replace(rule, status="unavailable") if rule.code == "dimension_units" else rule
            for rule in rules.RULES
        ),
    )
    later = post("checks", {"reason": "Отключена учебная проверка длины"})
    last = client.get(url + "/checks").json()["items"][0]
    assert (
        next(t for t in last["results"] if t.get("rule_code") == "dimension_units")["status"]
        == "unavailable"
    )
    assert "rules_unavailable" in later["blockers"]
    assert client.get(url + f"/checks?version={before['version']}").json()["items"] == [before]
    updated = client.patch(
        url, headers=key(client.get(url).headers["etag"]), json={"execution": "01", "figure": "2"}
    ).json()
    assert updated["check_run_id"] is None and updated["ruleset_id"] is None
    assert (
        client.get(url + f"/versions/{report['version']}").json()["ruleset_id"] == rules.RULESET_ID
    )
