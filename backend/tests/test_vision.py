"""Private PDF render and model boundary tests. No network, server or sample files required."""

import json
import socket
import time
from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from app import vision
from app.dimensions import Dimension
from app.drawing import Drawing
from app.layout import Span
from app.pdf import InvalidDocument
from app.render import render_region
from app.variants import Variant

PAGE = {"page": 1, "bbox": [0, 0, 1, 1]}
MANUAL = {"page": 2, "bbox": [0.1, 0.2, 0.4, 0.5], "id": "source-2"}
READING = {"field": "length", "value": "42,8", "quote": "42,8−0,3"}


@pytest.fixture
def drawing(tmp_path):
    path = tmp_path / "test.pdf"
    first = Image.new("RGB", (100, 100), "white")
    second = Image.new("RGB", (100, 100), "black")
    ImageDraw.Draw(second).rectangle((50, 0, 99, 49), fill="red")
    first.save(path, save_all=True, append_images=[second])
    return path


def test_page_render_and_normalized_top_right_crop(drawing):
    # Crop uses the top left of the visible page, not PDF's lower left.
    page = Image.open(BytesIO(render_region(drawing, 1, PAGE["bbox"], 3000)))
    assert page.size == (3000, 3000)
    assert min(page.getpixel((200, 200))) > 230
    crop = Image.open(BytesIO(render_region(drawing, 2, [0.5, 0, 0.5, 0.5], 350)))
    assert crop.size == (350, 350)
    red, green, blue = crop.getpixel((175, 175))
    assert red > 230 and green < 30 and blue < 30


@pytest.mark.parametrize(
    ("page", "bbox", "edge"),
    [
        (3, PAGE["bbox"], 150),
        (True, PAGE["bbox"], 128),
        (1, [0, 0, 0, 1], 90),
        (1, [0, 0.9, 1, 0.3], 200),
        (1, [0, 0, 1, float("nan")], 150),
        (1, [0, 0, 1, 1], 6000),
        (1, [0, 0, 1, 1], -1),
    ],
)
def test_bad_render_region_is_not_read(drawing, page, bbox, edge):
    with pytest.raises(InvalidDocument):
        render_region(drawing, page, bbox, edge)


def test_inference_uses_local_socket_only(monkeypatch, drawing):
    families = []

    def connect(family, kind):
        families.append((family, kind))
        raise ConnectionRefusedError("private file name")

    monkeypatch.setattr(socket, "socket", connect)
    for endpoint in ("", "https://example.invalid", "/private/missing.sock"):
        monkeypatch.setenv("MODEL_SOCKET", endpoint)
        with pytest.raises(vision.VisionError, match="^model_unavailable$"):
            vision.extract(drawing, execution="09", figure="4", regions=[MANUAL])
    assert families == [(socket.AF_UNIX, socket.SOCK_STREAM)]


def test_manual_evidence_only_from_request(monkeypatch, drawing):
    monkeypatch.setenv("MODEL_SOCKET", "/test.sock")
    monkeypatch.setattr(vision, "_infer", lambda *_: [READING])
    (value,) = vision.extract(drawing, execution="09", figure="3", regions=[MANUAL])
    assert (value["value"], value["lower"], value["unit"]) == ("42.8", "-0.3", "mm")
    assert "upper" not in value and value["page"] == 2
    assert value["bbox"] == MANUAL["bbox"] and value["evidence_id"] == MANUAL["id"]
    assert value["model_version"] == vision.MODEL_VERSION
    monkeypatch.setattr(vision, "_infer", lambda *_: [{**READING, "evidence_id": "other"}])
    with pytest.raises(vision.VisionError, match="invalid_evidence"):
        vision.extract(drawing, execution="09", figure="3", regions=[MANUAL])


def test_blank_and_conflicting_regions(monkeypatch, drawing):
    monkeypatch.setenv("MODEL_SOCKET", "/test.sock")
    monkeypatch.setattr(vision, "_infer", lambda *_: [])
    with pytest.raises(vision.VisionError, match="invalid_evidence"):
        vision.extract(drawing, execution="00", figure="1", regions=[MANUAL])
    responses = iter([[READING], [{"field": "length", "value": "40", "quote": "40"}]])
    monkeypatch.setattr(vision, "_infer", lambda *_: next(responses))
    (value,) = vision.extract(drawing, execution="00", figure="1", regions=[PAGE, MANUAL])
    assert value["value"] is None
    assert value["related"][0]["page"] == 2


def test_reject_unsupported_numbers_and_preserve_decimals():
    assert vision._normalize(READING, "32,8−0,3")["value"] is None
    assert vision._normalize({**READING, "lower": "+0.3"}, READING["quote"])["value"] is None
    assert vision._normalize({**READING, "upper": "-0.3"}, READING["quote"])["value"] is None
    assert (
        vision._normalize({"field": "mass", "value": "5", "quote": "Масса 15"}, "")["value"] is None
    )
    assert (
        vision._normalize({"field": "thread", "value": "M5", "quote": "М52"}, "")["value"] is None
    )
    term = {"field": "contact_patch", "value": "85%", "quote": "Пятно контакта 85%"}
    assert vision._normalize(term, term["quote"])["value"] == "85"
    generic = {"field": "length", "value": "22", "quote": "22+0,1"}
    assert vision._normalize(generic, "")["upper"] == "0.1"
    assert vision._normalize({**generic, "quote": "22"}, "22+0,1")["upper"] == "0.1"
    assert vision._normalize({**generic, "quote": "22"}, "122")["value"] is None
    partial = {"field": "thread", "value": "M5", "quote": "M5"}
    assert vision._normalize(partial, "M52")["value"] is None


def test_layout_uses_actual_readings_keeps_arrows_and_alternate(monkeypatch, drawing):
    monkeypatch.setenv("MODEL_SOCKET", "/test.sock")
    readings = {
        "length1": "42,8-0,3",
        "length2": "100,5-0,1",
        "table": "рис. 1 / рис. 2",
        "material": "A42",
        "thread1": "M8-5H",
        "thread2": "М8-5Н",
        "mass": "4.15",
        "contact_patch": "Пятно контакта 75%",
    }

    marks = {
        name: Span(text, [n / 10, 0.1, 0.08, 0.03])
        for n, (name, text) in enumerate(readings.items())
    }
    sheet = Drawing(
        1,
        {
            "material": [marks["material"]],
            "mass": [marks["mass"]],
            "contact_patch": [marks["contact_patch"]],
            "thread": [marks["thread1"], marks["thread2"]],
        },
        [Variant("00", "1", "A", marks["table"]), Variant("01", "2", "A-01", marks["table"])],
        {
            "1": Dimension(length=marks["length1"], end=marks["table"]),
            "2": Dimension(length=marks["length2"], reference=marks["table"]),
        },
    )
    monkeypatch.setattr(vision.drawing, "analyze", lambda *_: sheet)

    def read(_path, _page, bbox, _edge, **_args):
        return b"image", next(s.text for s in marks.values() if s.bbox == bbox)

    def infer(_image, text, field, _deadline):
        value = {
            "length": text.split("-")[0],
            "material": "A42",
            "thread": "M8-5H",
            "mass": "4.15",
            "contact_patch": "75",
        }[field]
        return [{"field": field, "value": value, "quote": text}]

    monkeypatch.setattr(vision, "read_region", read)
    monkeypatch.setattr(vision, "_infer", infer)
    outputs = vision.extract(drawing, execution="01", figure="2", regions=[PAGE])
    indexed = {item["field"]: item for item in outputs}
    assert indexed["length"]["value"] == "100.5"
    assert indexed["length"]["other_value"] == "42.8"
    assert indexed["length"]["related"][1]["figure"] == "1"
    assert indexed["length"]["related"][0]["raw_text"] == readings["table"]
    assert indexed["thread"]["bbox"] != indexed["thread"]["related"][0]["bbox"]
    assert indexed["contact_patch"]["value"] == "75"
    assert indexed["shaft_end"]["value"] is None
    with pytest.raises(vision.VisionError, match="invalid_evidence"):
        vision.extract(drawing, execution="00", figure="2", regions=[PAGE])


def test_inference_rejects_bad_envelopes_and_does_not_log(monkeypatch, capsys):
    class Response:
        status = 200
        data = b"not JSON"

        def read(self, n):
            return self.data[:n]

    response = Response()

    def request(self, method, path, body, headers):
        assert (method, path) == ("POST", "/v1/chat/completions")
        message = json.loads(body)["messages"][1]["content"]
        assert message[0]["image_url"]["url"].startswith("data:image/png;base64,")

    monkeypatch.setattr(vision._SocketHTTP, "request", request)
    monkeypatch.setattr(vision._SocketHTTP, "getresponse", lambda self: response)
    for data in (b"secret", b"[]", b"x" * 65537, b'{"choices":[{"finish_reason":"length"}]}'):
        response.data = data
        with pytest.raises(vision.VisionError, match="^invalid_evidence$"):
            vision._infer(b"private-input", "secret", "length", time.monotonic() + 1)
    response.status = 302
    with pytest.raises(vision.VisionError, match="^model_unavailable$"):
        vision._infer(b"private-input", "secret", "length", time.monotonic() + 1)
    with pytest.raises(vision.VisionError, match="^model_timeout$"):
        vision._infer(b"private-input", "secret", "length", time.monotonic() - 1)
    assert capsys.readouterr() == ("", "")


def test_contact_area_and_shaft_must_be_grounded_in_the_fragment():
    record = {"field": "contact_patch", "value": "73", "quote": "Пятно контакта 73%"}
    text = "Проверка 4-х сфер Ø18,9Н7. Пятно контакта 73%."
    assert vision._normalize(record, text)["scope"] == "4 сферы Ø18,9H7"
    shape = {"field": "shaft_end", "value": "шлицевой", "quote": "поверхности шлицев"}
    assert vision._normalize(shape, "другой фрагмент")["value"] is None
    assert vision._normalize({**shape, "value": "конический"}, shape["quote"])["value"] is None
    assert vision._normalize(shape, shape["quote"])["value"] == shape["value"]


def test_virtual_socket_failure_never_changes_transport(monkeypatch, drawing):
    monkeypatch.setenv("MODEL_SOCKET", "/models/local.sock")

    def timeout(*_args):
        raise TimeoutError("do not expose source content")

    monkeypatch.setattr(vision, "_infer", timeout)
    with pytest.raises(vision.VisionError, match="^model_timeout$"):
        vision.extract(drawing, execution="09", figure="3", regions=[MANUAL])


@pytest.mark.parametrize(
    ("quote", "native"),
    [
        ("179,6", "179,6 X 25−0,5"),
        ("179,6 X 25−0,5", "179,6 X 25−0,5"),
        ("179,6", "179,6−0,5"),
        ("179,6−0,5", "179,6−0,5 X 179,6−0,2"),
        ("179,6+0,5", "179,6+0,5"),
    ],
)
def test_deviation_must_belong_to_quoted_nominal(quote, native):
    item = {"field": "length", "value": "179.6", "lower": "-0.5", "quote": quote}
    result = vision._normalize(item, native)
    assert result["value"] is None and "lower" not in result


def test_two_attached_limits_stay_with_their_nominal():
    item = {
        "field": "length",
        "value": "27.3",
        "lower": "-0.5",
        "upper": "0.2",
        "quote": "27,3+0,2−0,5",
    }
    result = vision._normalize(item, "27,3+0,2−0,5 X 25−0,7")
    assert result["value"] == "27.3"
    assert result["lower"] == "-0.5" and result["upper"] == "0.2"


@pytest.mark.parametrize(
    ("value", "quoted", "native"),
    [
        ("M5", "M5×0,8-6H", "M5×0,8-6H"),
        ("M5", "M5", "М5,5-6Н"),
        ("M5", "M5", "М56-6Н"),
        ("M5", "M5", "М52-6Н"),
        ("M5", "M5", "M5"),
        ("M5-6H", "M5-6H", "Р6М5-6Н"),
        ("M5-6H", "M5-6H", "М5-6Н×0,8"),
        ("M5-6H", "M5-6H", "М5-6Н.5"),
        ("M5×0,8", "M5×0,8", "М5×0,8-6Н"),
    ],
)
def test_partial_or_uncertain_threads_require_a_manual_decision(value, quoted, native):
    item = {"field": "thread", "value": value, "quote": quoted}
    assert vision._normalize(item, native)["value"] is None


def test_full_thread_mark_preserves_pitch_and_tolerance():
    item = {"field": "thread", "value": "M5×0.8-6H", "quote": "M5×0,8-6H"}
    assert vision._normalize(item, "7 отв. М5×0,8-6Н")["value"] == "M5×0.8-6H"
