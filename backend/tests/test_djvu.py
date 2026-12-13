"""Private handbook import and source rendering without a native decoder in unit tests."""

import subprocess
import sys
import time
from io import BytesIO

import pytest
from PIL import Image

from app import djvu
from app.pdf import InvalidDocument


@pytest.fixture
def book(tmp_path):
    path = tmp_path / "private-file.djvu"
    directory = b"\x81\x00\x03" + bytes(12)
    payload = b"DJVMDIRM" + len(directory).to_bytes(4, "big") + directory
    path.write_bytes(b"AT&TFORM" + len(payload).to_bytes(4, "big") + payload)
    return path


def fake_reader(monkeypatch, outputs, count=b"3\n"):
    """Stub DjVuLibre at its byte-stream boundary."""
    calls = []

    def run(source, tool, args, limit, timeout=10):
        calls.append((tool, args))
        if tool == "djvused" and args[-1] == "n":
            return count
        return next(outputs)

    monkeypatch.setattr(djvu, "_run", run)
    return calls


def test_indirect_or_inconsistent_container_never_reaches_decoder(monkeypatch, book):
    calls = fake_reader(monkeypatch, iter([]))
    data = bytearray(book.read_bytes())
    for i in (0, 7, 11, 12, 16, 23, 24, 26):
        invalid = data.copy()
        invalid[i] = 0
        book.write_bytes(invalid)
        with pytest.raises(InvalidDocument):
            djvu.inspect_book(book)
    assert not calls


def test_oversize_book_rejected_before_decoder(book, monkeypatch):
    calls = fake_reader(monkeypatch, iter([]))
    monkeypatch.setattr(djvu, "MAX_BYTES", 30)
    with pytest.raises(InvalidDocument):
        djvu.inspect_book(book)
    assert not calls


@pytest.mark.parametrize("count", [b"", b"0", b"501", b"three", b"4"])
def test_only_valid_page_counts(book, monkeypatch, count):
    fake_reader(monkeypatch, iter([]), count)
    with pytest.raises(InvalidDocument):
        djvu.inspect_book(book)


def test_missing_text_layer_does_not_shift_citations(monkeypatch, book):
    calls = fake_reader(monkeypatch, iter([b"", b"\x00page two\n\x0c", "Третий".encode()]))
    assert djvu.read_text(book, 3) == ["", "page two", "Третий"]
    assert [args[0] for tool, args in calls if tool == "djvutxt"] == [
        "--page=1",
        "--page=2",
        "--page=3",
    ]


def test_missing_unreadable_or_oversized_text_is_not_indexed(monkeypatch, book):
    fake_reader(monkeypatch, iter([b""] * 3 + [b"\x80", b"123", b"456"]))
    with pytest.raises(InvalidDocument):
        djvu.read_text(book, 2)
    with pytest.raises(InvalidDocument):
        djvu.read_text(book, 3)
    with pytest.raises(InvalidDocument):
        djvu.read_text(book, 3)
    monkeypatch.setattr(djvu, "MAX_BOOK_TEXT", 5)
    with pytest.raises(InvalidDocument):
        djvu.read_text(book, 3)


def test_only_local_page_bookmarks_in_file_order(monkeypatch, book):
    source = r"""(bookmarks ("Заголовок" "#2" ("Пункт \"А\"" "#2"))
    ("Ошибка" "#4") ("Введение" "#1") ("Ссылка" "https://example.invalid/#3"))"""
    fake_reader(monkeypatch, iter([source.encode()]))
    assert djvu.outline(book) == [(1, "Введение"), (2, "Заголовок"), (2, 'Пункт "А"')]


@pytest.mark.parametrize(
    "page,edge", [(False, 50), (1, True), (2, 0), (1, 4097), (0, 50), (4, 50), ("2", 100)]
)
def test_bad_page_or_edge_rejected_before_render(monkeypatch, book, page, edge):
    calls = fake_reader(monkeypatch, iter([]))
    with pytest.raises(InvalidDocument):
        djvu.render_page(book, page, edge)
    assert all(tool != "ddjvu" for tool, _ in calls)


def test_bounded_full_page_render_preserves_pixels(monkeypatch, book):
    calls = fake_reader(monkeypatch, iter([b"P6\n2 1\n255\n" + bytes([255, 0, 0, 0, 255, 0])]))
    png = djvu.render_page(book, 3, 10)
    with Image.open(BytesIO(png)) as image:
        assert image.format == "PNG" and image.size == (2, 1)
        assert image.getpixel((1, 0)) == (0, 255, 0)
    assert calls[-1] == ("ddjvu", ["-format=ppm", "-size=10x10", "-page=3", None, "-"])


@pytest.mark.parametrize(
    "data", [b"P6\n20 1\n255\n" + bytes(60), b"P6\n2 1\n255\n", b"unrecognized"]
)
def test_malformed_or_oversized_raster_rejected(book, monkeypatch, data):
    fake_reader(monkeypatch, iter([data]))
    with pytest.raises(InvalidDocument):
        djvu.render_page(book, 1, 10)


def test_decode_errors_do_not_report_paths_or_stderr(book, monkeypatch):
    def fail(*args):
        raise subprocess.TimeoutExpired(str(book), 1, stderr=b"private material")

    monkeypatch.setattr(djvu, "_run", fail)
    with pytest.raises(InvalidDocument) as error:
        djvu.inspect_book(book)
    assert "private" not in str(error.value)


def test_native_command_has_no_user_path_shell_or_credentials(book, monkeypatch):
    def check(command, **kwargs):
        assert str(book) not in str(command)
        assert kwargs["env"] == {"LC_ALL": "C.UTF-8"}
        assert not kwargs.get("shell")
        assert kwargs["stderr"] == subprocess.DEVNULL
        assert f"/dev/fd/{kwargs['pass_fds'][0]}" in command
        raise OSError("private")

    monkeypatch.setattr(djvu.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(djvu.subprocess, "Popen", check)
    with pytest.raises(InvalidDocument) as error:
        djvu.inspect_book(book)
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    "body", ["print('toolong')", "import time; time.sleep(2)", "raise SystemExit(4)"]
)
def test_real_pipe_aborts_on_size_time_or_exit(body):
    with subprocess.Popen(
        [sys.executable, "-c", body], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={}
    ) as proc:
        try:
            with pytest.raises(InvalidDocument):
                djvu._read_output(proc, 4, time.monotonic() + 0.3)
        finally:
            if proc.poll() is None:
                proc.kill()
