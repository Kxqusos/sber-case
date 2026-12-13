"""Time rules are traceable local inputs, never mutable production approvals."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import get_args
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_inventory import key

RULE = {
    "label": "Контроль размера",
    "category": "auxiliary",
    "value": "0.25",
    "unit": "min",
    "source": "Учебная таблица, с. 5",
}
BODY = {"kind": "turning", "rule": RULE}


@pytest.fixture
def url(client, monkeypatch):
    from app.http import PROJECT

    project = uuid4().hex
    monkeypatch.setitem(PROJECT, "id", project)
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    assert client.post("/api/v1/demo/session").status_code == 200
    return f"/api/v1/projects/{project}/time-standards"


def create(client, url, data, headers=None):
    response = client.post(url, json=data, headers=headers or key())
    assert response.status_code == 201, response.text
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def test_examples_are_distinct_from_handbook_and_filtered_by_operation(client, url, monkeypatch):
    from app import machining
    from app.operations import OperationKind

    response = client.get(url)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert response.json()["handbook_id"] is None
    rows = response.json()["items"]
    assert len({r["id"] for r in rows}) == len(rows) == 28
    assert all(
        r["version"] == 1 and r["series_id"] == r["id"] and not r["created_at"] for r in rows
    )
    examples = {r["id"]: r for r in rows if r["example"]}
    assert len(examples) == 13
    for row in examples.values():
        assert row["page"] is None and "учебный пример" in row["rule"]["source"].lower()
    common = {
        "demo-auxiliary": ("0.5", "min"),
        "demo-service": ("5", "percent"),
        "demo-rest": ("3", "percent"),
        "demo-setup": ("8", "min"),
        "demo-finish": ("2", "min"),
    }
    for code, (value, unit) in common.items():
        row = examples[code]
        assert row["kind"] is None and row["rule"]["value"] == value and row["rule"]["unit"] == unit
    monkeypatch.setattr(machining, "handbook_id", lambda db, project_id: "book-" + project_id)
    for kind in get_args(OperationKind):
        body = client.get(url, params={"kind": kind}).json()
        assert body["handbook_id"] == "book-" + url.split("/")[-2]
        assert all(r["kind"] in (None, kind) for r in body["items"])
        ids = {r["id"] for r in body["items"] if r["example"]}
        assert ids == set(common) | {f"demo-basic-{kind}"}
        basic = examples[f"demo-basic-{kind}"]["rule"]
        assert basic["unit"] == "min" and basic["category"] == "basic"
        assert basic["value"] == {"turning": "1.5", "drilling": "1.2"}.get(kind, "1")
    assert client.get(url, params={"kind": "unknown"}).status_code == 422


@pytest.mark.parametrize(
    "code,category,values,page,appendix,condition",
    [
        ("turning-service-rest", "service_rest", ("6", "6.5", "7"), 214, "6.1", "высота центров"),
        ("drilling-service-rest", "service_rest", ("5.5", "6", "6.5"), 214, "6.1", "мех."),
        ("turning-setup-centres", "setup", ("6", "7", "8"), 215, "6.3", "в центрах"),
        ("turning-setup-chuck", "setup", ("7", "8", "12"), 216, "6.3", "самоцентрирующий"),
        ("drilling-setup-table", "setup", ("3", "4", "5"), 216, "6.4", "без крепления"),
    ],
)
def test_book_conditions_and_page_addresses(
    client, url, code, category, values, page, appendix, condition
):
    from app.time_standards import TimeRule

    kind = code.split("-")[0]
    limits = (125, 200, 300) if kind == "turning" else (12, 50, 75)
    items = {r["id"]: r for r in client.get(url, params={"kind": kind}).json()["items"]}
    for i, size in enumerate(limits):
        item = items[f"book-{code}-{size}"]
        assert item["page"] == page and not item["example"] and item["kind"] == kind
        rule = TimeRule.model_validate(item["rule"])
        assert rule.source == f"Горбацевич, Шкред, 2007, прил. {appendix}, с. {page}"
        assert rule.value == values[i] and rule.category == category
        assert rule.unit == ("percent" if category == "service_rest" else "min")
        label = rule.label.lower()
        assert condition in label and f"до {size} мм" in label
        if i:
            assert str(limits[i - 1]) in label
        if kind == "drilling":
            assert "паспорту" in label and "сверления" in label
        if category == "setup":
            assert ("2 инструмента" if kind == "turning" else "1–5 инструментов") in label


def test_append_version_replay_conflict_history_and_audit(client, url):
    from app.db import engine

    first_key = key()
    first = create(client, url, BODY, first_key)
    assert first["id"] == first["series_id"] and first["version"] == 1
    assert first["rule"] == RULE and first["page"] is None and not first["example"]
    assert datetime.fromisoformat(first["created_at"]).tzinfo
    change = BODY | {"previous_id": first["id"], "rule": RULE | {"value": "1.75"}}
    second_key = key()
    second = create(client, url, change, second_key)
    assert second["id"] != first["id"] and second["series_id"] == first["id"]
    assert second["version"] == 2 and second["rule"] == change["rule"]
    assert create(client, url, change, second_key) == second
    assert create(client, url, BODY, first_key) == first
    assert client.post(url, headers=first_key, json=change).status_code == 409
    conflict = client.post(url, headers=key(), json=change)
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "version_conflict"
    third = create(client, url, change | {"previous_id": second["id"], "rule": RULE})
    assert third["series_id"] == first["id"] and third["version"] == 3
    assert client.get(url).json()["items"][:3] == [third, second, first]
    other = client.get(url, params={"kind": "drilling"}).json()["items"]
    assert all(r["series_id"] != first["series_id"] for r in other)
    with engine.connect() as db:
        rows = db.execute(
            text("""SELECT object_id, version FROM audit_events WHERE project_id=:project
                    AND action='createTimeStandard' ORDER BY version"""),
            {"project": url.split("/")[-2]},
        ).all()
    assert rows == [(r["id"], r["version"]) for r in (first, second, third)]


def test_concurrent_revisions_cannot_fork_a_series(client, url):
    first = create(client, url, BODY)

    def revise(value):
        body = BODY | {"previous_id": first["id"], "rule": RULE | {"value": value}}
        return client.post(url, headers=key(), json=body).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(revise, ["1", "2"])) == [201, 409]
    current = [r for r in client.get(url).json()["items"] if r["series_id"] == first["id"]]
    assert [r["version"] for r in current] == [2, 1]


def test_revision_rejects_foreign_or_built_in_rows_and_kind_or_category_changes(
    client, url, monkeypatch
):
    from app.http import PROJECT

    first = create(client, url, BODY)
    for change in (
        {"kind": "drilling"},
        {"kind": None},
        {"rule": RULE | {"category": "setup"}},
        {"previous_id": "demo-auxiliary"},
        {"previous_id": "book-turning-setup-centres-125"},
    ):
        body = BODY | {"previous_id": first["id"]} | change
        assert client.post(url, headers=key(), json=body).status_code == 422
    assert sum(bool(r["created_at"]) for r in client.get(url).json()["items"]) == 1
    other = uuid4().hex
    monkeypatch.setitem(PROJECT, "id", other)
    new_url = f"/api/v1/projects/{other}/time-standards"
    assert client.get(url).status_code == 404
    assert client.post(url, headers=key(), json=BODY).status_code == 404
    assert not any(r["created_at"] for r in client.get(new_url).json()["items"])
    body = BODY | {"previous_id": first["id"]}
    assert client.post(new_url, headers=key(), json=body).status_code == 404


def test_access_and_strict_rule_boundaries(client, url):
    assert client.post(url, json=BODY).status_code == 400
    headers = key() | {"Origin": "https://other.invalid"}
    assert client.post(url, headers=headers, json=BODY).status_code == 403
    for change in (
        {"label": " "},
        {"label": "а" * 101},
        {"source": ""},
        {"source": "aa"},
        {"unit": "percent"},
        {"category": "basic", "value": "0.0"},
        {"category": "service", "unit": "percent", "value": "100.000001"},
        {"category": "setup_total", "unit": "percent"},
        {"category": "made_up"},
        {"value": "01"},
        {"value": True},
        {"value": 0.3},
        {"value": "-1"},
        {"value": "1e2"},
        {"value": "NaN"},
        {"value": "1.1234567"},
        {"approved": True},
    ):
        assert (
            client.post(url, headers=key(), json=BODY | {"rule": RULE | change}).status_code == 422
        )
    for body in (
        {"rule": RULE},
        BODY | {"kind": "invalid"},
        BODY | {"page": 215},
        BODY | {"id": "a"},
    ):
        assert client.post(url, headers=key(), json=body).status_code == 422
    for category in ("service", "rest", "service_rest"):
        rule = RULE | {"category": category, "unit": "percent", "value": "100"}
        create(client, url, {"kind": None, "rule": rule})
    for category in (
        "auxiliary",
        "service",
        "rest",
        "service_rest",
        "setup",
        "finish",
        "setup_total",
    ):
        rule = RULE | {"category": category, "value": "0"}
        create(client, url, {"kind": None, "rule": rule})
    filtered = client.get(url, params={"kind": "turning"}).json()["items"]
    assert sum(bool(r["created_at"]) for r in filtered) == 10
    client.cookies.clear()
    assert client.get(url).status_code == 401
    assert client.post(url, headers=key(), json=BODY).status_code == 401
