from __future__ import annotations

from pathlib import Path

from docgen.builder import build_docx
from docgen.content.base import ContentBlock, TableCellContent, TableContent
from docgen.content.kinds import Providers, column_kinds
from docgen.convert import convert_docx_to_pdf
from docgen.extract.pipeline import extract_template, write_template
from docgen.extract.schema import FieldSlot, TemplateBlock, TemplateDocument, TemplatePage, TemplateTableCell
from docgen.fill.pipeline import _fill_value, _substitute_slots, fill_template, load_template
from docgen.style import RandomStyleConfig, StyleSampler


def _providers_and_kinds(seed: int = 1, locale: str = "en_US"):
    providers = Providers(locale, seed)
    return providers, column_kinds(providers.is_ru)


def test_substitute_slots_replaces_single_slot():
    providers, kinds = _providers_and_kinds()
    text = "Contact: john.doe@example.com for details"
    slot = FieldSlot(start=9, end=len("Contact: john.doe@example.com"), kind="email", raw_text="john.doe@example.com")
    result = _substitute_slots(text, [slot], providers, kinds)

    assert result.startswith("Contact: ")
    assert result.endswith(" for details")
    assert "john.doe@example.com" not in result


def test_substitute_slots_handles_multiple_slots_without_offset_drift():
    # Two slots in one string; the "tax_id" replacement (Faker's ru_RU INN)
    # is not guaranteed to be the same length as the original raw_text, so
    # a left-to-right substitution would corrupt the second slot's offsets
    # if it ran first -- only back-to-front replacement is safe.
    text = "INN 7707083893, dated 12.05.2024."
    slots = [
        FieldSlot(start=4, end=14, kind="tax_id", raw_text="7707083893"),
        FieldSlot(start=22, end=32, kind="date", raw_text="12.05.2024"),
    ]
    providers, kinds = _providers_and_kinds(seed=42, locale="ru_RU")
    result = _substitute_slots(text, slots, providers, kinds)

    assert result.startswith("INN ")
    assert result.endswith(".")
    assert ", dated " in result
    assert "7707083893" not in result
    assert "12.05.2024" not in result


def test_unknown_kind_keeps_original_text():
    providers, kinds = _providers_and_kinds()
    slot = FieldSlot(start=0, end=6, kind="not_a_real_kind", raw_text="XX-123")
    value = _fill_value(providers, kinds, slot)
    assert value == "XX-123"


def test_fill_template_converts_heading_and_paragraph_blocks():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[
            TemplateBlock(type="heading", page_index=0, text="Sample Contract", level=1),
            TemplateBlock(
                type="paragraph",
                page_index=0,
                text="INN 7707083893, dated 12.05.2024.",
                slots=[
                    FieldSlot(start=4, end=14, kind="tax_id", raw_text="7707083893"),
                    FieldSlot(start=22, end=32, kind="date", raw_text="12.05.2024"),
                ],
            ),
        ],
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU")

    assert [b.type for b in blocks] == ["heading", "paragraph"]
    assert blocks[0].text == "Sample Contract"
    assert blocks[0].level == 1
    assert "7707083893" not in (blocks[1].text or "")
    assert "12.05.2024" not in (blocks[1].text or "")
    assert (blocks[1].text or "").startswith("INN ")


def test_fill_template_converts_table_block_preserving_shape():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[
            TemplateBlock(
                type="table",
                page_index=0,
                table_rows=[
                    [
                        TemplateTableCell(text="Name", is_header=True),
                        TemplateTableCell(text="Tax ID", is_header=True, col_span=2),
                    ],
                    [
                        TemplateTableCell(text="Acme LLC"),
                        TemplateTableCell(
                            text="7707083893",
                            row_span=2,
                            slots=[FieldSlot(start=0, end=10, kind="tax_id", raw_text="7707083893")],
                        ),
                    ],
                ],
            )
        ],
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU")

    assert len(blocks) == 1
    table = blocks[0].table
    assert table is not None
    assert len(table.rows) == 2
    assert len(table.rows[0]) == 2
    assert table.rows[0][0].is_header is True
    assert table.rows[0][1].col_span == 2
    assert table.rows[1][1].row_span == 2
    assert table.rows[1][1].text != "7707083893"


def test_fill_template_image_block_without_local_dirs_has_no_data():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[TemplateBlock(type="image", page_index=0, image_alt="a logo")],
    )
    blocks = fill_template(doc, seed=1)

    assert len(blocks) == 1
    assert blocks[0].type == "image"
    assert blocks[0].image is not None
    assert blocks[0].image.data is None


def test_fill_template_empty_document_returns_no_blocks():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[],
    )
    assert fill_template(doc, seed=1) == []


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


def test_load_template_round_trips_write_template(tmp_path: Path, soffice_path: str):
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx(_sample_blocks(), sampler)
    docx_path = tmp_path / "sample.docx"
    doc.save(str(docx_path))

    pdf_path = convert_docx_to_pdf(docx_path, tmp_path / "pdf_out", soffice_path)
    extracted = extract_template(pdf_path, screenshots=[], vision_backend_name="none", dpi=150)

    yaml_path = tmp_path / "template.yaml"
    write_template(extracted, yaml_path)
    loaded = load_template(yaml_path)

    assert loaded.source_pdf == extracted.source_pdf
    assert len(loaded.pages) == len(extracted.pages)
    assert [b.type for b in loaded.blocks] == [b.type for b in extracted.blocks]
    assert [{s.kind for s in b.slots} for b in loaded.blocks] == [{s.kind for s in b.slots} for b in extracted.blocks]


def test_fill_template_end_to_end_produces_valid_docx(tmp_path: Path, soffice_path: str):
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx(_sample_blocks(), sampler)
    docx_path = tmp_path / "sample.docx"
    doc.save(str(docx_path))

    pdf_path = convert_docx_to_pdf(docx_path, tmp_path / "pdf_out", soffice_path)
    extracted = extract_template(pdf_path, screenshots=[], vision_backend_name="none", dpi=150)
    yaml_path = tmp_path / "template.yaml"
    write_template(extracted, yaml_path)

    loaded = load_template(yaml_path)
    blocks = fill_template(loaded, seed=2, locale="ru_RU")
    assert blocks

    filled_sampler = StyleSampler(RandomStyleConfig(), seed=2)
    filled_doc = build_docx(blocks, filled_sampler)
    out_path = tmp_path / "filled.docx"
    filled_doc.save(str(out_path))

    assert out_path.exists()
    assert out_path.stat().st_size > 0
