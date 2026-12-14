"""FR-29. Evidence belongs to a physical region, not to the field name."""

from copy import deepcopy

import test_review
from test_review import detect, fields, headers, reading

setup_card = test_review.case


def _groups(client, setup_card, monkeypatch):
    from app import vision, worker

    def detect_groups(*args, surfaces, **kwargs):
        marks = [
            ("6 отв. М12-6Н", "12", 6, "6Н", None),
            ("M18х1,5-6Н 2 отв.", "18", 2, "6Н", "1.5"),
            ("M10-7Н 2 отв.", "10", 2, "7Н", None),
            ("M10-7Н 2 отв.", "10", 2, "7Н", None),
        ]
        regions = []
        for i, (raw, d, count, fit, pitch) in enumerate(marks):
            area = {"page": 1, "bbox": [0.2, 0.1 + i * 0.2, 0.12, 0.05], "raw_text": raw}
            surfaces.append(
                dict(
                    area,
                    kind="tap",
                    nominal_mm=d,
                    fit=fit,
                    pitch_mm=pitch,
                    count=count,
                    lower_mm=None,
                    upper_mm=None,
                    length_mm=None,
                )
            )
            regions.append(area)
        return [
            {
                **reading("thread", None, None),
                **regions[0],
                "related": regions[1:],
                "issue": "choose_callout",
            }
        ]

    monkeypatch.setattr(vision, "extract", detect_groups)
    detect(client, setup_card)
    assert worker.run_once()
    url = setup_card[0]
    card = client.get(url)
    assert not card.json()["findings"]
    groups = fields(card.json())["thread"]["thread_groups"]
    assert [g["count"] for g in groups] == [6, 2, 2, 2]
    assert len({g["surface_evidence_id"] for g in groups if g["surface_evidence_id"]}) == 4
    return url, card, groups


def _confirm(group):
    return {
        "field": "thread",
        "action": "confirm",
        "value": group["value"],
        "evidence_ids": [group["evidence_id"]],
    }


def test_group_confirmation_is_scoped_and_atomic(client, setup_card, monkeypatch):
    from app import worker

    url, card, groups = _groups(client, setup_card, monkeypatch)

    def submit(cur, batch):
        return client.post(
            url + "/decisions", headers=headers(cur.headers["etag"]), json={"items": batch}
        )

    decisions = [_confirm(g) for g in groups]
    for wrong in [
        decisions[0],
        dict(decisions[2], value="M12-6Н"),
        dict(decisions[1], evidence_ids=[groups[1]["surface_evidence_id"]]),
    ]:
        assert submit(card, [decisions[0], wrong]).status_code == 422
    assert client.get(url).json() == card.json()
    assert submit(card, [decisions[2]]).status_code == 202 and worker.run_once()
    newer = client.get(url)
    thread = fields(newer.json())["thread"]
    assert not thread["confirmed"]
    assert [g["confirmed"] for g in thread["thread_groups"]] == [False, False, True, False]
    assert submit(newer, [decisions[0], decisions[1], decisions[3]]).status_code == 202
    assert worker.run_once()
    latest = client.get(url)
    thread = fields(latest.json())["thread"]
    assert thread["confirmed"]
    assert set(thread["accepted"]["evidence_ids"]) == {g["evidence_id"] for g in groups}
    assert fields(client.get(url + "/versions/3").json())["thread"]["thread_groups"] == groups
    correction = dict(
        decisions[1], action="correct", value="M18x2-6H", reason="Сверено по деталировке"
    )
    assert submit(latest, [correction]).status_code == 202 and worker.run_once()
    changed = fields(client.get(url).json())["thread"]["thread_groups"]
    assert changed[1]["value"] == correction["value"] and changed[2] == thread["thread_groups"][2]


def test_coincident_regions_are_not_independent_groups():
    from app.thread_groups import build_groups

    first = {
        "id": "a",
        "address": {"type": "pdf", "page": 1, "bbox": [0.1, 0.2, 0.3, 0.04]},
        "raw_text": "М6-6Н",
    }
    second = {**deepcopy(first), "id": "b", "raw_text": "М8-6Н"}
    assert not build_groups([first, second], [])
    second["address"]["page"] = 2
    assert len(build_groups([first, second], [])) == 2


def test_legacy_cad_callouts_with_mixed_code_pages_and_stacked_lengths():
    from app.layout import Span, recover_callout_text
    from app.surface_marks import detect

    tokens = [
        Span("Ìàññà", [0.8, 0.9, 0.04, 0.01]),
        Span("Ì8-6Í", [0.2, 0.3, 0.05, 0.01]),
        Span("5", [0.2, 0.32, 0.009, 0.01]),
        Span("îòâ.", [0.21, 0.32, 0.03, 0.01]),
        Span("l=18", [0.245, 0.32, 0.029, 0.01]),
    ]
    assert recover_callout_text(tokens[1:]) == tokens[1:]
    recovered = recover_callout_text(tokens)
    assert recovered[0] == tokens[0]
    assert [s.bbox for s in tokens] == [s.bbox for s in recovered]
    (mark,) = detect(recovered)
    assert mark.kind == "tap" and mark.count == 5 and mark.length_mm == "18"
    assert mark.nominal_mm == "8" and mark.fit == "6Н"


def test_legacy_projection_preserves_the_original_version_and_approval(
    client, setup_card, monkeypatch
):
    import json

    from sqlalchemy import text

    from app.db import engine

    url, original, groups = _groups(client, setup_card, monkeypatch)
    before = original.json()
    items = deepcopy(before["fields"])
    thread = next(f for f in items if f["field"] == "thread")
    del thread["thread_groups"]
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE cards SET fields=:fields WHERE id=:card"),
            {"fields": json.dumps(items), "card": before["id"]},
        )
    read = client.get(url)
    assert fields(read.json())["thread"]["thread_groups"] == groups
    assert client.get(url + "/versions/3").json()["fields"] == before["fields"]
    with engine.connect() as conn:
        raw = conn.scalar(text("SELECT fields FROM cards WHERE id=:card"), {"card": before["id"]})
        assert raw == items
