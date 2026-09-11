"""
Contract tests for the docx -> PDF -> ground-truth-extraction pipeline.

These don't test the *content* of a real generator -- they test whether the
chosen docx->PDF converter (LibreOffice headless by default here; swap the
`soffice_path` fixture / convert_docx_to_pdf call for another backend to
test e.g. docx2pdf instead) preserves the three properties the whole
color-marker ground-truth strategy is built on:

  1. text survives as vector text, not a rasterized image
  2. per-run color survives and doesn't bleed into neighbouring runs
  3. color-only differences don't change pagination or glyph positions

Run this once against any new converter/version before trusting it for a
full synthetic-document corpus -- it's cheaper than discovering the problem
after generating a million pages.
"""
from __future__ import annotations

import pytest
from pdfminer.high_level import extract_pages, extract_text

from _pdf_contract_utils import (
    colors_close,
    convert_docx_to_pdf,
    extract_words,
    iter_rects,
    make_colored_words_docx,
    make_plain_docx,
    make_shaded_table_docx,
    normalize_rgb,
)


def test_text_survives_as_vector_text(tmp_path, soffice_path):
    """If this fails, the converter rasterized the page instead of keeping
    vector text -- no color or bbox extraction downstream can work."""
    sentinels = ["ALPHA7f3c9d", "BRAVO4e1a02", "CHARLIE9b6f1x"]
    docx_path = tmp_path / "sentinels.docx"
    make_plain_docx(docx_path, sentinels)

    pdf_path = convert_docx_to_pdf(docx_path, tmp_path / "out", soffice_path)
    text = extract_text(str(pdf_path))

    for token in sentinels:
        assert token in text, (
            f"sentinel {token!r} not found in the extracted text layer -- "
            "this page likely got rasterized to an image during conversion"
        )


def test_run_color_survives_conversion(tmp_path, soffice_path):
    """Each colored run must come back as its own color, unmerged with its
    neighbours, and never as ncolor=None (pdfminer.six issue #514)."""
    pairs = [
        ("kappa", (200, 30, 30)),
        ("lambda", (30, 170, 60)),
        ("sigma", (40, 90, 220)),
        ("omega", (210, 140, 20)),
        ("theta", (150, 40, 190)),
    ]
    docx_path = tmp_path / "colors.docx"
    make_colored_words_docx(docx_path, pairs)
    pdf_path = convert_docx_to_pdf(docx_path, tmp_path / "out", soffice_path)

    spans = {span.text: span for span in extract_words(pdf_path)}

    for word, expected in pairs:
        assert word in spans, f"word {word!r} did not survive as a contiguous run"
        span = spans[word]

        assert all(c is not None for c in span.colors), (
            f"{word!r}: pdfminer returned ncolor=None for at least one character. "
            "This is pdfminer.six issue #514 -- the converter likely emitted an "
            "scn/pattern color operator instead of a plain rg operator for this run."
        )
        assert len(set(span.colors)) == 1, (
            f"{word!r}: inconsistent per-character colors {span.colors} -- the "
            "run may have been unexpectedly split during conversion"
        )
        assert colors_close(span.colors[0], expected), (
            f"{word!r}: expected RGB {expected}, recovered {span.colors[0]}"
        )

    recovered_colors = {spans[w].colors[0] for w, _ in pairs}
    assert len(recovered_colors) == len(pairs), (
        "fewer distinct colors recovered than were assigned -- adjacent runs "
        "may have merged into one"
    )


def test_layout_identical_across_color_variants(tmp_path, soffice_path):
    """Two documents that differ ONLY in text color must paginate and
    position text identically -- this is what makes the two-pass (styled
    render + marker render) ground-truth strategy valid in the first place."""
    words = ["prima", "secunda", "tertia", "quarta", "quinta", "sexta", "septima"]
    near_black = (20, 20, 20)
    marker_palette = [
        (200, 30, 30), (30, 170, 60), (40, 90, 220), (210, 140, 20),
        (150, 40, 190), (20, 150, 150), (180, 90, 40),
    ]

    styled_docx = tmp_path / "styled.docx"
    marker_docx = tmp_path / "marker.docx"
    make_colored_words_docx(styled_docx, [(w, near_black) for w in words])
    make_colored_words_docx(marker_docx, list(zip(words, marker_palette)))

    styled_pdf = convert_docx_to_pdf(styled_docx, tmp_path / "out", soffice_path)
    marker_pdf = convert_docx_to_pdf(marker_docx, tmp_path / "out", soffice_path)

    styled_page_count = sum(1 for _ in extract_pages(str(styled_pdf)))
    marker_page_count = sum(1 for _ in extract_pages(str(marker_pdf)))
    assert styled_page_count == marker_page_count, (
        "page count differs between color-only variants -- color alone "
        "should never change pagination"
    )

    styled_spans = {s.text: s for s in extract_words(styled_pdf)}
    marker_spans = {s.text: s for s in extract_words(marker_pdf)}

    for word in words:
        assert word in styled_spans and word in marker_spans
        sb, mb = styled_spans[word].bbox, marker_spans[word].bbox
        for a, b in zip(sb, mb):
            assert abs(a - b) < 0.5, (
                f"{word!r} bbox shifted between color variants: styled={sb} "
                f"marker={mb}. This breaks the two-pass ground-truth strategy -- "
                "bboxes recovered from the marker pass would not line up with "
                "the styled pass actually shown to the model."
            )


@pytest.mark.xfail(
    reason=(
        "pdfplumber's own docs state fill-color extraction is only guaranteed "
        "for char objects, not filled rects/curves -- table cell shading is a "
        "rect. This test documents whether that limitation actually bites for "
        "LibreOffice-produced docx table shading. If it starts passing, cell-"
        "background coloring becomes usable for table ground truth; until then, "
        "mark table cells via colored sentinel text instead (see "
        "test_run_color_survives_conversion)."
    ),
    strict=False,
)
def test_table_cell_shading_color_is_extractable(tmp_path, soffice_path):
    shade = (220, 60, 140)
    docx_path = tmp_path / "table.docx"
    make_shaded_table_docx(docx_path, shade)
    pdf_path = convert_docx_to_pdf(docx_path, tmp_path / "out", soffice_path)

    rects = list(iter_rects(pdf_path))
    assert rects, "no filled vector objects found for the shaded cell at all"

    colors = [normalize_rgb(getattr(r, "non_stroking_color", None)) for r in rects]
    assert any(colors_close(c, shade) for c in colors if c is not None), (
        f"none of the recovered rect fill colors matched the cell shading color; got {colors}"
    )
