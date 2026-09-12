from __future__ import annotations

from pathlib import Path

from docgen.builder import build_docx
from docgen.content.base import ContentBlock, TableCellContent, TableContent
from docgen.convert import convert_docx_to_pdf
from docgen.extract.pipeline import extract_template
from docgen.style import RandomStyleConfig, StyleSampler


def _sample_blocks() -> list:
    return [
        ContentBlock(type="heading", text="Sample Contract", level=1),
        ContentBlock(type="paragraph", text="INN 7707083893, dated 12.05.2024."),
        ContentBlock(
            type="table",
            table=TableContent(
                rows=[
                    [TableCellContent(text="Name", is_header=True), TableCellContent(text="Value", is_header=True)],
                    [TableCellContent(text="Company"), TableCellContent(text="Acme LLC")],
                ]
            ),
        ),
    ]


def test_extract_template_round_trips_structure(tmp_path: Path, soffice_path: str):
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx(_sample_blocks(), sampler)
    docx_path = tmp_path / "sample.docx"
    doc.save(str(docx_path))

    pdf_path = convert_docx_to_pdf(docx_path, tmp_path / "pdf_out", soffice_path)

    template = extract_template(pdf_path, screenshots=[], vision_backend_name="none", dpi=150)

    assert len(template.pages) == 1
    block_types = [b.type for b in template.blocks]
    assert "heading" in block_types
    assert "paragraph" in block_types
    assert "table" in block_types

    heading = next(b for b in template.blocks if b.type == "heading")
    assert "Sample Contract" in (heading.text or "")

    table_block = next(b for b in template.blocks if b.type == "table")
    assert table_block.table_rows is not None
    assert len(table_block.table_rows) == 2
    assert len(table_block.table_rows[0]) == 2

    paragraph = next(b for b in template.blocks if b.type == "paragraph")
    slot_kinds = {s.kind for s in paragraph.slots}
    assert "tax_id" in slot_kinds
    assert "date" in slot_kinds


def test_extract_template_with_no_pages_does_not_crash(tmp_path: Path, soffice_path: str):
    sampler = StyleSampler(RandomStyleConfig(), seed=2)
    doc = build_docx([], sampler)
    docx_path = tmp_path / "empty.docx"
    doc.save(str(docx_path))

    pdf_path = convert_docx_to_pdf(docx_path, tmp_path / "pdf_out", soffice_path)

    template = extract_template(pdf_path, screenshots=[], vision_backend_name="none", dpi=150)
    assert len(template.pages) == 1  # python-docx always emits at least one (blank) page
    assert template.blocks == []
