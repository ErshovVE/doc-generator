from __future__ import annotations

from docx.enum.section import WD_ORIENT
from docx.shared import Cm

from docgen.builder import build_docx
from docgen.content.base import (
    ContentBlock,
    PageGeometry,
    TableCellContent,
    TableContent,
)
from docgen.style import RandomStyleConfig, StyleSampler, fill_style_config

_LANDSCAPE = PageGeometry(orientation="landscape", size_name="A4", margins_cm=(1.0, 1.0, 1.5, 1.5))
_PORTRAIT = PageGeometry(orientation="portrait", size_name="A4", margins_cm=(2.0, 2.0, 3.0, 1.0))


def _sampler() -> StyleSampler:
    return StyleSampler(fill_style_config(landscape=True), seed=1)


def _two_pages(second: ContentBlock = None):
    return [
        ContentBlock(type="paragraph", text="page one", page_index=0),
        second or ContentBlock(type="paragraph", text="page two", page_index=1),
    ]


def _section_texts(doc) -> list:
    """Non-empty paragraph texts grouped by the section they end up in:
    a paragraph whose pPr carries a sectPr closes the current section."""
    groups, current = [], []
    for paragraph in doc.paragraphs:
        if paragraph.text:
            current.append(paragraph.text)
        if paragraph._p.pPr is not None and paragraph._p.pPr.sectPr is not None:
            groups.append(current)
            current = []
    groups.append(current)
    return groups


def test_a_page_with_a_different_orientation_starts_its_own_section():
    doc = build_docx(_two_pages(), _sampler(), page_geometries={0: _LANDSCAPE, 1: _PORTRAIT})

    assert len(doc.sections) == 2
    first, second = doc.sections
    assert first.orientation == WD_ORIENT.LANDSCAPE and first.page_width > first.page_height
    assert second.orientation == WD_ORIENT.PORTRAIT and second.page_width < second.page_height
    assert _section_texts(doc) == [["page one"], ["page two"]]
    # Each section gets its own page's margins.
    assert abs(second.left_margin - Cm(3.0)) < Cm(0.01)
    assert abs(first.left_margin - Cm(1.5)) < Cm(0.01)


def test_the_section_break_paragraph_is_a_hairline():
    # python-docx closes a section with an extra empty paragraph; at full
    # line height it could push a full source page onto an extra one.
    doc = build_docx(_two_pages(), _sampler(), page_geometries={0: _LANDSCAPE, 1: _PORTRAIT})

    closing = next(p for p in doc.paragraphs if p._p.pPr is not None and p._p.pPr.sectPr is not None)
    assert closing.text == ""
    assert closing.paragraph_format.line_spacing.pt <= 1.0


def test_a_table_can_open_a_page_with_a_new_orientation():
    table = TableContent(rows=[[TableCellContent(text="t")]])
    doc = build_docx(
        _two_pages(ContentBlock(type="table", table=table, page_index=1)),
        _sampler(),
        page_geometries={0: _LANDSCAPE, 1: _PORTRAIT},
    )

    assert len(doc.sections) == 2
    assert doc.sections[1].orientation == WD_ORIENT.PORTRAIT


def test_pages_with_the_same_shape_keep_a_plain_page_break():
    doc = build_docx(_two_pages(), _sampler(), page_geometries={0: _PORTRAIT, 1: _PORTRAIT})

    assert len(doc.sections) == 1
    page_two = next(p for p in doc.paragraphs if p.text == "page two")
    assert page_two.paragraph_format.page_break_before is True


def test_without_page_geometries_nothing_changes():
    doc = build_docx(_two_pages(), StyleSampler(RandomStyleConfig(), seed=1))

    assert len(doc.sections) == 1


def test_fill_pipeline_derives_each_pages_geometry_from_the_template():
    from docgen.extract.schema import TemplateDocument, TemplatePage
    from docgen.fill.pipeline import page_geometries

    doc = TemplateDocument(
        source_pdf="x.pdf", extracted_at="2024-01-01T00:00:00+00:00", blocks=[],
        pages=[
            TemplatePage(index=0, width_pt=842.0, height_pt=595.0, dpi=200, orientation="landscape",
                         page_size_name="A4", margin_left_pt=28.35),
            TemplatePage(index=1, width_pt=595.0, height_pt=842.0, dpi=200),
        ],
    )

    geometries = page_geometries(doc)

    assert geometries[0].orientation == "landscape" and geometries[0].size_name == "A4"
    assert abs(geometries[0].margins_cm[2] - 1.0) < 0.01  # left, from margin_left_pt
    assert geometries[0].margins_cm[0] == 2.0  # unknown side -> default
    assert geometries[1].orientation == "portrait" and geometries[1].size_name == "A4"
