from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from _pdf_contract_utils import make_plain_docx

from docgen.samples.render_via_libreoffice import render_docx_png_via_libreoffice


def test_render_docx_png_via_libreoffice_writes_a_png(tmp_path: Path, soffice_path: str):
    docx_path = tmp_path / "doc.docx"
    make_plain_docx(docx_path, ["Hello from the LibreOffice renderer"])

    out_png_path = tmp_path / "generated.png"
    render_docx_png_via_libreoffice(docx_path, out_png_path, soffice_path=soffice_path)

    assert out_png_path.exists()
    with Image.open(out_png_path) as image:
        assert image.width > 0
        assert image.height > 0


def test_render_docx_png_via_libreoffice_raises_without_soffice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("docgen.samples.render_via_libreoffice.find_soffice", lambda: None)
    docx_path = tmp_path / "doc.docx"
    make_plain_docx(docx_path, ["irrelevant"])

    with pytest.raises(RuntimeError, match="LibreOffice"):
        render_docx_png_via_libreoffice(docx_path, tmp_path / "out.png")
