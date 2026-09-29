<!-- Generated: 2026-09-29 | Files scanned: 41 py + docker/.coddy | Token estimate: ~800 -->
# Architecture

Single Python package `docgen/` (no web service). Python 3.12, python-docx, pdfplumber, LibreOffice.
Detailed flow: `docs/TEMPLATE_PIPELINE.md` (real doc), `docs/RANDOM_GENERATION.md` (scratch).

## Three entry modes
```
real doc  : extract → template.yaml → fill → build → .docx      (main; YAML tuned per doc by agent)
samples   : samples/templates.py blocks → fill → build → .docx
scratch   : config.yaml → generate (wikipedia|fake content + RandomStyleConfig) → build → .docx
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

## Runtime
- docker/Dockerfile: python:3.12-slim + libreoffice-writer + fonts (liberation, dejavu, carlito,
  paratype) + coddy 1.2.37 binary. No entrypoint.
- docker-compose.yml: `sandbox` (repo rw at /app), `agent` (extends sandbox, repo ro, out rw),
  `g4f` (profile, 127.0.0.1:1337).
