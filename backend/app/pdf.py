"""Local drawing validation. Only the renderer subprocess loads native PDFium."""

import math
import os
import resource
import subprocess
import sys
from pathlib import Path

MAX_BYTES = 50_000_000
MAX_PAGES = 20
PREVIEW_EDGE = 1200


class InvalidDocument(ValueError):
    """The drawing needs to be replaced before it can be imported."""


_REJECTIONS = {
    10: "Не удалось прочитать PDF. Проверьте файл и загрузите его заново.",
    11: "Загрузите PDF без пароля и шифрования.",
    12: f"Загрузите чертёж, содержащий от 1 до {MAX_PAGES} листов.",
}


def render_preview(path: Path, output: Path) -> int:
    """Validate a drawing, write its first sheet as PNG and return its page count."""
    with path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        if size > MAX_BYTES:
            raise InvalidDocument("Выберите чертёж размером до 50 МБ.")
        if source.read(5) != b"%PDF-":
            raise InvalidDocument("Выберите файл PDF.")
        source.seek(max(0, size - 1024))
        if not source.read().rstrip().endswith(b"%%EOF"):
            raise InvalidDocument(_REJECTIONS[10])
        source.seek(0)
        # Neither credentials nor document names are passed to PDFium.
        try:
            process = subprocess.run(
                [sys.executable, "-I", "-B", __file__],
                check=False,
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=20,
                env={},
            )
        except subprocess.TimeoutExpired as exc:
            raise OSError("Истекло время подготовки превью.") from exc

    if process.returncode in _REJECTIONS:
        raise InvalidDocument(_REJECTIONS[process.returncode])
    if process.returncode or not process.stdout[1:].startswith(b"\x89PNG\r\n\x1a\n"):
        raise OSError("Сбой подготовки превью.")
    output.write_bytes(process.stdout[1:])
    return process.stdout[0]


def _render() -> int:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))

    import pypdfium2 as pdf

    try:
        with pdf.PdfDocument(sys.stdin.buffer) as document:
            if pdf.raw.FPDF_GetSecurityHandlerRevision(document) != -1:
                return 11
            if not pdf.raw.FPDF_DocumentHasValidCrossReferenceTable(document):
                return 10
            if not 1 <= len(document) <= MAX_PAGES:
                return 12
            for index, page in enumerate(document):
                size = page.get_size()
                if not all(math.isfinite(side) and side > 0 for side in size):
                    return 10
                if index == 0:
                    bitmap = page.render(scale=PREVIEW_EDGE / max(size), limit_image_cache=True)
                    # The first byte is the page count. Publish only after all pages open.
                    sys.stdout.buffer.write(bytes([len(document)]))
                    bitmap.to_pil().save(sys.stdout.buffer, "PNG")
                    bitmap.close()
                page.close()
    except pdf.PdfiumError as exc:
        return 11 if exc.err_code == pdf.raw.FPDF_ERR_PASSWORD else 10
    return 0


def make_sample(path: Path, title: str) -> None:
    """Create an explicitly synthetic drawing for the local demo registry."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (1200, 750), "white")
    draw = ImageDraw.Draw(image)
    ink = "#122b34"
    draw.rectangle((30, 30, 1170, 720), outline=ink, width=3)
    draw.text((60, 55), "DEMO   /   " + title, fill=ink, font_size=32)
    draw.text((600, 660), "DEMO", fill="#b9c9cc", anchor="mm", font_size=75)
    for left, right, radius in [(100, 260, 56), (260, 570, 108), (570, 735, 80)]:
        draw.rectangle((left, 350 - radius, right, 350 + radius), outline=ink, width=4)
    for radius in (108, 80, 56):
        draw.circle((945, 350), radius, outline=ink, width=4)
    for left in range(70, 1100, 28):
        draw.line((left, 350, left + 18, 350), fill=ink, width=2)
    image.save(path, format="PDF", resolution=120)


if __name__ == "__main__":
    sys.exit(_render())
