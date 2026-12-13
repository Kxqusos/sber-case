"""Local DjVuLibre adapter for self-contained, multi-page teaching references."""

import os
import re
import selectors
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

from app.pdf import MAX_BYTES, InvalidDocument

MAX_PAGES = 500
MAX_EDGE = 4096
MAX_PAGE_TEXT = 128 * 1024
MAX_BOOK_TEXT = 16 * 1024 * 1024
MAX_OUTLINE = 256 * 1024
_INVALID = "Не удалось прочитать встроенные данные DjVu."
_BOOKMARK = re.compile(r'\(\s*"((?:[^"\\]|\\.)*)"\s+"#([0-9]{1,3})"')


def _read_output(process, limit, deadline):
    """Bound the *stream*, including output from an unresponsive decoder."""
    data = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or not selector.select(left):
                raise InvalidDocument(_INVALID)
            part = os.read(process.stdout.fileno(), min(65536, limit + 1 - len(data)))
            if not part:
                break
            data.extend(part)
            if len(data) > limit:
                raise InvalidDocument(_INVALID)
    if process.wait(timeout=max(0, deadline - time.monotonic())):
        raise InvalidDocument(_INVALID)
    return bytes(data)


def _run(source, tool, args, limit, timeout=10):
    # No shell or document path in argv. Only the checked descriptor is inherited.
    binary = shutil.which(tool)
    if not binary:
        raise InvalidDocument("На сервере недоступен обработчик DjVuLibre.")
    fd = source.fileno()
    source.seek(0)
    filename = f"/dev/fd/{fd}"
    command = [binary, *(filename if arg is None else arg for arg in args)]
    if sys.platform == "linux":
        command = ["/usr/bin/prlimit", "--as=805306368", "--cpu=15", "--core=0", "--", *command]
    with subprocess.Popen(
        command,
        pass_fds=(fd,),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={"LC_ALL": "C.UTF-8"},
    ) as process:
        try:
            return _read_output(process, limit, time.monotonic() + timeout)
        finally:
            if process.poll() is None:
                process.kill()


@contextmanager
def _book(path: Path):
    try:
        with path.open("rb") as source:
            size = os.fstat(source.fileno()).st_size
            header = source.read(27)
            if (
                size > MAX_BYTES
                or len(header) != 27
                or header[:8] != b"AT&TFORM"
                or header[12:20] != b"DJVMDIRM"
                or not header[24] & 0x80  # Reject indirect books before invoking a decoder.
            ):
                raise InvalidDocument("Нужен единый многостраничный файл DjVu до 50 МБ.")
            end = 12 + int.from_bytes(header[8:12], "big")
            directory = int.from_bytes(header[20:24], "big")
            components = int.from_bytes(header[25:27], "big")
            if (
                size not in (end, end + end % 2)
                or not components
                or not 3 + 4 * components <= directory <= end - 24
            ):
                raise InvalidDocument(_INVALID)
            raw = _run(source, "djvused", [None, "-e", "n"], 32).strip()
            if not raw.isdigit() or not 1 <= int(raw) <= min(MAX_PAGES, components):
                raise InvalidDocument("Проверьте количество страниц DjVu. Допустимо от 1 до 500.")
            yield source, int(raw)
    except InvalidDocument:
        raise
    except (OSError, ValueError, subprocess.SubprocessError, OverflowError):
        raise InvalidDocument(_INVALID) from None


def inspect_book(path: Path) -> int:
    with _book(path) as (_, pages):
        return pages


def read_text(path: Path, pages: int) -> list[str]:
    """One result per physical page. A scan without OCR must never shift later citations."""
    if type(pages) is not int or not 1 <= pages <= MAX_PAGES:
        raise InvalidDocument(_INVALID)
    results = []
    total = 0
    with _book(path) as (source, count):
        if pages != count:
            raise InvalidDocument(_INVALID)
        deadline = time.monotonic() + 120
        for number in range(1, count + 1):
            left = deadline - time.monotonic()
            if left <= 0:
                raise InvalidDocument(_INVALID)
            raw = _run(source, "djvutxt", [f"--page={number}", None], MAX_PAGE_TEXT, min(left, 8))
            total += len(raw)
            if total > MAX_BOOK_TEXT:
                raise InvalidDocument("Превышен допустимый размер текста пособия.")
            results.append(raw.decode("utf-8").replace("\x00", "").strip())
    if not any(results):
        raise InvalidDocument("В пособии нет доступного текстового слоя.")
    return results


def outline(path: Path) -> list[tuple[int, str]]:
    """Use only local numbered targets. The book can also have external or named links."""
    with _book(path) as (source, count):
        data = _run(source, "djvused", ["-u", None, "-e", "print-outline"], MAX_OUTLINE)
        entries = []
        for match in _BOOKMARK.finditer(data.decode("utf-8")):
            page = int(match[2])
            title = re.sub(r'\\(["\\])', r"\1", match[1]).replace("\x00", "")
            title = " ".join(title.split())
            if 1 <= page <= count and 0 < len(title) <= 500:
                entries.append((page, title))
        return sorted(entries, key=lambda entry: entry[0])


def render_page(path: Path, page: int, edge: int) -> bytes:
    """Render a full, one-based original page, preserving colour and proportions."""
    from PIL import Image

    if (
        type(page) is not int
        or not 1 <= page <= MAX_PAGES
        or type(edge) is not int
        or not 1 <= edge <= MAX_EDGE
    ):
        raise InvalidDocument("Проверьте номер и размер страницы пособия.")
    with _book(path) as (source, count):
        if page > count:
            raise InvalidDocument("Такой страницы в пособии нет.")
        data = _run(
            source,
            "ddjvu",
            ["-format=ppm", f"-size={edge}x{edge}", f"-page={page}", None, "-"],
            3 * edge * edge + 128,
            18,
        )
        # Reject excessive dimensions before allocating the image or decoding pixel bytes.
        header = re.match(rb"P6\s+([0-9]{1,5})\s+([0-9]{1,5})\s+255\n", data)
        if not header:
            raise InvalidDocument(_INVALID)
        width, height = int(header[1]), int(header[2])
        if not (
            0 < width <= edge
            and 0 < height <= edge
            and len(data) == header.end() + 3 * width * height
        ):
            raise InvalidDocument(_INVALID)
        with (
            Image.frombytes("RGB", (width, height), data[header.end() :]) as image,
            BytesIO() as png,
        ):
            image.save(png, "PNG")
            return png.getvalue()
