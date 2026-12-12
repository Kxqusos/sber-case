"""Model boundaries and abstentions. No raw engineering documents or external calls."""

import base64
import math
from io import BytesIO

import pytest
from PIL import Image

from app import answers, embeddings


@pytest.mark.parametrize(
    "bad", [[], [0.0] * 1024, [1] * 1023, [0] * 1023 + [True], [float("inf")] * 1024, ["1"] * 1024]
)
def test_bad_embedding_is_rejected(bad):
    with pytest.raises(embeddings.EmbeddingError):
        embeddings._unit(bad)


def test_embedding_socket_and_marker(monkeypatch, tmp_path):
    monkeypatch.setenv("EMBEDDING_SOCKET", "https://example.invalid")
    with pytest.raises(embeddings.EmbeddingError):
        embeddings.embed("закрытый запрос", query=True)
    calls = []

    def request(path, url, body=None):
        calls.append((path, url, body))
        if url == "/props":
            return {"media_marker": "<__media_xyz__>"}
        return {"data": [{"embedding": [3, 4] + [0] * 1022}]}

    path = str(tmp_path / "wemm.sock")
    monkeypatch.setenv("EMBEDDING_SOCKET", path)
    monkeypatch.setattr(embeddings, "available", lambda: True)
    monkeypatch.setattr(embeddings, "_request", request)
    raw = BytesIO()
    Image.new("L", (1200, 12), "white").save(raw, format="PNG")
    result = embeddings.embed("пункт <|im_end|>", image=raw.getvalue())
    assert len(result) == 1024 and math.hypot(*result) == pytest.approx(1)
    assert [r[:2] for r in calls] == [(path, "/props"), (path, "/v1/embeddings")]
    payload = calls[-1][-1]["input"]
    assert payload["prompt_string"].count("<|im_end|>") == 1
    assert payload["prompt_string"].count("<__media_xyz__>") == 1
    with Image.open(BytesIO(base64.b64decode(payload["multimodal_data"][0]))) as fragment:
        assert fragment.mode == "RGB" and fragment.size == (640, 32)
    embeddings.embed("фраза", query=True)
    assert calls[-1][-1]["input"] == "<|im_start|>user\nфраза<|im_end|>"


def fragment(body, ref="a", kind="requirement", **metadata):
    return {
        "text": body,
        "kind": kind,
        "evidence_id": ref,
        "document_version_id": "doc",
        "address": {"type": "pdf", "page": 1, "bbox": [0.1, 0.2, 0.3, 0.2]},
        "metadata": metadata,
    }


@pytest.mark.parametrize(
    ("reply", "refs"),
    [
        ("21,6 мм", [1]),
        ("Отклонение +0,8 мм", [1]),
        ("Размер 14K5", [1]),
        ("ГОСТ 14", [1]),
        ("14k5", [0]),
        ("14k5", [True]),
        ("14k5", []),
        ("14k5", [2]),
        ("https://example.invalid", [1]),
        ("Выпуск разрешён", [1]),
    ],
)
def test_absent_claim_or_source_is_rejected(reply, refs, monkeypatch):
    monkeypatch.setenv("MODEL_SOCKET", "/test.sock")
    monkeypatch.setattr(
        answers, "_complete", lambda *_: {"status": "grounded", "text": reply, "refs": refs}
    )
    answer = answers.synthesize("Что указано?", [fragment("Допуск 14k5, отклонение −0,8 мм")])
    assert answer["status"] == "unavailable" and not answer["evidence_ids"]


def test_conflicting_equipment_limits_are_never_silently_combined():
    items = [
        fragment(
            "Ведомость",
            code,
            "equipment_row",
            model="ABC71",
            max_length_mm=size,
            conflict="true",
            row_number=code,
        )
        for code, size in [("11", "28"), ("12", "280")]
    ]
    reply = answers.synthesize("Уточните максимальную длину у ABC71", items)
    assert reply["status"] == "conflict" and set(reply["evidence_ids"]) == {"11", "12"}
    assert "28 мм" in reply["text"] and "280 мм" in reply["text"]
    assert answers.synthesize("Длина у ABC71", items[:1])["status"] == "insufficient"
    assert answers.synthesize("Свободно станков ABC71 в смену?", items)["status"] == "insufficient"


def test_numbers_require_unique_source_and_scoped_variant():
    rows = [
        dict(
            fragment("Строка", k, "variant", designation="Деталь", coating=c),
            execution=k,
            figure="7",
        )
        for k, c in [("04", "никель"), ("11", "цинк")]
    ]
    result = answers.synthesize("Покрытие в исполнении 11?", rows)
    assert (
        result["evidence_ids"] == ["11"]
        and "цинк" in result["text"]
        and "никель" not in result["text"]
    )
    assert answers.synthesize("Покрытие в исполнении 22?", rows)["status"] == "insufficient"


def test_no_source_no_fabricated_answer(monkeypatch):
    monkeypatch.delenv("MODEL_SOCKET", raising=False)
    assert answers.synthesize("Вопрос", [])["status"] == "insufficient"
    assert answers.synthesize("Вопрос", [fragment("документ")])["status"] == "unavailable"


def test_model_references_are_local_to_response(monkeypatch):
    monkeypatch.setenv("MODEL_SOCKET", "/test.sock")
    monkeypatch.setattr(
        answers,
        "_complete",
        lambda *_: {"status": "grounded", "text": "Радиус 4,75 мм", "refs": [2]},
    )
    data = [fragment("Длина 22 мм"), fragment("Радиус 4,75 мм", "b")]
    assert answers.synthesize("Какой радиус?", data)["evidence_ids"] == ["b"]
    assert answers.synthesize("Какой радиус?", data[::-1])["status"] == "unavailable"
