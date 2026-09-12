from __future__ import annotations

from pathlib import Path

import pytest

from docgen.builder import build_docx
from docgen.extract.schema import TemplateDocument, TemplatePage
from docgen.fill.pipeline import fill_template
from docgen.samples.templates import DEFAULT_LOGO_DIR, SAMPLE_KINDS, build_sample_blocks
from docgen.style import ImageStyleConfig, RandomStyleConfig, StyleSampler


@pytest.mark.parametrize("kind", sorted(SAMPLE_KINDS))
def test_build_sample_blocks_returns_nonempty_blocks(kind: str):
    blocks = build_sample_blocks(kind)
    assert blocks
    assert all(b.type in ("heading", "paragraph", "table", "image", "list") for b in blocks)


@pytest.mark.parametrize("kind", sorted(SAMPLE_KINDS))
def test_sample_fills_and_builds_a_nonempty_docx(kind: str, tmp_path):
    doc = TemplateDocument(
        source_pdf=f"<built-in sample: {kind}>",
        extracted_at="1970-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=build_sample_blocks(kind),
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU")
    assert blocks

    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    docx = build_docx(blocks, sampler)
    out_path = tmp_path / f"{kind}.docx"
    docx.save(str(out_path))
    assert out_path.exists()
    assert out_path.stat().st_size > 0


def test_build_sample_blocks_rejects_unknown_kind():
    with pytest.raises(ValueError):
        build_sample_blocks("not_a_real_kind")


def test_tables_get_their_declared_border_style():
    # Every sample with a table declares a border_style up front -- confirm
    # fill_template actually propagates it (regression coverage for the
    # kind of thing docgen.fill/docgen.builder wiring can silently drop).
    for kind in SAMPLE_KINDS:
        doc = TemplateDocument(
            source_pdf="x", extracted_at="1970-01-01T00:00:00+00:00",
            pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
            blocks=build_sample_blocks(kind),
        )
        blocks = fill_template(doc, seed=1, locale="ru_RU")
        table_blocks = [b for b in doc.blocks if b.type == "table"]
        filled_tables = [b for b in blocks if b.type == "table"]
        for original, filled in zip(table_blocks, filled_tables):
            assert filled.table.border_style == original.table_border_style


def test_letter_sample_opens_with_a_letterhead_image_block():
    blocks = build_sample_blocks("letter")
    assert blocks[0].type == "image"
    assert blocks[0].image_alt == "Логотип компании"


def test_default_logo_dir_is_a_real_directory_with_an_image_in_it():
    logo_dir = Path(DEFAULT_LOGO_DIR)
    assert logo_dir.is_dir()
    assert any(p.suffix.lower() in (".png", ".jpg", ".jpeg") for p in logo_dir.iterdir())


def test_letter_letterhead_gets_real_image_bytes_from_default_logo_dir():
    doc = TemplateDocument(
        source_pdf="x", extracted_at="1970-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=build_sample_blocks("letter"),
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU", local_image_dirs=[DEFAULT_LOGO_DIR])
    image_block = next(b for b in blocks if b.type == "image")
    assert image_block.image.data is not None


def test_letter_letterhead_renders_as_an_actual_picture(tmp_path):
    doc = TemplateDocument(
        source_pdf="x", extracted_at="1970-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=build_sample_blocks("letter"),
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU", local_image_dirs=[DEFAULT_LOGO_DIR])
    # Force insertion so the test doesn't depend on StyleSampler's random
    # should_insert_image() roll (default insertion_probability is 0.4).
    config = RandomStyleConfig(image=ImageStyleConfig(insertion_probability=1.0))
    sampler = StyleSampler(config, seed=1)
    docx = build_docx(blocks, sampler)
    out_path = tmp_path / "letter.docx"
    docx.save(str(out_path))
    assert len(docx.inline_shapes) == 1
