"""Private WeMM client. Never download weights or follow a network URL at runtime."""

import base64
import json
import math
import os
import socket
from functools import lru_cache
from http.client import HTTPConnection, HTTPException
from io import BytesIO
from pathlib import Path

from PIL import Image

PROFILE = "wemm-omni-0.9b@ebd81b29209c/q6k+mmproj/b13209/last-1024-rgb-v1"
DIMENSIONS = 1024
MAX_REPLY = 512 * 1024


class EmbeddingError(RuntimeError):
    """Report transport/schema failure without exposing the input or output."""


def available() -> bool:
    endpoint = os.getenv("EMBEDDING_SOCKET", "")
    return endpoint.startswith("/") and Path(endpoint).is_socket()


class _Local(HTTPConnection):
    def __init__(self, path: str):
        super().__init__("localhost", timeout=12)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def _request(path: str, url: str, body: dict | None = None):
    conn = _Local(path)
    try:
        if body is None:
            conn.request("GET", url)
        else:
            conn.request(
                "POST",
                url,
                body=json.dumps(body, ensure_ascii=False).encode(),
                headers={"Content-Type": "application/json"},
            )
        res = conn.getresponse()
        if res.status != 200:
            raise EmbeddingError("embedding_unavailable")
        data = res.read(MAX_REPLY + 1)
        if len(data) > MAX_REPLY:
            raise EmbeddingError("embedding_invalid")
        return json.loads(data)
    finally:
        conn.close()


@lru_cache(maxsize=1)
def _marker(path: str) -> str:
    props = _request(path, "/props")
    marker = props["media_marker"]
    if not isinstance(marker, str) or not marker or len(marker) > 256:
        raise EmbeddingError("embedding_invalid")
    return marker


def _image(data: bytes):
    # The model accepts a 64–8192 visual token range. Bound the long edge and
    # preserve aspect ratio even for narrow, horizontal drawing captions.
    with Image.open(BytesIO(data), formats=["PNG"]) as source:
        if max(source.size) > 4096:
            raise EmbeddingError("image_too_large")
        image = source.convert("RGB")
    image.thumbnail((640, 640), Image.Resampling.BICUBIC)
    if min(image.size) < 32:
        padded = Image.new("RGB", tuple(max(dim, 32) for dim in image.size), "white")
        padded.paste(image)
        image = padded
    buf = BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _unit(values) -> list[float]:
    if (
        not isinstance(values, list)
        or len(values) != DIMENSIONS
        or not all(type(v) in (float, int) and math.isfinite(v) for v in values)
    ):
        raise EmbeddingError("embedding_invalid")
    norm = math.hypot(*values)
    if not math.isfinite(norm) or norm < 1e-10:
        raise EmbeddingError("embedding_invalid")
    return [v / norm for v in values]


def embed(text: str, *, image: bytes | None = None, query: bool = False) -> list[float]:
    """The native WeMM server appends its own embedding token after im_end."""
    endpoint = os.getenv("EMBEDDING_SOCKET", "")
    if not available():
        raise EmbeddingError("embedding_unavailable")
    clean = text.strip()[: 500 if query else 1800].replace("<|", "‹|").replace("<__", "‹__")
    if not clean and image is None:
        raise EmbeddingError("empty_input")
    try:
        prefix, suffix = "<|im_start|>user\n", "<|im_end|>"
        content: str | dict = prefix + clean + suffix
        if image is not None:
            content = {
                "prompt_string": prefix
                + "<|vision_start|>"
                + _marker(endpoint)
                + "<|vision_end|>\n"
                + clean
                + suffix,
                "multimodal_data": [_image(image)],
            }
        result = _request(endpoint, "/v1/embeddings", {"input": content, "embd_normalize": -1})
        return _unit(result["data"][0]["embedding"])
    except (
        HTTPException,
        OSError,
        KeyError,
        TypeError,
        IndexError,
        ValueError,
        OverflowError,
        RecursionError,
        Image.DecompressionBombError,
        EmbeddingError,
    ):
        # The server allocates a fresh marker on restart. Never reuse a stale one.
        _marker.cache_clear()
        raise EmbeddingError("embedding_unavailable") from None
