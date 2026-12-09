# Balanced OCR Line-Dataset Builder (`docgen.balance`)

<p align="center">
  <strong>Language:</strong>
  <b>English</b> |
  <a href="ru/BALANCER.md">🇷🇺 Русский</a>
</p>

Status: **production-ready**. Converges across all axes at 20k lines (seeds 1, 3, 7) and 100k lines
(and used for 2.5M+ synthetic training lines); every output line contains only characters from the
model alphabet. Underline detection is not yet measured. Benchmark numbers and known limitations are
in [§16](#16-run-results-and-known-limitations).

The goal is to produce a text-line dataset (`path\ttext` or `path\ttext\tw\th`, crop image + ground
truth) whose distribution across **font, size, style, length, language, numbers, punctuation, and
alphabet coverage** matches configured targets. When an existing dataset is supplied as a reference,
the balancer generates only the missing deficit so that the **union** hits the target distribution.

## Quick Start

```bash
# In Docker: LibreOffice and fonts are bundled; sibling ../ocr_markup is mounted read-only
docker compose --profile balancer run --rm balancer --n-lines 20000 --parallel 4 --append-crop-size --seed 1

# Locally (requires LibreOffice, fonts from balancer.fonts, and sibling ocr_markup or OCR_MARKUP_PATH)
python -m docgen.balance --config config.yaml --n-lines 20000 --parallel 4 --seed 1
```

| Flag | Description |
|---|---|
| `--config` | `config.yaml` (`balancer:` section) |
| `--n-lines N` | number of lines to generate (overrides `balancer.n_lines`); aborts if below `N_min` |
| `--out DIR` | `balancer.output_dir` |
| `--source PATH` | pre-existing `.docx`/PDF file or directory harvested before new generation (repeatable) |
| `--plain N` | exactly N lines "as they come": no feasibility mask, no quota gate (`Selector(accept_all)`); same generation code ([§17](#17-two-modes-harvest-vs-generate)) |
| `--harvest-only` | HARVEST mode: ingest existing sources (`--source`, `balancer.sources`) and stop — zero generation, no balance gate ([§17](#17-two-modes-harvest-vs-generate)) |
| `--parallel N` | worker processes for PDF conversion, `.docx` generation, and page extraction (default `1`) |
| `--seed S` | deterministic text & batch seeds |
| `--append-crop-size` | write `path\ttext\tw\th` (crop pixel dimensions, compatible with PaddleOCR `MultiScaleDataSet`) |
| `--dry-run` | pre-flight check only (feasibility & minimum volume `N_min`) |
| `--report-only` | recompute `balance_state.json` and reports from already-collected lines without generating |
| `--no-snapshot` | bypass `snapshot.json` and rescan full `meta.jsonl` ([§14](#14-large-scale-runs)) |

Exit codes: `0` — balanced, `1` — not balanced (details in `balance_report.yaml` / `.html`), `2` —
aborted before generation.

Contents:

1. [Design Decisions](#1-design-decisions)
2. [Overview](#2-overview)
3. [Target Distributions and Bins](#3-target-distributions-and-bins)
4. [Where Line Features Come From](#4-where-line-features-come-from)
5. [Reference Input (Existing Dataset or Prior Run)](#5-reference-input-existing-dataset-or-prior-run)
6. [Pre-Flight Check: Feasibility & Minimum Volume](#6-pre-flight-check-feasibility--minimum-volume)
7. [Two-Phase Generation Loop](#7-two-phase-generation-loop)
8. [Balance Criterion](#8-balance-criterion)
9. [`ocr_markup` Integration](#9-ocr_markup-integration)
10. [Modules, Config, and Output Layout](#10-modules-config-and-output-layout)
11. [Implementation Stages & Tests](#11-implementation-stages--tests)
12. [Risks and Open Questions](#12-risks-and-open-questions)
13. [Alphabet and Punctuation](#13-alphabet-and-punctuation)
14. [Large-Scale Runs](#14-large-scale-runs)
15. [Timing and Progress](#15-timing-and-progress)
16. [Run Results and Known Limitations](#16-run-results-and-known-limitations)
17. [Two Modes: Harvest vs Generate](#17-two-modes-harvest-vs-generate)

---

## 1. Design Decisions

| Topic | Decision |
|---|---|
| Dataset unit | one visual line = one crop (single PDF text object, no line wraps; uniform style per line) |
| Output format | `path\ttext\n` (or `path\ttext\tw\th\n` with `--append-crop-size`), matching `ocr_markup` `good.txt` |
| Fonts | uniform across `balancer.fonts` (40 free Cyrillic-capable families in `config.yaml`, [§12](#12-risks-and-open-questions)); missing faces (bold/italic) are masked out |
| Font size | 8–24 pt, step 0.5; plateau on 8–14 pt, exponential decay to 20 % of plateau at 24 pt |
| Style | regular 40 %, italic 25 %, bold 25 %, bold-italic 10 %; underline 2 % independently |
| Length | 1–250 chars (with spaces); plateau 1–125, tail 126–250 **at least 20 %** of plateau (no upper cap) |
| Language | `ru` / `en` / `none` (no letters); `none` = 5 %, remaining split `ru:en = 50:50` |
| Numbers | standalone digit group (`\b\d+\b`); 10 % of lines have ≥ 1 number; digit length 1–25 uniformly |
| Tolerance | target 1.0 pp, hard limit 3.0 pp ([§8](#8-balance-criterion)) |
| External reference | contributes to `length`, `lang`, `has_number`, `number_digits`; unknown visual axes (`font`/`size`/`style`) are left out of those axes' denominators |
| Insufficient volume | if `n_lines < N_min`, abort before generating |
| Page size | up to A3 landscape (required to fit 250-char lines without wrapping) |
| Generation | Phase 1: full documents with quota selection; when batch yield drops below 10 % → Phase 2 targeted line pages |
| Batch step | 50 pages (5 documents × 10 pages): generate → PDF → extract → select → replan |
| Extraction | imports `ocr_markup/backend/pdf_extract.py` via `OCR_MARKUP_PATH` / `balancer.ocr_markup_path` |

---

## 2. Overview

```mermaid
flowchart TD
    CFG[config.yaml: balancer] --> T[Axis targets + feasibility mask]
    REF[Input: dataset.tsv or balance_state.json] --> C0[Initial counters]
    T --> NMIN{N_min ≤ n_lines?}
    C0 --> NMIN
    NMIN -- no --> ABORT[Abort: log required >= N_min]
    NMIN -- yes --> LOOP

    subgraph LOOP[50-page batch]
      direction TB
      P[Plan: remaining deficit] --> G1[Phase 1: full documents]
      P --> G2[Phase 2: targeted line pages]
      G1 --> PDF[docx → PDF, LibreOffice]
      G2 --> PDF
      PDF --> EX[pdf_extract: lines + boxes + font/size/style]
      EX --> SEL[Select: accept only if within every axis quota]
      SEL --> ST[Update counters & balance_state.json]
    end

    ST --> CHK{Balanced or n_lines reached?}
    CHK -- no --> P
    CHK -- yes --> OUT[dataset.tsv + crops/ + reports]
```

---

## 3. Target Distributions and Bins

Defaults (all configurable in `config.yaml`):

| Axis | Bins | Target share |
|---|---|---|
| `font` | families in `balancer.fonts` | `1/F` each |
| `size` | `8.0, 8.5, …, 24.0` (33 bins) | weight `1` on 8–14; `exp(-ln5 · (s-14)/10)` on 14–24 (0.2 at 24); normalized |
| `style` | `regular / italic / bold / bold_italic` | `0.40 / 0.25 / 0.25 / 0.10` |
| `underline` | `yes / no` | `0.02 / 0.98` |
| `length` | `1–10, 11–20, …, 241–250` (25 bins of 10 chars) | plateau `1` on 1–125; tail planned at exponential down to `0.2 × 1.25` (`TAIL_PLAN_MARGIN`), checked only against floor `0.2` |
| `lang` | `ru / en / none` | `0.475 / 0.475 / 0.05` |
| `has_number` | `yes / no` | `0.10 / 0.90` |
| `number_digits` | `1…25` (per number, not per line) | `1/25` each |

Language is `none` if the line has no letters; otherwise whichever script dominates (Cyrillic → `ru`,
Latin → `en`). A number is a standalone digit run not touching letters (`"12.05.2024"` has three
numbers; `"A4"` has none).

---

## 4. Where Line Features Come From

Every feature is measured from the **rendered PDF**, never trusted from generator intent (LibreOffice
silently substitutes missing fonts and may synthesize bold):

| Feature | Source |
|---|---|
| length, language, numbers | extracted text layer |
| font | `FPDFText_GetFontInfo` → normalized family name; unlisted fonts are rejected |
| size | `FPDFText_GetFontSize` (with transform matrix) → rounded to 0.5 pt |
| bold | `Bold` in font name (`FPDFText_GetFontWeight` consistently returns 400 in pdfium) |
| italic | Italic flag in `FontInfo` or `Italic`/`Oblique` in name |
| underline | not present in pdfium text layer (separate path object — see [§12](#12-risks-and-open-questions)) |

Mixed-style text objects (different font/size/style inside one line) are discarded.

---

## 5. Reference Input (Existing Dataset or Prior Run)

`balancer.reference` (optional):
- **`*.tsv` / `*.txt`** (`path\ttext`): counts `length`, `lang`, `has_number`, `number_digits`;
  unknown visual axes (`font`, `size`, `style`, `underline`) are tracked only over generated lines.
- **`balance_state.json`**: full state from a previous run; continues from those counters.

External reference lines are never copied into `output_dir`; only the newly generated complement is
written.

---

## 6. Pre-Flight Check: Feasibility & Minimum Volume

- **Feasibility mask:** estimates line width (`length × em_per_char(font, style) × size`) against
  usable A3 landscape width (`~1105 pt`), masking impossible `(font, style, size, length)` cells and
  missing font faces.
- **Joint target (IPF):** iterative proportional fitting distributes target marginals over unmasked
  cells. If IPF cannot converge within tolerance, the balancer aborts with diagnostics before
  generating.
- **Minimum volume (`N_min`):** since generation can only add lines, for every constrained bin `i`
  with existing count `oᵢ` out of `N₀`, `N_min = max(oᵢ / (tᵢ + ε)) − N₀`. If `n_lines < N_min`, the
  run aborts (exit code `2`).

---

## 7. Two-Phase Generation Loop

### Resuming & Existing Sources
Already-generated work is never discarded:
1. Prior accepted lines are restored from `meta.jsonl` (or `snapshot.json`).
2. Pre-existing documents from `--source` / `balancer.sources` and `output_dir/batches/` are
   harvested first.
3. New batches are generated only if deficit remains.

### Selection
A line is accepted only if **no axis** exceeds its bin quota (`tᵢ · (K + n_lines) − oᵢ`). Lines with
unlisted fonts, out-of-range size/length, out-of-alphabet characters, or control/tab characters are
rejected immediately.

### Phase 1 — Full Documents
Calls `docgen.generate` with balancer-tuned overrides (5 documents × 10 pages per batch, `--source
fake`, A3 enabled, 8–24 pt sizes, ~35 % bold/italic, only fonts with full 4 faces and full alphabet).
When batch yield (`accepted / extracted`) falls below `phase_switch_yield` (`10 %`), the run
switches permanently to Phase 2.

### Phase 2 — Targeted Line Pages
1. Remaining deficit → masked IPF → exact per-line specifications `(font, style, size, length, lang,
   numbers, punctuation, rare chars)`.
2. Texts are synthesized to spec (word-boundary trimming, injected numbers, punctuation placement,
   rare characters, optional TOC leaders and Roman numerals).
3. Packed into a single A3-landscape `.docx` of single-line paragraphs, converted via LibreOffice,
   extracted, and re-verified from the PDF.
4. If Phase 2 yield stays below `phase2_min_yield` (`50 %`) for 3 consecutive batches (or yields 0
   lines), the run stops with diagnostics unless ≤ 0.1 % of `n_lines` remains.

---

## 8. Balance Criterion

Evaluated over the union of reference + generated lines:
- **Exact-target axes** (`font`, `size`, `style`, `lang`, `has_number`, `number_digits`,
  `has_punct`, `punct_mark`): `|actual − target| ≤ 1.0 pp` (warn up to `3.0 pp`; fail above `3.0 pp`).
- **Length plateau (1–125):** within `1.0 pp` per bin.
- **Length tail (126–250):** each bin `≥ 0.2 × plateau_mean` (no upper bound).
- **Alphabet coverage:** every character ≥ `char_floor` (`5 %`) of its group's mean frequency.
- **Ellipsis `...`:** at least half of `punctuation.ellipsis_share`.

---

## 9. `ocr_markup` Integration

`docgen.balance` imports `ocr_markup/backend/pdf_extract.py` (`extract_page_text_lines`),
`backend/labels.py` (shared label-normalization table), and optionally `backend/degrade.py`
(Augraphy page degradation when `balancer.degrade.page_share > 0`).

---

## 10. Modules, Config, and Output Layout

### Modules (`docgen/balance/`)

| Module | Responsibility |
|---|---|
| `config.py` | `balancer:` section → `BalancerConfig` + validation |
| `targets.py` | axis bins, target shares, line-to-bin mapping |
| `features.py` | text features + pdfium font/size/style normalization |
| `state.py` | `BalanceState`: counters, JSON I/O, deviation metrics |
| `reference.py` | loads `.tsv` or `balance_state.json` into `BalanceState` |
| `fonts.py` | probes installed faces & glyph coverage via `fontconfig` |
| `feasibility.py` | per-font `em_per_char` table & feasibility mask |
| `planner.py` | `N_min`, masked IPF, generation quotas |
| `selector.py` | quota-based line acceptance & rejection reasons |
| `line_plan.py` | Phase 2 line specifications (cells, numbers, punctuation, rare chars) |
| `line_text.py` | text synthesis matching a `LineSpec` |
| `punctuation.py` | natural punctuation placement, combos, ellipses, clusters, TOC leaders |
| `alphabet.py` | model alphabet & character-floor coverage |
| `roman.py` | Roman numerals in lines |
| `line_pages.py` | Phase 2 single-line `.docx` builder |
| `sources.py` | existing docx/PDF discovery, conversion, Phase 1 config |
| `extract.py` | `ocr_markup` wrapper: rendering, line extraction, cropping, page degradation |
| `output.py` | `DatasetWriter`: `dataset.tsv`, `meta.jsonl`, lossless WebP crops, per-PDF transactions |
| `checkpoint.py` | `snapshot.json` fast-resume checkpoint |
| `unique.py` | unique-text counter |
| `run.py` | main two-phase batch loop |
| `html_report.py` | self-contained `balance_report.html` (inline SVG charts) |
| `timing.py` | stage timings, progress logging, `runs.jsonl` |
| `__main__.py` | CLI entry point |

### Key Config (`config.yaml` → `balancer:`)

Loaded by `docgen/balance/config.py::load_balancer_config` (independent of `docgen/config.py`).
Highlights:
- `n_lines`, `reference`, `sources`, `ocr_markup_path`, `output_dir`, `append_crop_size`
- `pages_per_document: 10`, `pages_per_batch: 50`, `phase_switch_yield: 0.10`, `phase2_min_yield: 0.50`
- `tolerance_pp: 1.0`, `hard_limit_pp: 3.0`, `max_page: A3`, `font_max_unrenderable: 0.30`
- `fonts`, `size`, `style`, `underline`, `length`, `lang`, `numbers`, `punctuation`, `alphabet`
- `degrade: { page_share: 0.0, min_contrast: 25, effects: null }` — full-page print/scan
  degradation via `ocr_markup/backend/degrade.py` (Augraphy). Only geometry-preserving effects are
  allowed (`GeometryChangedError` aborts the run); lines rendered illegible by an effect fall back
  to the clean page crop (~10–15 % of degraded-page lines).

### Output Directory (`output_dir`)

```
dataset.tsv                crops/N/image_XXXXX.webp\ttext (or ...\ttext\tw\th with --append-crop-size)
crops/                     lossless WebP line crops
meta.jsonl                 per-crop metadata (font, size, style, length, lang, numbers, phase, w, h, degraded)
balance_state.json         axis counters + targets (resume / reference input)
balance_report.yaml        per-axis target/actual/deviation, alphabet coverage, unique texts, timing, verdict
balance_report.html        visual report with inline SVG charts
harvested.txt              processed PDFs (not re-read on resume)
failed_pdfs.txt            unreadable PDFs (skipped on resume)
snapshot.json              fast-resume checkpoint
runs.jsonl                 run history log
batches/NNNN/summary.json  per-batch stage timings and yield
batches/NNNN/docx|pdf      Phase 1 documents (preserved for reuse)
sources_pdf/               converted PDFs from balancer.sources
```

---

## 11. Implementation Stages & Tests

All 6 implementation stages (reconnaissance, `ocr_markup` `extract_page_text_lines`, targets/features,
IPF planner/selector, Phase 1, Phase 2, reports & degradation) are complete with unit and
LibreOffice integration tests (`tests/test_balance*.py`).

---

## 12. Risks and Open Questions

1. **Text-object granularity (resolved):** LibreOffice emits one PDF text object per visual line
   (even under `JUSTIFY`), except in Word fields and TOC rows.
2. **Fonts:** only free Cyrillic-capable fonts are used (no Microsoft proprietary fonts). The Docker
   `balancer` stage bundles Liberation, Carlito, PT, DejaVu, FreeFont, Noto, IBM Plex, Open Sans,
   Roboto, CMU, plus curated free fonts in `data/fonts/` (licenses in `data/fonts/licenses/`). At
   startup, `fonts.py` verifies real bold/italic faces via `fontconfig`, drops zero-area glyphs, and
   skips any font whose estimated unrenderable share exceeds `font_max_unrenderable` (`30 %`).
3. **Underline (not yet measured):** Phase 2 underlines 2 % of lines, but pdfium does not expose
   underline in the text layer (`underline` axis is reported as `empty` and excluded from verdict).
4. **Phase 1 yield** may drop below 10 % on the first batch when only tail bins remain — expected
   behavior (immediate switch to Phase 2).
5. **20–25 digit numbers** are rare in prose and are filled in Phase 2.

---

## 13. Alphabet and Punctuation

- **Default alphabet** ([`data/alphabets/ru_en.txt`](../data/alphabets/ru_en.txt)): 33+33 Russian letters (including
  `ё`/`Ё`), 26+26 English letters, 10 digits, and 36 punctuation symbols (`. , ! " № ; % : ? ( ) - =
  @ # $ _ + / \ ^ & « » * ' { } [ ] ± < > ~ ° —`). Custom alphabets can be supplied via
  `balancer.alphabet.file`.
- **Label normalization** (`ocr_markup/backend/labels.py`): typographic dashes (`–` → `—`), curly
  double quotes (`“ ” „ ‟` → `"`), and curly single quotes/apostrophes (`‘ ’ ‚ ‛` → `'`) are
  rendered as-is on the image (40 % of Phase 2 dashes/quotes use typographic glyphs) and normalized
  in the label. Out-of-alphabet lines are rejected.
- **Character floor (`char_floor: 0.05`):** every character appears at least at 5 % of its group's
  mean frequency (including rare letters like `ё`, `ъ`, and ALL-CAPS `Ъ`, `Ы`, `Ь` via
  `caps_line_share: 0.03`).
- **Punctuation (`punctuation.py`):** 75 % of lines contain punctuation placed in natural positions
  (paired brackets/quotes, compound hyphens, slashes/paths, combos `?! ?.. :— »! ).`, 3-dot ellipses
  `...`, and Roman numerals via `roman.py`).

---

## 14. Large-Scale Runs

- **Snapshot (`snapshot.json`):** written after every batch so restarts read only the tail of
  `meta.jsonl` (0.5 s vs 1.9 s at 20k lines; minutes saved at 2M lines). Invalidated automatically
  if bins/format/file tails change or `--no-snapshot` is passed.
- **Parallel harvesting (`--parallel N`):** pages of a PDF are rendered/cropped across `N` worker
  processes while quota selection stays deterministic and sequential.
- **Unique texts (`unique.py`):** tracks exact-match text uniqueness (~90 % at 20k–100k lines;
  repeats come mainly from Phase 1 short Faker headings).

---

## 15. Timing and Progress

Progress lines log accepted counts, speed (lines/min), ETA, and per-stage timings (`generate`,
`convert`, `harvest`). Lossless WebP crops use `quality=20` (`WEBP_EFFORT`, bit-exact pixels, ~4–5×
faster than default effort with only +7 % file size) encoded in a thread pool. Phase 2 packs each
batch into a single A3-landscape `.docx` to minimize LibreOffice startup overhead.

---

## 16. Run Results and Known Limitations

Measured on 4 CPU cores (`--parallel 4`, Docker LibreOffice, default alphabet):

| Run | Result | Wall Time | Throughput |
|---|---|---|---|
| 20k lines (seeds 1, 3, 7) | all axes within tolerance (**BALANCED**), 20,000 lines | 2m 13s – 2m 21s | 8,500–9,000 lines/min |
| 100k lines (seed 1) | all axes within tolerance (**BALANCED**), 99,977 lines | 9m 04s | ~11,000 lines/min |

Time breakdown at 100k lines: `generate` 15 %, `convert` 24 %, `harvest` (render + WebP encode +
select) 61 %. Storage: ~12 KB/crop (~1.2 GB per 100k lines, ~24 GB per 2M lines).

**Known limitations:**
1. Underline is not measured in the PDF text layer.
2. `№ % +` run slightly below target (~1.5 % vs 2.0 %, still within tolerance) because they attach
   only to numeric/no-letter lines.
3. Up to 0.1 % of `n_lines` may remain unfilled at the tail (unfeasible cells); the run finishes
   gracefully.
4. No hard deduplication on text (only tracking via `unique.py`).
5. Phase 1 accounts for most short-line repeats on large runs.
6. `--parallel` uses `spawn` (Windows-compatible); `--parallel 1` runs in-process.

*(Development history appendices — Stage 0 reconnaissance, first 10k run, and review fixes — are
available in the Russian version: [docs/ru/BALANCER.md](ru/BALANCER.md#приложения-история-разработки).)*
## Additional languages: ka (Georgian) and sr (Serbian)

`balancer.lang` accepts any non-empty subset of `ru | en | ka | sr | none` summing to 1, so the
ru/en configs (`{ru, en, none}`) keep working unchanged. Per-language runs use dedicated configs:
`config.ka.yaml` (`lang: {ka: 0.95, none: 0.05}`, `alphabet.file: data/alphabets/ka.txt`) and
`config.sr.yaml` (`lang: {sr: 0.95, none: 0.05}`, `alphabet.file: data/alphabets/sr.txt`).

Alphabet grouping (`docgen/balance/alphabet.py`) adds `ka` (Mkhedruli, no case), `sr_cyr` and
`sr_lat` (Serbian-specific Cyrillic/Latin beyond the shared Russian/English sets); characters outside
the known groups now raise a warning instead of silently landing in `other`.

**Phase 2 synthesis (ka/sr).** The installed Faker has no usable ka locale (`ka_GE.words()`
returns Latin filler, not Mkhedruli) and no `sr_RS`, so phase 2 takes ka/sr words from files:
`balancer.words_file` maps a language to a file of words (separated by any whitespace;
`config.ka.yaml` and `config.sr.yaml` point at the Wikipedia word lists in `../PaddleOCR`).
In Docker these lists come through the `balancer` service's `../PaddleOCR:/PaddleOCR:ro`
bind mount; Docker silently creates an empty dir when the sibling checkout is absent, so
verify it exists before a ka/sr run (a missing word file degrades phase 2 with a warning).
Phase 1 (fake content) is skipped for purely ka/sr configs — there is nothing for Faker to
say in those languages. A missing or empty words file degrades honestly: phase 2 logs a
warning and skips those lines instead of crashing. The alternative for ka/sr is
`balancer.sources` / `--source` (existing Georgian/Serbian docx/PDF, harvested and balanced)
or `docgen.generate` with `content_source: wikipedia` (ka.wikipedia.org / sr.wikipedia.org).
Line language on harvest is re-detected from extracted text (`features.detect_lang`):
Mkhedruli reads as `ka`, Serbian special characters (Cyrillic ђ ј љ њ ћ џ and gajica
č ć š ž đ) as `sr`.

**Font.** ka requires a Mkhedruli-capable family (`Noto Sans Georgian`, file in `data/fonts/`)
registered in system fontconfig, else all fonts are skipped and the run aborts.

## New language / script in 4 steps (multialphabet generation)

Implemented per `.claude/PRPs/plans/multialphabet-generation.plan.md` (2026-12-09): adding a
language or writing system to the balancer is configuration, not code edits.

1. **Alphabet.** Make sure the model alphabet (`balancer.alphabet.file`, e.g. `data/alphabets/sr.txt`)
   covers the script; characters outside known groups land in `other` with a warning
   (`alphabet.py` groups drive coverage floors and the rare-character reserves).
2. **Languages and scripts.** `balancer.lang` accepts any non-empty subset of `ru | en | ka | sr | none`
   summing to 1, plus explicit script pseudo-keys `<lang>:<script>` where `<script>` is an alphabet
   group without case split (`ka`, `sr_cyr`, `sr_lat`; `SCRIPT_GROUPS` in `alphabet.py`). Example:
   `lang: {sr:sr_cyr: 0.475, sr:sr_lat: 0.475, none: 0.05}` gives Serbian lines a fixed Cyrillic/Latin
   share through the existing quota mechanism -- no separate config per script. Plain and pseudo keys
   of the same language may not be mixed. Harvested lines are placed by detected script
   (`features.detect_script`: decisive characters only); a line without decisive characters of that
   base language is rejected as out-of-range rather than guessed into a bin.
3. **Word sources.** `balancer.words_source` maps each language in `lang` to a weighted pool of
   sources: `- {path: ..., weight: ...}` (word file or glob pattern, relative to the run directory)
   and/or `- {faker: <locale>, weight: ...}` (already-installed Faker locale, nothing downloaded);
   optional `script:` tags a file source for the `<lang>:<script>` pseudo-keys (untagged files act as
   fallback). Sampling is proportional to weights and deterministic under the seed; words are deduped
   across a language's sources. Languages without entries keep the built-in behavior (Faker for ru/en).
   A missing/unreadable file or unavailable locale degrades honestly with a warning (phase 2 skips
   those lines). The legacy `balancer.words_file` still works (one path per language, weight 1.0) but
   emits a `DeprecationWarning`; migrate it into `words_source`. Rare-letter reserves (`_RARE_WORDS`)
   and short-word lists stay as priority examples for ru/en; other languages derive them from their
   own word pools, so a new language needs no code change.
4. **Fonts.** Add families that render the script to `balancer.fonts` (or rely on
   `balancer.allow_any_font` / `BALANCER_ALLOW_ANY_FONT` for harvested lines from real PDFs);
   fonts that cannot draw most requested lines are skipped before the run starts.

Working mixtures: `config.ka.yaml` (`lang: {ka: 0.7, en: 0.3}`, ka words from the Wikipedia file,
en via installed Faker `en_US`) and `config.sr.yaml` (Cyrillic/Latin shares via pseudo-keys,
`data/words/sr_lat_words.txt` + `sr_cyr_words.txt` weighted, Wikipedia list as untagged fallback).
Merging several languages into one dataset is then just building one config with several language
keys over one alphabet file. **Not implemented (future work):** mixed strings -- a Latin insertion
inside one Georgian/Serbian line stays monolingual by design (harvest gives such lines naturally);
making quotas and length bins aware of intra-line script mixing is a separate task.

## Новый язык / письменность за 4 шага (мультиалфавитная генерация)

Реализовано по плану `.claude/PRPs/plans/multialphabet-generation.plan.md` (2026-12-09): добавление
языка или письменности в балансировщик -- это конфигурация, а не правки кода.

1. **Алфавит.** Убедитесь, что алфавит модели (`balancer.alphabet.file`, например
   `data/alphabets/sr.txt`) покрывает письменность; символы вне известных групп попадают в `other`
   с предупреждением (группы `alphabet.py` задают полы покрытия и резервы редких символов).
2. **Языки и письменности.** `balancer.lang` принимает любое непустое подмножество
   `ru | en | ka | sr | none` с суммой 1, плюс явные псевдоключи письменностей
   `<язык>:<скрипт>`, где `<скрипт>` -- группа алфавита без деления на регистр (`ka`, `sr_cyr`,
   `sr_lat`; `SCRIPT_GROUPS` в `alphabet.py`). Пример: `lang: {sr:sr_cyr: 0.475, sr:sr_lat: 0.475,
   none: 0.05}` задаёт долю кириллицы/латиницы сербских строк через существующий механизм квот --
   отдельный конфиг на каждую письменность не нужен. Обычный и псевдоключ одного языка одновременно
   использовать нельзя. Harvested-строки раскладываются по определённой письменности
   (`features.detect_script`: только решающие символы); строка без решающих символов своего базового
   языка отбраковывается как out_of_range, а не угадывается в бин.
3. **Источники слов.** `balancer.words_source` сопоставляет каждому языку из `lang` взвешенный пул
   источников: `- {path: ..., weight: ...}` (файл слов или glob-путь, относительный от каталога
   запуска) и/или `- {faker: <локаль>, weight: ...}` (уже установленная локаль Faker, ничего
   скачивать не нужно); необязательный `script:` помечает файловый источник под псевдоключи
   `<язык>:<скрипт>` (файлы без метки -- общий fallback). Сэмплирование пропорционально весам и
   детерминировано под seed; слова дедуплицируются между источниками языка. Языки без записей
   сохраняют встроенное поведение (Faker для ru/en). Отсутствующий/непрочитанный файл или
   недоступная локаль честно деградируют с предупреждением (фаза 2 пропускает такие строки).
   Старый `balancer.words_file` продолжает работать (один путь на язык, вес 1.0), но выдаёт
   `DeprecationWarning`; переносите его в `words_source`. Резервы редких букв (`_RARE_WORDS`) и
   списки коротких слов остаются приоритетным примером для ru/en; остальные языки выводят их из
   собственных словарей, поэтому новый язык не требует правок кода.
4. **Шрифты.** Добавьте в `balancer.fonts` семейства, рисующие письменность (или полагайтесь на
   `balancer.allow_any_font` / `BALANCER_ALLOW_ANY_FONT` для harvested-строк из реальных PDF);
   шрифты, не способные нарисовать большую часть требуемых строк, отсеиваются до старта прогона.

Рабочие примеры смеси: `config.ka.yaml` (`lang: {ka: 0.7, en: 0.3}`, грузинские слова из вики-файла,
английский через установленный Faker `en_US`) и `config.sr.yaml` (доли кириллицы/латиницы через
псевдоключи, `data/words/sr_lat_words.txt` + `sr_cyr_words.txt` с весами, вики-список -- fallback
без метки). Объединение нескольких языков в один датасет -- это сборка одного конфига с несколькими
языковыми ключами над одним алфавит-файлом. **Не реализовано (развитие):** смешанные строки --
латинская вставка внутри одной грузинской/сербской строки остаётся моноязычной по замыслу (харвест
даёт такие строки естественно); сделать квоты и бины длины awareness к смешению письменностей
внутри строки -- отдельная задача.

---

## 17. Two Modes: Harvest vs Generate

The balancer ingests lines through two distinct modes. They differ in input and launch; the code path below candidate extraction is shared.

**GENERATE (default).** Synthetic dataset. Text comes from `words_source` / Faker → DOCX → LibreOffice PDF → the same parsing path (`ocr_markup`). Here "only the text is taken, the image is drawn anew" is the norm: there is no original picture of a line, it is rendered by the generator. This mode fills quota bins according to the config's `balancer.fonts`, sizes and styles.

**HARVEST (`--harvest-only`, or a small `--n-lines` with real sources).** Input is a folder or files of real documents (PDF/DOCX). Output is the genuine crops saved as-is (lossless WebP under `crops/`) plus their own font/size/style recorded into the line features via TextStyle (`ocr_markup/backend/pdf_extract.py`, pypdfium2 — no OCR models involved). Generation never runs; the balance gate is not checked. Verified 2026-12-09 on 5 ka + 4 sr corpus PDFs: ka 1210 lines, sr 1457 lines ingested, exit 0.

### The four pipeline elements

1. **Real PDF → text layer + render.** Pages are rasterized with pypdfium2; the text layer comes from the PDF itself (TextStyle), not from OCR.
2. **(1А) Font/size/style metadata → quota cells.** Each harvested line carries its real `pdf_font`, `size`, `style`; `targets.locate` places it into a quota cell by those values. A font outside `balancer.fonts` maps to `font=None` and passes only when `allow_any_font` is on (env `BALANCER_ALLOW_ANY_FONT=1`, default off; `config.ka.yaml` enables it because real-world Georgian PDFs use Sylfaen & friends). Consequence in pure harvest: quota bins keyed by config fonts stay empty — expected, not an error.
3. **+3. Synthetic generation (Faker text and words from sites/wiki) → DOCX → LibreOffice → the same parsing path.** Same candidate features, same selector.
4. **Image degradation.** Inside the parsing stage, `ocr_markup` `backend/degrade.py` (Augraphy) renders a noisy version of the crop when contrast ≥ `min_contrast`; the degraded crop goes into the dataset, otherwise the clean one (`degraded` flag in `meta.jsonl`).

### `--plain N`

Exactly N lines "as they come": skips the feasibility mask and the quota gate (`Selector(accept_all)`), same generation code. Use it to top up a tail without rebalancing anything.

### History

"Real documents first, then synthetic top-up" exists since the balancer's birth: commit `4707ed3` «balancer phase 1 loop» (2026-09-30); phase 2 `b2307a5` the same day; `ddbb11e` / `9b63838` — targets, quotas, IPF planning.

### Example A — you only need synthetic data

```bash
# balanced generation per config (quota bins get filled):
python -m docgen.balance --config config.ka.yaml

# exactly 2000 lines, no balance requirement:
python -m docgen.balance --config config.ka.yaml --plain 2000
```

### Example B — you have real PDFs

```bash
# PowerShell (Linux: export BALANCER_ALLOW_ANY_FONT=1):
$env:BALANCER_ALLOW_ANY_FONT="1"
python -m docgen.balance --config config.ka.yaml --harvest-only \
    --source ../PaddleOCR/ka/documents --out out/harvest_check_ka
```

Expectations: crops saved as-is (`crops/**/*.webp`, lossless VP8L), real `pdf_font`/`size`/`style` in `meta.jsonl` (`phase=0` rows); lines whose font is outside the config pass thanks to `allow_any_font`; config-font quota bins remain empty. Exit code 0 — the balance gate does not apply. Where to look: `meta.jsonl` per line, `balance_report.yaml` → `rejections:` block (`quota`, `out_of_range`, `out_of_alphabet`, `filler` are candidate-level filters before selection, not errors), `harvested.txt` — the list of ingested source paths.

### Topping up the tail

Harvest returned fewer lines than you need? Add synthesis on top without touching what was collected — run with the same `--out` (state resumes) and `--plain`:

```bash
python -m docgen.balance --config config.ka.yaml --plain 500 --out out/harvest_check_ka
```