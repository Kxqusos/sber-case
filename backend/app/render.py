"""Read the same visible area for the operator and the local vision model."""

import json
import math
import os
import resource
import subprocess
import sys
from pathlib import Path

MAX_EDGE = 4096
MAX_TEXT = 4000
PNG = b"\x89PNG\r\n\x1a\n"


def render_region(path: Path, page: int, bbox: list[float], edge: int) -> bytes:
    """PNG of a normalized [left, top, width, height] area on a one-based page."""
    return read_region(path, page, bbox, edge)[0]


def read_region(
    path: Path, page: int, bbox: list[float], edge: int, *, timeout: float = 20
) -> tuple[bytes, str]:
    """Raster and bounded text, with PDFium isolated from the calling process."""
    from app.pdf import MAX_BYTES, MAX_PAGES, InvalidDocument

    if (
        type(page) is not int
        or not 1 <= page <= MAX_PAGES
        or type(edge) is not int
        or not 1 <= edge <= MAX_EDGE
        or not isinstance(bbox, (tuple, list))
        or len(bbox) != 4
        or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in bbox)
    ):
        raise InvalidDocument("Проверьте номер листа и координаты области.")
    x, y, w, h = bbox
    if not w or not h or x + w > 1 + 1e-10 or y + h > 1 + 1e-10:
        raise InvalidDocument("Область должна находиться внутри листа.")
    with path.open("rb") as source:
        if os.fstat(source.fileno()).st_size > MAX_BYTES or source.read(5) != b"%PDF-":
            raise InvalidDocument("Не удалось открыть PDF.")
        source.seek(0)
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", __file__, json.dumps([page, bbox, edge])],
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                env={},
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError("Не удалось прочитать фрагмент вовремя.") from None
    if proc.returncode:
        raise InvalidDocument("Не удалось прочитать выбранный фрагмент PDF.")
    text, _, image = proc.stdout.partition(b"\n")
    if not image.startswith(PNG):
        raise InvalidDocument("Не удалось отобразить фрагмент PDF.")
    return image, json.loads(text).replace("\x00", "")


def _render() -> int:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))

    import pypdfium2 as pdf

    number, (x, y, w, h), edge = json.loads(sys.argv[1])
    with pdf.PdfDocument(sys.stdin.buffer) as document:
        if number > len(document) or pdf.raw.FPDF_GetSecurityHandlerRevision(document) != -1:
            return 1
        page = document[number - 1]
        width, height = page.get_size()
        if not all(math.isfinite(side) and side > 0 for side in (width, height)):
            return 1
        # Clip before allocating a bitmap. Cap the *virtual* full page size, too.
        scale = min(edge / max(w * width, h * height), 65536 / max(width, height))
        crop = (x * width, max(0, 1 - y - h) * height, max(0, 1 - x - w) * width, y * height)
        bitmap = page.render(scale=scale, crop=crop, limit_image_cache=True)
        text = ""
        try:
            transform = bitmap.get_posconv(page)
            x1, y1 = transform.to_page(0, 0)
            x2, y2 = transform.to_page(bitmap.width, bitmap.height)
            layer = page.get_textpage()
            text = layer.get_text_bounded(min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
            layer.close()
        except pdf.PdfiumError:
            pass  # An image-only document is still usable.
        sys.stdout.buffer.write(json.dumps(text[:MAX_TEXT]).encode() + b"\n")
        bitmap.to_pil().save(sys.stdout.buffer, "PNG")
        bitmap.close()
        page.close()
    return 0


if __name__ == "__main__":
    sys.exit(_render())
