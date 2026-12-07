<!-- Updated: 2026-12-07 | Files scanned: 70 py (docgen, 24 in balance/) -->
# Modules (backend map; no frontend in this repo)

## CLIs (python -m ...)
```
docgen.extract                  extract/__main__.main → pipeline.extract_template → write_template
docgen.fill                     fill/__main__.main → load_template → fill_template → build_docx (×N)
docgen.samples                  samples/__main__.main → templates.build_sample_blocks → fill → build
docgen.samples.compare_to_source  compare_fill_to_source (one loop iteration)
docgen.samples.layout_metric    measure_layout_fidelity | --details block_table | --corpus run_corpus
docgen.generate                 assemble_document_blocks → build_docx; multiprocessing --parallel
docgen.convert                  convert_batch → soffice --convert-to pdf
docgen.balance                  balance/__main__.main → run.generate (phase 1 batches → phase 2 line pages) → write_report
```

## extract/
pipeline.py (129)      extract_template, write_template, _use_vision_for_garbled_page
pdf_layout.py (1471)   extract_page_blocks, compute_page_geometry, has_text_layer, text_layer_is_garbled;
                       _group_words_into_lines, _line_to_block, _collect_blank_bars, _collect_checkbox_words,
                       _detect_column_split, _merge_row_fragments, _merge_wrapped_lines, _assign_space_before,
                       _table_to_block (+ widths/heights/border/header/font helpers)
classify.py (171)      classify_text → FieldSlot[] (ordered regex priority, \t = hard boundary)
schema.py (370)        FieldSlot, TemplateTableCell, TemplateBlock, TemplatePage, TemplateDocument (.to_dict)
render.py (69)         render_pages (pypdfium2, dpi 200)
vision_backends.py     get_vision_backend: none | llm_vision | dots_ocr/paddleocr_vl (NotImplemented)
llm_vision_backend.py  _LLMVisionBackend.analyze: extract_blocks tool + transcript → refine (scans/images)
llm_text_backend.py    LLMTextBackend: build_template tool on text-layer pages when --vision-backend llm_vision (max_tokens=16384)
refine.py / compare.py refine_blocks (1 corrective retry if similarity < 0.90), similarity, diff_summary
llm_clients.py (344)   build_default_client_and_model: anthropic | openai adapter | g4f adapter

## fill/
pipeline.py (387)      fill_template, _fill_block, _substitute_slots, _scramble_like, load_template,
                       dominant_font, is_landscape_page, page_size_name, page_margins_cm, page_geometries

## build/style
builder.py (937)       build_docx; _style_run, _style_paragraph_format, _render_table, _render_column_group,
                       _add_image_block, _start_page_section, _apply_pending_page_break
style.py (533)         RandomStyleConfig, fill_style_config (low-variance fallback), StyleSampler
oxml_extras.py (316)   raw OOXML helpers: borders, widths, margins, page setup, fields

## content/
base.py      ContentBlock, TableContent, ImageContent, ListContent, PageGeometry
kinds.py     Providers(locale, seed), column_kinds, slot_only_kinds (kind → generator)
fake.py / wikipedia.py / synthetic_table.py / local_images.py   content sources (generate)

## samples/ (QA + loop tooling)
compare_to_source.py (503)  loop step orchestrator, side_by_side/_view PNGs
layout_metric.py            word-level SequenceMatcher alignment (abs x0, relative dy), corpus/baseline
image_layout.py             ink-grid F1 for scan pages, sideways detection
page_diagnostics.py         classify_source_pages, diagnose → hints
overflow.py                 spill page → margin_bottom / space_before recipe
template_runs.py            check_can_extract, record_extraction, track_best, removed_block_hints
pixel_diff.py               blurred red diff heatmap
render_via_libreoffice.py   rasterize_pdf_pages, stack_pages_png
preview.py                  mammoth+Chromium preview (optional)
llm_judge.py                --judge verdict (billed)
templates.py                built-in sample block sets

## balance/ (OCR line dataset balancer; docs/BALANCER.md)
config.py targets.py   BalancerConfig (section `balancer:`), Axis/Targets: bins + target shares, Targets.locate
features.py state.py   text → LineFeatures; BalanceState counters, evaluate → AxisReport; reference.py (tsv / state in)
feasibility.py planner.py  width mask (font×style×size×length), IPF joint target, N_min
selector.py            Selector.offer: accept a line only if no axis quota overflows; blocked_bins diagnostics
line_plan.py           plan_specs → LineSpec[] (cells, lang, numbers, marks, rare chars); punctuation.py placement
line_text.py line_pages.py  spec → text; one-line paragraphs → docx (A3 landscape); alphabet.py roman.py
sources.py extract.py  docx/PDF discovery + batches; pdf_extract wrapper, page candidates (process pool);
                       page degradation via ocr_markup backend/degrade.py (check_degrade_effects at start)
output.py checkpoint.py unique.py  DatasetWriter (tsv/meta/webp, per-PDF transaction), snapshot.json, UniqueTexts
run.py html_report.py timing.py    phase loop, harvest, report; balance_report.html; stage timing, runs.jsonl

## other
generate.py, config.py (AppConfig, load_config), estimate.py, stats.py (DocumentStats, CorpusStats), convert.py
