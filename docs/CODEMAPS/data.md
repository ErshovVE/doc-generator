<!-- Generated: 2026-09-29 | Source: docgen/extract/schema.py, docgen/content/base.py | Token estimate: ~700 -->
# Data model (no database; YAML + dataclasses)

## template.yaml = TemplateDocument.to_dict()
```
TemplateDocument
├─ source_pdf: str            (or "screenshots:a.png,b.png")
├─ extracted_at: ISO str
├─ pages[]: TemplatePage
│    index, width_pt, height_pt, dpi, orientation (always written), render_path?,
│    page_size_name?, margin_{top,bottom,left,right}_pt?
└─ blocks[]: TemplateBlock    (reading order; always: type, page_index, text)
     type: heading|paragraph|list|table|image ; level (default 1) ; bbox [x0,top,x1,bottom] (source pos, info only)
     slots[]: FieldSlot {start, end, kind, raw_text, confidence?, bbox?}
     text style:  font_name, font_size_pt, bold, italic, color_rgb
     position:    alignment, left_indent_pt, space_before_pt, line_pitch_pt,
                  tab_stops_pt[], right_tab_stop_pt, column (0/1), column_x0_pt
     blank:       trailing_blank_width_pt
     table:       table_rows[][] TemplateTableCell {text, row_span, col_span, is_header, slots},
                  table_border_style none|full|horizontal_only, table_border_width_pt,
                  table_column_widths_pt[], table_row_heights_pt[], table_font_size_pt, table_header_bold
     image:       image_alt (no bytes stored)
```
Defaults are omitted on write; `fill/pipeline.load_template` reads each via raw.get(key, default).
Numbers rounded to 2 decimals.

## Mapping TemplateBlock → ContentBlock (fill/pipeline._fill_block)
- text fields copied; `text` with slots substituted (right-to-left).
- table → TableContent(rows, border_style, column_widths_pt, font_size_pt, row_heights_pt, header_bold, border_width_pt)
- image → ImageContent (local file or empty → placeholder) + image_size_pt from bbox
- page → PageGeometry via page_geometries(doc)

## FieldSlot.kind vocabulary (content/kinds.py)
name occupation company item date amount city address phone postal_code iban email bank_account
card_number passport snils kpp account_number vin ip_address url percent tax_id reg_number car_model
license_plate year year_range checkbox. Unknown kind → same-shape scramble (never the real value).

## Loop state files (out/<doc>/, samples/template_runs.py)
template.extracted.yaml (last extraction), template.best.yaml + best.json {"score"},
layout_metrics.json (LayoutReport: score, pages[PageReport]), diagnostics.json {"hints"}.

## config.yaml (docgen.generate only) → config.AppConfig
generation.* (n_documents, pages_range, content_source, locales, seed…), modules.tables/images,
style.paragraph/table/page/image → RandomStyleConfig.
