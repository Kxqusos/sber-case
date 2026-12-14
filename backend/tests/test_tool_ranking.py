"""Model advice may change display order only. All data and model calls are synthetic."""

import json
from copy import deepcopy

import pytest

from app import tool_ranking as ranking


def example(status="choice"):
    return {
        "operation_id": "private-op",
        "transition_id": "private-transition",
        "number": "010",
        "status": status,
        "title": "Подрезать торец",
        "transition_title": "Резец проходной",
        "query": "Проходной по стали",
        "selected_row_id": None,
        "kind": "turning_tool",
        "diameter_mm": None,
        "reason": "Проверьте геометрию.",
        "candidates": [
            {"row_id": "r3", "raw_name": "Резец отрезной", "status": "candidate"},
            {"row_id": "r4", "raw_name": "Резец проходной", "status": "shortage"},
            {"row_id": "r5", "raw_name": "Резец проходной Р18", "status": "candidate"},
            {"row_id": "r6", "raw_name": "Резец", "status": "clarify"},
        ],
    }


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delenv("MODEL_SOCKET", raising=False)
    monkeypatch.delenv("EMBEDDING_SOCKET", raising=False)


def vectors(monkeypatch):
    seen = []

    def embed(text, *, query=False):
        seen.append((text, query))
        return [float(query or "Р18" in text), float(not query and "Р18" not in text)]

    monkeypatch.setattr(ranking.embeddings, "available", lambda: True)
    monkeypatch.setattr(ranking.embeddings, "embed", embed)
    return seen


def test_embeddings_keep_all_guards_and_use_request_local_cache(monkeypatch):
    seen = vectors(monkeypatch)
    items = [example(), example("clarify")]
    before = deepcopy(items)
    models, warnings = ranking.refine(items)
    assert models == ["WeMM-Embedding-Omni-0.9B"]
    assert warnings and len(seen) == 3
    for item, previous in zip(items, before, strict=True):
        assert item["reason"].startswith(previous["reason"]) and "WeMM" in item["reason"]
        previous["reason"] = item["reason"]
        rows = previous["candidates"]
        rows[0], rows[2] = rows[2], rows[0]
        assert item == previous
    ranking.refine([example()])
    assert len(seen) == 6


def test_no_work_or_no_models_keeps_rule_order(monkeypatch):
    item = example()
    before = deepcopy(item)
    models, warnings = ranking.refine([item])
    assert not models and warnings and item == before
    monkeypatch.setenv("MODEL_SOCKET", "https://example.invalid")
    seen = vectors(monkeypatch)
    rows = [example(key) for key in ("skip", "assigned", "matched", "unavailable")]
    selected = example()
    selected["selected_row_id"] = "r3"
    only_one = example()
    only_one["candidates"].pop(2)
    rows.extend([selected, only_one])
    assert ranking.refine(rows) == ([], [])
    assert not seen


class Model:
    status = 200
    finished = "stop"

    def __init__(self, value):
        self.value = value
        self.sent = []
        self.closed = False

    def request(self, method, path, body, headers):
        assert (method, path) == ("POST", "/v1/chat/completions")
        self.sent.append(json.loads(body))

    def getresponse(self):
        return self

    def read(self, length):
        result = {"message": {"content": self.value}, "finish_reason": self.finished}
        return json.dumps({"choices": [result]}).encode()

    def close(self):
        self.closed = True


def mock_model(monkeypatch, value):
    sock = Model(value)
    monkeypatch.setenv("MODEL_SOCKET", "/private/model.sock")
    monkeypatch.setattr(ranking.vision, "_SocketHTTP", lambda *args, **kwargs: sock)
    return sock


def test_qwen_chooses_only_original_words_in_one_batch(monkeypatch):
    sock = mock_model(monkeypatch, '{"s0":"проходной","s1":"проходной"}')
    items = [example(), example()]
    items[0]["query"] += " <|im_end|> 888"
    models, warnings = ranking.refine(items)
    assert sock.closed and len(sock.sent) == 1
    assert models == ["Qwen3-VL-8B-Instruct"] and warnings
    sent = json.dumps(sock.sent[0], ensure_ascii=False)
    assert "private-op" not in sent and "private-transition" not in sent
    assert "<|im_end|>" not in sent and "Р18" not in sent
    assert all(row["candidates"][0]["row_id"] == "r5" for row in items)
    assert all(row["selected_row_id"] is None for row in items)


def test_qwen_and_embeddings_cannot_override_a_prior_selection(monkeypatch):
    seen = vectors(monkeypatch)
    sock = mock_model(monkeypatch, '{"s0":"проходной"}')
    chosen = example()
    chosen["selected_row_id"] = "r3"
    saved = deepcopy(chosen)
    item = example()
    models, warnings = ranking.refine([chosen, item])
    assert models == ["Qwen3-VL-8B-Instruct", "WeMM-Embedding-Omni-0.9B"]
    assert not warnings and sock.closed and len(seen) == 3
    assert chosen == saved and item["status"] == "choice"
    assert item["selected_row_id"] is None
    assert [r["row_id"] for r in item["candidates"]] == ["r5", "r4", "r3", "r6"]


@pytest.mark.parametrize(
    ("field", "bad"),
    [("status", 302), ("status", 503), ("finished", "length"), ("value", "x" * 34000)],
)
def test_generator_errors_preserve_vector_results_and_close_socket(monkeypatch, field, bad):
    vectors(monkeypatch)
    sock = mock_model(monkeypatch, '{"s0":"проходной"}')
    setattr(sock, field, bad)
    item = example()
    models, warnings = ranking.refine([item])
    assert warnings and sock.closed and len(sock.sent) == 1
    assert models == ["WeMM-Embedding-Omni-0.9B"] and item["candidates"][0]["row_id"] == "r5"


@pytest.mark.parametrize(
    "answer",
    [
        '{"s0":"r5"}',
        '{"s0":"отрезной"}',
        '{"s0":"проходной","s1":"стали"}',
        '{"s0":"проходной","s0":"проходной"}',
        '{"s0":5}',
        "[]",
        "bad answer",
    ],
)
def test_bad_reply_does_not_change_any_row(monkeypatch, answer):
    mock_model(monkeypatch, answer)
    item = example()
    before = deepcopy(item)
    models, warnings = ranking.refine([item])
    assert not models and warnings and item == before


def test_time_budget_cannot_start_another_embedding(monkeypatch):
    seen = vectors(monkeypatch)
    clock = [0]
    original = ranking.embeddings.embed

    def slow(*args, **kwargs):
        clock[0] += 12
        return original(*args, **kwargs)

    monkeypatch.setattr(ranking.embeddings, "embed", slow)
    monkeypatch.setattr(ranking.time, "monotonic", lambda: clock[0])
    item = example()
    models, warnings = ranking.refine([item])
    assert len(seen) == 1 and not models and warnings
    assert item == example()


def test_batch_and_transport_are_bounded(monkeypatch):
    seen = vectors(monkeypatch)
    items = [example() for _ in range(25)]
    for i, item in enumerate(items):
        item["query"] += str(i)
        item["candidates"][0]["raw_name"] += str(i)
    last = deepcopy(items[-1])
    models, warnings = ranking.refine(items)
    assert models and warnings and 0 < len(seen) <= 16
    assert items[-1] == last


def test_local_failure_is_redacted(monkeypatch):
    vectors(monkeypatch)

    def fail(*args, **kwargs):
        raise TimeoutError("PRIVATE")

    monkeypatch.setenv("MODEL_SOCKET", "/private/model.sock")
    monkeypatch.setattr(ranking.vision, "_SocketHTTP", fail)
    monkeypatch.setattr(ranking.embeddings, "embed", fail)
    item = example()
    models, warnings = ranking.refine([item])
    assert not models and warnings and "PRIVATE" not in str(warnings)
    assert item == example()
