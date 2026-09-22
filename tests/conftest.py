from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from docx import Document

from _pdf_contract_utils import convert_docx_to_pdf, find_soffice

# What soffice prints when it's installed but has no Writer component
# (e.g. only libreoffice-core, no libreoffice-writer) -- it can't open any
# .docx at all, which is an environment gap, not a converter bug.
_NO_WRITER_MARKER = "source file could not be loaded"


@pytest.fixture(scope="session")
def soffice_path() -> str:
    path = find_soffice()
    if not path:
        pytest.skip(
            "LibreOffice (soffice) not found on this machine. Install LibreOffice, "
            "or set the SOFFICE_PATH environment variable to soffice(.exe), to run "
            "the docx->PDF contract tests."
        )

    with tempfile.TemporaryDirectory() as tmp_dir:
        probe_docx = Path(tmp_dir) / "probe.docx"
        document = Document()
        document.add_paragraph("probe")
        document.save(str(probe_docx))
        try:
            convert_docx_to_pdf(probe_docx, Path(tmp_dir) / "out", path)
        except RuntimeError as exc:
            if _NO_WRITER_MARKER in str(exc):
                pytest.skip(
                    "LibreOffice is installed but cannot open .docx files (Writer component "
                    "missing -- e.g. install libreoffice-writer) -- skipping the docx->PDF tests."
                )
            raise
    return path
