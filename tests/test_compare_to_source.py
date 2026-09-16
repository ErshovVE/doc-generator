from __future__ import annotations

from pathlib import Path

import pytest

from docgen.samples.compare_to_source import compare_fill_to_source


def test_compare_fill_to_source_rejects_unknown_renderer_before_doing_any_work(tmp_path: Path):
    # A nonexistent pdf_path proves this is truly a fail-fast check: if the
    # renderer validation ran after extract/fill/build (as it originally
    # did, only at the render step), this would instead fail on the
    # missing PDF, not on the bad --renderer value.
    missing_pdf_path = tmp_path / "does-not-exist.pdf"

    with pytest.raises(ValueError, match="unknown renderer"):
        compare_fill_to_source(missing_pdf_path, tmp_path / "out", renderer="not-a-real-renderer")
