"""FR-03. All inputs are generated locally, including the oversized sparse file."""

import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.pdf import MAX_BYTES, MAX_PAGES, PREVIEW_EDGE, InvalidDocument, make_sample, render_preview


def test_preview_is_png_even_if_storage_uses_opaque_names(tmp_path: Path):
    source = tmp_path / "input"
    preview = tmp_path / "output"
    make_sample(source, "PR-023")
    assert render_preview(source, preview) == 1
    with Image.open(preview) as image:
        assert image.format == "PNG"
        assert image.size == (PREVIEW_EDGE, 750)
        image.verify()


@pytest.mark.parametrize("pages", [MAX_PAGES, MAX_PAGES + 1])
def test_sheet_limit(tmp_path: Path, pages: int):
    source = tmp_path / "drawing.pdf"
    preview = tmp_path / "image.png"
    page = Image.new("RGB", (20, 10), "white")
    page.save(source, save_all=True, append_images=[page] * (pages - 1))
    if pages == MAX_PAGES:
        assert render_preview(source, preview) == pages
    else:
        with pytest.raises(InvalidDocument, match="20 листов"):
            render_preview(source, preview)
        assert not preview.exists()


@pytest.mark.parametrize("payload", [b"", b"not a PDF", b"%PDF-1.7", b"%PDF-1.7\ninvalid\n%%EOF"])
def test_rejects_malformed_content(tmp_path: Path, payload: bytes):
    source = tmp_path / "drawing.pdf"
    preview = tmp_path / "image.png"
    source.write_bytes(payload)
    with pytest.raises(InvalidDocument):
        render_preview(source, preview)
    assert not preview.exists()


def test_rejects_oversized_pdf(tmp_path: Path):
    source = tmp_path / "drawing.pdf"
    with source.open("wb") as file:
        file.truncate(MAX_BYTES + 1)
    with pytest.raises(InvalidDocument, match="50 МБ"):
        render_preview(source, tmp_path / "image.png")


def test_timeout_is_not_reported_as_corrupt_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source = tmp_path / "drawing.pdf"
    preview = tmp_path / "image.png"
    make_sample(source, "PR-023")

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("pdf", 20)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(OSError):
        render_preview(source, preview)
    assert not preview.exists()
