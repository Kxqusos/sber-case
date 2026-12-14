"""Recover positioned PDF text without trusting filenames or PDF reading order."""

import json
import math
import os
import re
import resource
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from statistics import median

MAX_CHARS = 100_000
MAX_WORDS = 12_000
SYMBOLS = str.maketrans({"\uf0c7": "Ø", "\uf0c5": "°", "\uf03e": "≥"})


@dataclass(frozen=True)
class Span:
    text: str
    bbox: list[float]
    rotation: int = 0

    @property
    def x(self):
        return self.bbox[0]

    @property
    def y(self):
        return self.bbox[1]

    @property
    def w(self):
        return self.bbox[2]

    @property
    def h(self):
        return self.bbox[3]

    @property
    def cx(self):
        return self.x + self.w / 2

    @property
    def cy(self):
        return self.y + self.h / 2

    @property
    def right(self):
        return self.x + self.w

    @property
    def bottom(self):
        return self.y + self.h


def combine(spans: list[Span], *, padding: float = 0.0) -> Span:
    """Union in normalized page coordinates, with padding relative to the type size."""
    pad = padding * median(item.h for item in spans)
    x = max(0.0, min(item.x for item in spans) - pad)
    y = max(0.0, min(item.y for item in spans) - pad)
    right = min(1.0, max(item.right for item in spans) + pad)
    bottom = min(1.0, max(item.bottom for item in spans) + pad)
    return Span(" ".join(i.text for i in spans), [x, y, right - x, bottom - y], spans[0].rotation)


def recover_callout_text(words: list[Span]) -> list[Span]:
    """Some CAD fonts expose Windows-1251 bytes as Latin-1 glyphs in the PDF layer.

    Only repair unambiguous callout tokens on pages with independent Russian
    engineering text. Never decode arbitrary user text, symbols or dimensions.
    """
    hints = {"îòâ", "îòâ.", "ìàññà", "ìàñøòàá", "ëèñò", "êîðïóñ", "äåòàëü"}
    if len({s.text.lower() for s in words} & hints) < 2:
        return words

    def repair(text):
        if re.fullmatch(r"(?:[1-9][0-9]*)?îòâ\.?", text, re.IGNORECASE):
            return text.encode("latin-1").decode("cp1251")
        if re.fullmatch(r"[MÌ]\d+(?:[xõ×]\d+(?:[,.]\d+)?)?[-−]\d+[HhGgÍí]", text):
            return text.translate(str.maketrans("ÌõÍí", "МхНн"))
        return text

    return [Span(repair(s.text), s.bbox, s.rotation) for s in words]


def read_spans(path: Path, page: int, *, timeout: float = 12) -> list[Span]:
    """Run untrusted PDFium work in a bounded child, as for the image renderer."""
    from app.pdf import MAX_BYTES, MAX_PAGES, InvalidDocument

    if type(page) is not int or not 1 <= page <= MAX_PAGES:
        raise InvalidDocument("Выберите лист чертежа.")
    with path.open("rb") as source:
        if os.fstat(source.fileno()).st_size > MAX_BYTES or source.read(5) != b"%PDF-":
            raise InvalidDocument("Не удалось открыть PDF.")
        source.seek(0)
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", __file__, str(page)],
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                env={},
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError("Не удалось разобрать структуру листа.") from None
    if proc.returncode:
        raise InvalidDocument("Не удалось прочитать структуру листа.")
    return recover_callout_text([Span(*values) for values in json.loads(proc.stdout)])


def _words(page, layer):
    import pypdfium2 as pdf

    left, bottom, right, top = page.get_bbox()
    width, height = right - left, top - bottom
    rotation = page.get_rotation()
    if not all(math.isfinite(v) and v > 0 for v in (width, height)):
        return []
    if layer.count_chars() > MAX_CHARS:
        return []

    def point(px, py):
        u, v = (px - left) / width, (top - py) / height
        for _ in range(rotation // 90):
            u, v = 1 - v, u
        return u, v

    words = {}
    letters = []

    def flush():
        if not letters:
            return
        box = combine(letters)
        text = "".join(c.text for c in letters)
        # CAD exports can paint the same text twice at the same position.
        key = (text, tuple(round(v, 5) for v in box.bbox), box.rotation)
        words[key] = (text, box.bbox, box.rotation)
        letters.clear()

    for i in range(layer.count_chars()):
        code = pdf.raw.FPDFText_GetUnicode(layer, i)
        if not 32 <= code <= 0x10FFFF or 0xD800 <= code <= 0xDFFF or chr(code).isspace():
            flush()
            continue
        x1, y1, x2, y2 = layer.get_charbox(i)
        if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
            flush()
            continue
        a, b = point(x1, y1)
        c, d = point(x2, y2)
        x, y = max(0, min(a, c)), max(0, min(b, d))
        w, h = min(1, max(a, c)) - x, min(1, max(b, d)) - y
        if w <= 0 or h <= 0:
            flush()
            continue
        angle = math.degrees(pdf.raw.FPDFText_GetCharAngle(layer, i)) + rotation
        direction = round(angle / 90) * 90 % 360
        glyph = Span(chr(code).translate(SYMBOLS), [x, y, w, h], direction)
        if letters:
            prev = letters[-1]
            gap = max(x - prev.right, prev.x - glyph.right, y - prev.bottom, prev.y - glyph.bottom)
            if (
                prev.rotation != direction
                or gap > max(w, h, prev.w, prev.h) * 0.95
                or (direction == 0 and prev.cx - glyph.cx > max(w, prev.w))
            ):
                flush()
        letters.append(glyph)
        if len(words) > MAX_WORDS:
            return []
    flush()
    return list(words.values())


def _main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (9, 9))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
    import pypdfium2 as pdf

    with pdf.PdfDocument(sys.stdin.buffer) as doc:
        page = doc[int(sys.argv[1]) - 1]
        layer = page.get_textpage()
        print(json.dumps(_words(page, layer), allow_nan=False))
        layer.close()
        page.close()


if __name__ == "__main__":
    _main()
