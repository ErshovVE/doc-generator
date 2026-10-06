<!-- Generated: 2026-10-06 | Files scanned: 69 py (docgen) + 39 tests + docker/.coddy | Token estimate: ~1050 -->
# Architecture

Single Python package `docgen/` (no web service). Python 3.12, python-docx, pdfplumber, LibreOffice.
Detailed flow: `docs/TEMPLATE_PIPELINE.md` (real doc), `docs/RANDOM_GENERATION.md` (scratch),
`docs/BALANCER.md` (OCR line dataset).

## Four entry modes
```
real doc  : extract → template.yaml → fill → build → .docx      (main; YAML tuned per doc by agent)
samples   : samples/templates.py blocks → fill → build → .docx
scratch   : config.yaml → generate (wikipedia|fake content + RandomStyleConfig) → build → .docx
balance   : config.yaml `balancer:` → docgen.balance → dataset.tsv + crops (OCR line dataset, see below)
```

## Main pipeline (compare_to_source.compare_fill_to_source)
```
PDF/img ─extract.pipeline.extract_template─▶ TemplateDocument ─write_template─▶ template.yaml
  per page: text layer ok? pdf_layout.extract_page_blocks : vision backend.analyze(image)
  then compute_page_geometry, classify_text → FieldSlots
template.yaml ─fill.pipeline.load_template/fill_template─▶ List[ContentBlock]
  ─style.fill_style_config + StyleSampler─▶ builder.build_docx ─▶ filled.docx
  ─convert (soffice)─▶ filled.pdf ─rasterize─▶ page PNG pairs, diff, *_view.png
  ─layout_metric─▶ score ─template_runs.track_best─▶ template.best.yaml
  ─page_diagnostics + overflow + removed_block_hints─▶ DIAGNOSIS (diagnostics.json)
```

## Balancer (docgen.balance, `python -m docgen.balance`)
```
targets+mask (targets, feasibility, planner IPF) ─ N_min check ─▶ restore (snapshot.json + meta.jsonl tail)
loop per batch (50 pages), until n_lines or STOP:
  phase 1: generate.generate_batch (fake docs, 5 fonts, A3) ─┐
  phase 2: line_plan.plan_specs → line_text.make_text → line_pages.build_line_docs (1 doc, A3 land.) ─┤
  ─convert (soffice)─▶ PDF ─extract.pdf_candidates[_parallel] (ocr_markup pdf_extract, process pool)─▶ Candidate
     (balancer.degrade.page_share > 0: render → ocr_markup degrade.maybe_degrade_page → per line choose_crop)
  ─normalize_text─ alphabet check ─▶ Selector.offer (quota per axis) ─▶ DatasetWriter.add/commit (WebP crops)
  ─▶ write_state (balance_state.json, snapshot.json); phase 1→2 when yield < 10%
end: write_report → balance_report.yaml/.html (axes, chars, ellipsis, unique, timing); exit 0 balanced / 1 not / 2 abort
```

## Two iteration loops
- Agent loop (primary): Coddy + `.coddy/skills/compare-fill/SKILL.md`, compose service `agent`
  (repo :ro, only out/ rw). Edits ONLY `out/<doc>/template.yaml`, rebuilds with `--template`.
- Dev loop: `.claude/commands/compare-fill.md`. Edits docgen code; guard = tests/test_layout_metric.py
  + `layout_metric --corpus --baseline`.

## Boundaries
- `extract/schema.py` (TemplateBlock) ≠ `content/base.py` (ContentBlock): parallel schemas,
  joined only in `fill/pipeline.py`. Shared vocab: BlockType, FieldSlot.kind == kinds.py keys.
- Style precedence in builder: extracted per-block value > StyleSampler fallback, per axis.
- LLM access only via `extract/llm_clients.py` (llm_vision backend, samples/llm_judge.py).
- `balance/` reuses `generate`/`builder`/`convert` as-is and imports `ocr_markup` `backend/pdf_extract.py`,
  `backend/labels.py` and (degradation on) `backend/degrade.py` (OCR_MARKUP_PATH); it never imports `extract/` or `fill/`. Label ≠ picture only via `extract.normalize_text`.

## Runtime
- docker/Dockerfile: python:3.12-slim + libreoffice-writer + fonts (liberation, dejavu, carlito,
  paratype) + coddy 1.2.37 binary. No entrypoint.
- docker-compose.yml: `sandbox` (repo rw at /app), `agent` (extends sandbox, repo ro, out rw),
  `g4f` (profile, 127.0.0.1:1337), `balancer` (profile, own Dockerfile stage: +Debian fonts incl. contrib, libgl1 for augraphy/opencv;
  ../ocr_markup ro at /ocr_markup).
