from __future__ import annotations

import pytest

from _pdf_contract_utils import find_soffice


@pytest.fixture(scope="session")
def soffice_path() -> str:
    path = find_soffice()
    if not path:
        pytest.skip(
            "LibreOffice (soffice) not found on this machine. Install LibreOffice, "
            "or set the SOFFICE_PATH environment variable to soffice(.exe), to run "
            "the docx->PDF contract tests."
        )
    return path
