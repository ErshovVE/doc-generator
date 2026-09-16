from __future__ import annotations

from docgen.extract.compare import block_text, similarity
from docgen.extract.schema import TemplateBlock, TemplateTableCell


def test_similarity_identical_strings_is_one():
    assert similarity("hello world", "hello world") == 1.0


def test_similarity_disjoint_strings_is_near_zero():
    assert similarity("aaaaaaaaaa", "zzzzzzzzzz") < 0.1


def test_similarity_both_empty_is_zero_not_a_false_perfect_match():
    # SequenceMatcher.ratio() alone returns 1.0 for two empty sequences --
    # which would make a total extraction failure (structured AND
    # transcript both came back empty) look like a perfect match to
    # refine.py's >= threshold check. 0.0 correctly signals "no evidence
    # either way", not "identical".
    assert similarity("", "") == 0.0


def test_similarity_one_empty_is_zero():
    assert similarity("", "some real text") == 0.0
    assert similarity("some real text", "") == 0.0


def test_block_text_flattens_table_rows_in_order():
    blocks = [
        TemplateBlock(type="heading", page_index=0, text="Title"),
        TemplateBlock(
            type="table",
            page_index=0,
            table_rows=[
                [TemplateTableCell(text="Name", is_header=True), TemplateTableCell(text="Value", is_header=True)],
                [TemplateTableCell(text="Company"), TemplateTableCell(text="Acme LLC")],
            ],
        ),
    ]

    text = block_text(blocks)

    assert text == "Title\nName\nValue\nCompany\nAcme LLC"


def test_block_text_handles_none_text_without_crashing():
    blocks = [TemplateBlock(type="paragraph", page_index=0, text=None)]

    assert block_text(blocks) == ""
