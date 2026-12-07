# Document → Template → Iterative Refinement → Generation

<p align="center">
  <strong>Language:</strong>
  <b>English</b> |
  <a href="ru/TEMPLATE_PIPELINE.md">🇷🇺 Русский</a>
</p>

> **Status (Experimental):** single-pass extraction (`docgen.extract` → `docgen.fill`) works on clean
> text-layer PDFs, while the **iterative agent refinement loop via skill
> (`.coddy/skills/compare-fill/SKILL.md`) is currently unreliable / work in progress** — free/lite
> vision models frequently stall mid-loop, misjudge layout offsets, or hit rate limits, and complex
> tables or scans rarely converge without manual YAML edits. See [§11](#11-known-limitations).

This guide explains how `docgen` turns a real document (PDF or image) into a `template.yaml`, how
that template can be iteratively refined against the source render, and how a synthetic `.docx`
corpus is generated from the finished template.

> Core design idea: **do not write custom code for every new document.** `docgen` is a finished
> tool; per-document adjustments live in `template.yaml`, edited by an agent (or human) looking at
> the source-vs-generated comparison. Changing `docgen` code itself is a separate developer loop
> (see [§7](#7-two-loops-agent-vs-developer)).

Contents:

1. [Overview](#1-overview)
2. [Stage A — Template Extraction (`docgen.extract`)](#2-stage-a--template-extraction-docgenextract)
3. [`template.yaml` Format](#3-templateyaml-format)
4. [Stage B — Synthetic Slot Filling (`docgen.fill`)](#4-stage-b--synthetic-slot-filling-docgenfill)
5. [Stage C — Building `.docx` (`docgen.builder`)](#5-stage-c--building-docx-docgenbuilder)
6. [Stage D — Rendering & Comparison (`compare_to_source`)](#6-stage-d--rendering--comparison-compare_to_source)
7. [Two Loops: Agent vs Developer](#7-two-loops-agent-vs-developer)
8. [Agent Loop Step by Step (Coddy `/compare-fill`, Experimental)](#8-agent-loop-step-by-step-coddy-compare-fill-experimental)
9. [Stage E — Bulk Corpus Generation](#9-stage-e--bulk-corpus-generation)
10. [Output Directory Layout](#10-output-directory-layout)
11. [Known Limitations](#11-known-limitations)

---

## 1. Overview

```mermaid
flowchart TD
    SRC["Source<br/>form.pdf / scan.jpg"] --> E2

    subgraph EX["A. docgen.extract — once"]
        direction TB
        E2{"does the PDF page have a<br/>usable text layer?"}
        E2 -- "yes" --> E3["pdfplumber reads the PDF directly:<br/>words + coords + fonts,<br/>lines, tables → pdf_layout"]
        E2 -- "no / garbled / image" --> E1["page raster (PIL, 200 dpi)"]
        E1 --> E4["vision backend llm_vision<br/>(model inspects image)"]
        E3 --> E5[classify: FieldSlots]
        E4 --> E5
        E5 --> E6[page geometry]
    end

    E6 --> T[("template.yaml<br/>+ template.extracted.yaml")]

    T --> FILL["B. docgen.fill<br/>slots → fake values"]
    FILL --> BUILD["C. docgen.builder<br/>ContentBlock → filled.docx"]
    BUILD --> C1

    subgraph CMP["D. compare_to_source"]
        direction TB
        C1[LibreOffice: docx → filled.pdf] --> C2[rasterize both sides<br/>page by page]
        C2 --> C3[side_by_side / diff PNG]
        C2 --> C4[layout score 0..1]
        C4 --> C5[DIAGNOSIS + recipes]
        C4 --> C6[BEST: best-template tracking]
    end

    C3 & C5 & C6 --> AG{"agent inspects<br/>numbers & images"}
    AG -. "gap found → edit ONE thing in YAML<br/>(worse → cp template.best.yaml)" .-> T
    AG -- "converged / blocked" --> BEST[("template.best.yaml")]

    BEST --> GEN["E. docgen.fill --n-documents N<br/>synthetic .docx corpus"]
```

Three key pipeline invariants:

| Property | Enforcement |
|---|---|
| Extraction runs **once**; subsequent iterations edit YAML | `template_runs.check_can_extract` refuses to overwrite an edited `template.yaml` unless `--reextract` is passed |
| Every run is **measured** by a single score | `layout_metric.measure_layout_fidelity` → `layout score` |
| A bad edit **never loses** the best template | `template_runs.track_best` → `template.best.yaml` + a `BEST:` line with a ready-to-run `cp` rollback command |

---

## 2. Stage A — Template Extraction (`docgen.extract`)

Entry point: `docgen/extract/pipeline.py::extract_template` (CLI: `python -m docgen.extract`, or
`compare_to_source._extract` inside the comparison loop).

### 2.1 Page Routing

* **Text blocks** come directly from the PDF via `pdfplumber`: words with coordinates, font, size,
  and color (`extract_words`), vector lines/rects (`page.rects`/`page.lines` → fill-in blanks
  `____` and checkboxes), tables (`find_tables`), and embedded images (`page.images`). No OCR is
  performed when the text layer is clean.
* **Page rasters** (`render.render_pages`, `pypdfium2`) are rendered for page dimensions and passed
  to the vision backend only when a page lacks a usable text layer (or saved with `--save-renders`).
* **Image inputs** (`.jpg/.png`) always go through the vision backend.

Vision backends (`vision_backends.get_vision_backend`):

| Name | Status |
|---|---|
| `none` | default; returns 0 blocks for pages without a usable text layer |
| `llm_vision` | working integration (Anthropic / OpenAI-compatible / `g4f`): uses `LLMTextBackend` (`llm_text_backend.py`, `max_tokens=16384`) on text-layer pages and `_LLMVisionBackend` (`max_tokens=4096`) on scan/image pages |
| `dots_ocr`, `paddleocr_vl` | registered stubs raising `NotImplementedError` |

### 2.2 Native Page Extraction (`pdf_layout.extract_page_blocks`)

Steps run in strict order inside `docgen/extract/pdf_layout.py`:
1. `page.find_tables()` → table bounding boxes.
2. `extract_words(size, fontname, color)` → styled words (table words excluded from body).
3. `_modal_body_size` → typical body font size.
4. `_collect_checkbox_words` (5–16 pt squares → `☐`/`☒`) and `_collect_blank_bars` (`______` lines).
5. `_group_words_into_lines` + `_split_line_by_column_gap` (preserving gaps covered by a blank bar).
6. `_text_margins` and `_detect_column_split` (side-by-side columns).
7. `_line_to_block` → `TemplateBlock` (font, size, bold/italic, color, heading detection, alignment,
   left indent, checkbox tab stops).
8. `_merge_same_row_right_aligned_pairs` (`label ... right value` → single block + `right_tab_stop_pt`).
9. Attach blank bars (`trailing_blank_width_pt`), convert tables (`_table_to_block`), extract image
   placeholders (`page.images`, without storing image bytes).
10. Sort by `top`, assign side-by-side columns (`column 0/1`), merge row fragments (`\t` +
    `tab_stops_pt`), merge wrapped paragraph lines, and compute `space_before_pt` / `line_pitch_pt`
    calibrated to LibreOffice's glyph-placement model.

Page geometry (`compute_page_geometry`) infers `orientation`, `page_size_name`
(`A3/A4/A5/Letter/Legal`), and margins from content bounding boxes.

### 2.3 Vision & Text-Layer LLM Extraction (`llm_vision`)

When `--vision-backend llm_vision` is passed:
- **Pages with a clean text layer** are routed to `LLMTextBackend` (`docgen/extract/llm_text_backend.py`),
  which sends extracted words/boxes/fonts/rules to a single `build_template` tool call
  (default `max_tokens=16384`, no separate `refine` pass).
- **Scans, images, or garbled-text pages** go to `_LLMVisionBackend` (`llm_vision_backend.py`),
  which calls the LLM twice per page:
  1. Forced `extract_blocks` tool call → structured `blocks[]` (default `max_tokens=4096`).
  2. Raw full-page transcription → `transcript`.
  3. `refine.refine_blocks` compares similarity between structured text and transcript; if `< 0.90`
     and `--max-refine-iterations > 0`, it runs a correction pass with a diff hint and keeps the
     higher-scoring result.

Every `llm_vision` call is a live LLM API request. `--max-refine-iterations 0` disables the
vision correction pass; `--refine-log path.json` records before/after scores.

### 2.4 Field Classification (`classify.classify_text`)

Each block (and table cell) is scanned by prioritized regexes (non-overlapping; `\t` acts as a hard
boundary):

```
checkbox → reg_number(OGRN 13/15) → tax_id(INN 10/12) → kpp(9) → passport(4+6)
→ url → ip_address → year_range → date → amount → percent → iban → email
→ postal_code → bank_account(20) → card_number(16) → snils → vin → phone
```

Dates inside legal citations (e.g. "Law No. 152 of 27.07.2006") are excluded. Matches become
`FieldSlot(start, end, kind, raw_text)`. Only slots are replaced during fill; **everything outside
slots is copied verbatim**.

---

## 3. `template.yaml` Format

```yaml
source_pdf: data/form.pdf
extracted_at: '2026-09-29T10:00:00+00:00'
pages:
  - index: 0
    width_pt: 595.3
    height_pt: 841.9
    dpi: 200
    orientation: portrait          # portrait | landscape
    page_size_name: A4             # A3 | A4 | A5 | Letter | Legal
    margin_top_pt: 56.7
    margin_bottom_pt: 73.8
    margin_left_pt: 85.0
    margin_right_pt: 42.5
blocks:
  - type: heading                  # heading | paragraph | list | table | image
    page_index: 0
    text: 'APPLICATION'
    bbox: [260.1, 56.7, 335.2, 70.1]   # source reference only (does not position blocks)
    font_name: Times New Roman
    font_size_pt: 14
    bold: true
    alignment: center
    line_pitch_pt: 16.8
  - type: paragraph
    page_index: 0
    text: 'Tax ID 7707083893'
    slots:
      - {start: 7, end: 17, kind: tax_id, raw_text: '7707083893'}
    space_before_pt: 12.4          # vertical gap above block
    left_indent_pt: 36.0
    trailing_blank_width_pt: 120.0 # fill-in line "______"
  - type: table
    page_index: 0
    table_rows:
      - [{text: '#', is_header: true}, {text: 'Amount', is_header: true}]
      - [{text: '1'}, {text: '1625.93', slots: [{start: 0, end: 7, kind: amount, raw_text: '1625.93'}]}]
    table_column_widths_pt: [40.0, 120.0]
    table_row_heights_pt: [14.2, 14.2]
    table_border_style: full
    table_border_width_pt: 0.5
```

What each field controls during build:

| Goal | Field(s) |
|---|---|
| Move block vertically | `space_before_pt`, `line_pitch_pt` |
| Move block horizontally | `left_indent_pt`, `alignment`, `tab_stops_pt`, `right_tab_stop_pt` |
| Side-by-side columns | `column` (`0`/`1`) + `column_x0_pt` |
| Target page | `page_index` |
| Paper size & margins | `pages[i].orientation`, `page_size_name`, `margin_*_pt` |
| Font | `font_name`, `font_size_pt`, `bold`, `italic`, `color_rgb` |
| Fill-in blank line | `trailing_blank_width_pt` |
| Synthetic replacements | `slots` (keep offsets in sync if editing `text`) |
| Tables | `table_*` |

Defaults are omitted on serialization; missing keys fall back to defaults on load.

---

## 4. Stage B — Synthetic Slot Filling (`docgen.fill`)

`docgen/fill/pipeline.py::fill_template(doc, seed, locale)` → `list[ContentBlock]`:
- For each block / table cell, slots are replaced **right-to-left** so earlier offsets remain valid.
- Known kinds use Faker/Mimesis generators from `docgen/content/kinds.py`; unknown kinds fall back
  to `_scramble_like` (digit→digit, letter→letter preserving script and case).
- Image blocks pick a random file from `--local-image-dir` or render a grey placeholder matching
  `bbox`.
- The same `seed` produces identical values so comparison runs remain comparable.

---

## 5. Stage C — Building `.docx` (`docgen.builder`)

`fill_style_config` creates a **low-variance** `StyleSampler` (dominant font, page geometry) used
only as a fallback for axes not explicitly present in the template. `build_docx` renders sections
(starting a new section when paper size/orientation changes between pages), side-by-side column
groups (borderless layout tables), text blocks with exact `line_pitch`/`space_before`/tabs, blank
rules, tables, and images into `filled.docx`.

---

## 6. Stage D — Rendering & Comparison (`compare_to_source`)

`docgen/samples/compare_to_source.py::compare_fill_to_source` converts `filled.docx` → `filled.pdf`
via headless LibreOffice, rasterizes both sides at 150 dpi, and generates:
- `original.png`, `generated.png`, `side_by_side.png`, `diff.png`, plus compact `_view.png` images
  (`≤ 1280 px`, 256 colors) for vision agents;
- `layout_metrics.json` (0..1 layout fidelity score + mean `dx`/`dy`);
- `diagnostics.json` (`DIAGNOSIS` hints + concrete overflow recipes);
- `template.best.yaml` and `best.json` (best-run tracking).

### 6.1 Layout Score & `diff.png`

- For text-layer PDFs, `layout_metric` aligns word sequences on both sides via `SequenceMatcher`
  (comparing each word's absolute `x0` and its `dy` relative to the previous word so a single wrong
  line break penalizes only the break point; extra/missing words and extra pages are penalized).
- For image-only scans, `image_layout.py` scores ink occupancy on a 50×70 grid (F1 with 1-cell
  tolerance, auto-rotating sideways scans).
- `diff.png` blurs both images (Gaussian 4 px) before differencing: soft red haze along lines is
  normal (different fake words), whereas sharp red shapes indicate structural gaps.

---

## 7. Two Loops: Agent vs Developer

| | **Agent Loop** (experimental) | **Developer Loop** |
|---|---|---|
| What is edited | only `out/<doc>/template.yaml` | `docgen/` source code + tests |
| Who runs it | Coddy Agent + vision LLM from `.env` | Developer |
| Instructions | `.coddy/skills/compare-fill/SKILL.md` | local dev workflow |
| Command | `docker compose run --rm agent run_compare_fill_coddy.sh /app/data/form.pdf` | local CLI + `pytest` |
| Isolation | `agent` service mounts repo **read-only**; writes only to `out/` | normal working tree |
| Success criterion | `BEST:` line on one document | `layout score` + `tests/test_layout_metric.py` + `layout_metric --corpus --baseline` |

When the agent hits a gap that cannot be expressed in `template.yaml`, that gap belongs to the
developer loop.

---

## 8. Agent Loop Step by Step (Coddy `/compare-fill`, Experimental)

1. **Extract once:** `compare_to_source --pdf <PDF> --out <OUT> --renderer libreoffice --vision-backend llm_vision`.
2. **Read numbers first:** `layout score`, `dx`/`dy`, `DIAGNOSIS`, and `layout_metric --details`.
3. **Inspect compact views:** read only `side_by_side_view.png` and `diff_view.png` (never
   full-resolution PNGs, to save vision tokens).
4. **Fix ONE gap in `template.yaml`** (priority: page count → missing/extra/misordered blocks →
   margins/indents/spacing → font/size/weight → fine layout) and rebuild with `--template`.
5. **Keep or revert:** check `BEST:`; if worse, restore `template.best.yaml` via the printed `cp`
   command.
6. **Summarize:** score before → after, edits made, and remaining gaps.

Safeguards:
- **Never delete real source blocks** to make content fit (`removed_block_hints` flags deleted
  blocks in `DIAGNOSIS` and marks `BEST:` with a warning).
- Re-extraction is blocked once `template.yaml` has been edited (`TemplateEditedError`).
- Keep `--seed` and `--locale` fixed across iterations.

---

## 9. Stage E — Bulk Corpus Generation

Once a template looks right, generate N synthetic documents:

```bash
python -m docgen.fill --template out/compare-fill/template.best.yaml --out out/corpus --n-documents 500 --seed 1 --locale ru_RU
```

Optionally convert `.docx` → PDF via `python -m docgen.convert --input out/corpus --output out/corpus_pdf`.

---

## 10. Output Directory Layout

```
out/<doc>/
├── template.yaml              working template
├── template.extracted.yaml    untouched extraction snapshot
├── template.best.yaml         highest-scoring template so far
├── best.json                  {"score": …}
├── filled.docx / filled.pdf   rebuilt document and LibreOffice PDF
├── layout_metrics.json        document/page scores and dx/dy
├── diagnostics.json           {"hints": [...]} (same as DIAGNOSIS)
├── original.png  generated.png  side_by_side.png  diff.png
├── side_by_side_view.png  diff_view.png      ← compact views for agent
├── judge_verdict.txt          only with --judge
└── pages/{original,generated,side_by_side,diff}_page_NNN.png
```

---

## 11. Known Limitations

* **Iterative skill loop is currently unreliable:** weaker/free vision models often stop early or
  stall across multi-turn edit→verify loops, misread small layout shifts in PNG diffs, or hit API
  quotas. Complex forms and scans usually still require manual `template.yaml` edits.
* A line with multiple separate blank bars (`"___" ________ 20__`) merges into a single trailing
  blank width rather than per-segment blanks.
* `find_tables()` misses tables with non-standard borders (thin/colored lines or shading-only); they
  extract as plain text + rules.
* Verdana/Tahoma have no metric-compatible free substitute (DejaVu Sans is used).
* Text outside detected slots is copied verbatim (e.g. person names are not regex-matched); always
  review `template.yaml` before sharing outputs derived from private documents.
* `postal_code` can occasionally match the integer part of an amount (`18225,83`), and 9-digit
  numbers are ambiguous between KPP and BIK.
