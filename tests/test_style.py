from __future__ import annotations

from docx.enum.section import WD_ORIENT

from docgen.builder import build_docx
from docgen.extract.schema import TemplateDocument, TemplatePage
from docgen.fill.pipeline import fill_template
from docgen.samples.templates import SAMPLE_KINDS, build_sample_blocks
from docgen.style import StyleSampler, fill_style_config


def _all_runs(docx):
    for p in docx.paragraphs:
        yield from p.runs
    for t in docx.tables:
        for row in t.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    yield from p.runs


def test_fill_style_config_keeps_one_font_and_color_across_all_samples(tmp_path):
    # docgen.fill's whole point is reproducing ONE real document's coherent
    # look with fake data swapped in -- unlike docgen.generate/RandomStyleConfig,
    # a filled document must not scatter a random font/color per block and
    # per cell (the bug the user reported: 7-9 fonts, 6-9 colors in one form).
    for kind in SAMPLE_KINDS:
        doc = TemplateDocument(
            source_pdf="x", extracted_at="1970-01-01T00:00:00+00:00",
            pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
            blocks=build_sample_blocks(kind),
        )
        blocks = fill_template(doc, seed=1, locale="ru_RU")
        sampler = StyleSampler(fill_style_config(), seed=1)
        docx = build_docx(blocks, sampler)

        fonts = {r.font.name for r in _all_runs(docx) if r.font.name is not None}
        colors = {
            r.font.color.rgb
            for r in _all_runs(docx)
            if r.font.color is not None and r.font.color.type is not None
        }
        assert len(fonts) <= 1, f"{kind}: expected at most one font, got {fonts}"
        assert len(colors) <= 1, f"{kind}: expected at most one color, got {colors}"


def test_fill_style_config_produces_portrait_pages():
    doc = TemplateDocument(
        source_pdf="x", extracted_at="1970-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=build_sample_blocks("letter"),
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU")
    sampler = StyleSampler(fill_style_config(), seed=1)
    docx = build_docx(blocks, sampler)

    for section in docx.sections:
        assert section.orientation == WD_ORIENT.PORTRAIT


def test_fill_style_config_uses_the_requested_base_font():
    config = fill_style_config(base_font="Arial")
    assert config.paragraph.font_choices == ["Arial"]
    assert config.paragraph.heading_font_choices == ["Arial"]


def test_fill_style_config_uses_distinct_per_side_margins():
    config = fill_style_config(margins_cm=(3.0, 1.0, 2.0, 0.5))
    from docgen.style import StyleSampler

    sampler = StyleSampler(config, seed=1)
    assert sampler.margin_top_cm() == 3.0
    assert sampler.margin_bottom_cm() == 1.0
    assert sampler.margin_left_cm() == 2.0
    assert sampler.margin_right_cm() == 0.5


def test_fill_style_config_margins_default_to_uniform_2cm():
    config = fill_style_config()
    from docgen.style import StyleSampler

    sampler = StyleSampler(config, seed=1)
    assert sampler.margin_top_cm() == sampler.margin_bottom_cm() == sampler.margin_left_cm() == sampler.margin_right_cm() == 2.0


def test_font_size_step_one_keeps_whole_points_and_same_draws():
    import random

    from docgen.style import RandomStyleConfig

    sampler = StyleSampler(RandomStyleConfig(), seed=11)
    reference = random.Random(11)

    sizes = [sampler.body_font_size() for _ in range(50)]

    assert sizes == [reference.randint(9, 13) for _ in range(50)]
    assert all(isinstance(s, int) for s in sizes)


def test_font_size_step_half_point_covers_half_sizes_in_range():
    from docgen.style import ParagraphStyleConfig, RandomStyleConfig

    config = RandomStyleConfig(
        paragraph=ParagraphStyleConfig(body_font_size_pt_range=(8, 10), font_size_step_pt=0.5)
    )
    sampler = StyleSampler(config, seed=3)

    sizes = {sampler.body_font_size() for _ in range(300)}

    assert sizes == {8.0, 8.5, 9.0, 9.5, 10.0}


def test_a3_page_size_is_available(tmp_path):
    from docx import Document

    from docgen.oxml_extras import configure_page

    section = Document().sections[0]
    configure_page(section, "A3", "landscape")

    assert round(section.page_width.mm) == 420 and round(section.page_height.mm) == 297
    assert section.orientation == WD_ORIENT.LANDSCAPE


def test_a5_and_legal_page_sizes_are_available():
    from docx import Document

    from docgen.oxml_extras import configure_page

    section = Document().sections[0]
    configure_page(section, "A5", "portrait")
    assert round(section.page_width.mm) == 148 and round(section.page_height.mm) == 210

    configure_page(section, "Legal", "portrait")
    assert round(section.page_width.inches, 1) == 8.5 and round(section.page_height.inches, 1) == 14.0
