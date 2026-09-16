from __future__ import annotations

from docgen.builder import build_docx
from docgen.content.base import ContentBlock
from docgen.style import RandomStyleConfig, StyleSampler


def _build(blocks: list):
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    return build_docx(blocks, sampler)


def test_blocks_without_column_render_in_the_normal_top_level_flow():
    doc = _build([ContentBlock(type="paragraph", text="Left"), ContentBlock(type="paragraph", text="Right")])

    assert [p.text for p in doc.paragraphs if p.text] == ["Left", "Right"]
    assert len(doc.tables) == 0


def test_contiguous_column_blocks_render_into_one_layout_table():
    doc = _build(
        [
            ContentBlock(type="heading", text="Intro", level=1),
            ContentBlock(type="paragraph", text="Left panel", column=0, page_index=0),
            ContentBlock(type="paragraph", text="Right panel", column=1, page_index=0),
        ]
    )

    assert len(doc.tables) == 1
    table = doc.tables[0]
    assert len(table.columns) == 2
    left_cell, right_cell = table.rows[0].cells
    assert left_cell.text == "Left panel"
    assert right_cell.text == "Right panel"
    # the leading heading stays in the normal top-level flow, not the table
    assert any(p.text == "Intro" for p in doc.paragraphs)


def test_column_group_table_has_no_visible_borders():
    doc = _build(
        [
            ContentBlock(type="paragraph", text="A", column=0, page_index=0),
            ContentBlock(type="paragraph", text="B", column=1, page_index=0),
        ]
    )

    table = doc.tables[0]
    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tblBorders")
    # The element must be present -- a missing w:tblBorders would silently
    # fall back to a visible default border instead of the explicit "nil"
    # set_table_borders(..., None) is supposed to write for every side.
    assert borders is not None
    for side in borders:
        assert side.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val") == "nil"


def test_multiple_blocks_stack_within_the_same_column_cell():
    doc = _build(
        [
            ContentBlock(type="heading", text="Panel title", level=1, column=0, page_index=0),
            ContentBlock(type="paragraph", text="Panel body", column=0, page_index=0),
            ContentBlock(type="paragraph", text="Other panel", column=1, page_index=0),
        ]
    )

    table = doc.tables[0]
    left_cell, right_cell = table.rows[0].cells
    assert "Panel title" in left_cell.text
    assert "Panel body" in left_cell.text
    assert right_cell.text == "Other panel"


def test_column_blocks_do_not_trigger_section_breaks():
    # A level-1 heading normally participates in should_start_new_section
    # bookkeeping -- inside a column group it's just a panel label, so a
    # second document made entirely of column-tagged level-1 headings must
    # stay a single section.
    doc = _build(
        [
            ContentBlock(type="heading", text="Left title", level=1, column=0, page_index=0),
            ContentBlock(type="heading", text="Right title", level=1, column=1, page_index=0),
        ]
    )
    assert len(doc.sections) == 1


def test_column_groups_on_different_pages_render_as_separate_tables():
    # Two pages' column=0/column=1 blocks are adjacent in the flat block
    # list -- must NOT silently merge into one table interleaving both
    # pages' panels.
    doc = _build(
        [
            ContentBlock(type="paragraph", text="Page0 Left", column=0, page_index=0),
            ContentBlock(type="paragraph", text="Page0 Right", column=1, page_index=0),
            ContentBlock(type="paragraph", text="Page1 Left", column=0, page_index=1),
            ContentBlock(type="paragraph", text="Page1 Right", column=1, page_index=1),
        ]
    )

    assert len(doc.tables) == 2
    assert doc.tables[0].rows[0].cells[0].text == "Page0 Left"
    assert doc.tables[0].rows[0].cells[1].text == "Page0 Right"
    assert doc.tables[1].rows[0].cells[0].text == "Page1 Left"
    assert doc.tables[1].rows[0].cells[1].text == "Page1 Right"
