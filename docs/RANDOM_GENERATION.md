# Random Document Generation from Scratch (`docgen.generate`)

<p align="center">
  <strong>Language:</strong>
  <b>English</b> |
  <a href="ru/RANDOM_GENERATION.md">🇷🇺 Русский</a>
</p>

A source-free mode: `docgen` gathers content on its own (Wikipedia articles or Faker/Mimesis),
inserts synthetic tables and images, and builds `.docx` files with **deliberately wide styling
randomization**. The goal is a diverse corpus for training and testing document-parsing pipelines:
varied fonts, sizes, colors, alignments, page orientations, columns, headers/footers, and sections.

This is the opposite of the real-document template mode ([TEMPLATE_PIPELINE.md](TEMPLATE_PIPELINE.md)):
there the goal is to reproduce a single document's layout; here the goal is to make every document
— and even blocks inside the same document — look different.

```bash
python -m docgen.generate --config config.yaml
```

```bash
python -m docgen.generate --config config.yaml --source fake --n-documents 100 --seed 7 --parallel 4 --out out/random
```

Contents:

1. [Overview](#1-overview)
2. [Assembling a Document's Content](#2-assembling-a-documents-content)
3. [Content Sources](#3-content-sources)
4. [Tables and Images](#4-tables-and-images)
5. [Page-Count Estimation](#5-page-count-estimation)
6. [Random Styling When Building `.docx`](#6-random-styling-when-building-docx)
7. [Corpus Report (`stats_report.yaml`)](#7-corpus-report-stats_reportyaml)
8. [Reproducibility and Parallelism](#8-reproducibility-and-parallelism)
9. [`config.yaml` Reference](#9-configyaml-reference)
10. [Limitations](#10-limitations)

---

## 1. Overview

```mermaid
flowchart TD
    CFG["config.yaml<br/>+ CLI flags"] --> LC["config.load_config<br/>overlay on dataclass defaults<br/>+ validate_config"]
    LC --> TASKS["tasks: document i, seed_i = seed + i<br/>(seed: null → random)"]

    TASKS --> W{"--parallel N > 1?"}
    W -- no --> ONE["sequential"]
    W -- yes --> POOL["multiprocessing.Pool(N)"]
    ONE & POOL --> DOC

    subgraph DOC["_generate_one_document (per document)"]
        direction TB
        A["assemble_document_blocks<br/>content + tables + images<br/>up to target pages"] --> S["StyleSampler(config.style, seed_i)"]
        S --> B["builder.build_docx(blocks, sampler)<br/>every styling decision is randomized"]
        B --> SAVE["{i:04d}_{source}_seed{seed_i}.docx"]
        B --> DS["compute_document_stats<br/>(blocks + sampler decision log)"]
    end

    DS --> CS["CorpusStats.merge"]
    CS --> REP["stats_report.yaml<br/>+ config snapshot"]
    SAVE --> OUT[("out/…/*.docx")]
```

For each document, block counts by type and estimated page count are printed to stdout. For the
first document, `sampler.summarize()` is also printed with a summary of randomized decisions (fonts,
colors, margins, headers/footers, etc.).

---

## 2. Assembling a Document's Content

`docgen/generate.py::assemble_document_blocks(config, seed)`:

```mermaid
flowchart TD
    START["rng = Random(seed)<br/>target = uniform(pages_range)<br/>max_batches = clamp(3 × target, 12, 300)"] --> LOOP{"batches left and<br/>estimate < target?"}
    LOOP -- no --> DONE["return blocks, target"]
    LOOP -- yes --> FETCH["_fetch_batch: one article<br/>(batch seed = seed + batch_index)"]
    FETCH --> EACH{"for each block in batch"}
    EACH --> STOP{"estimate ≥ target?"}
    STOP -- yes --> LOOP
    STOP -- no --> IMG{"is image block?"}
    IMG -- "yes, images.enabled = false" --> EACH
    IMG -- "yes, random ≥ probability_per_page" --> EACH
    IMG -- "no / keep" --> ADD["blocks.append(block)"]
    ADD --> CP{"crossed next<br/>page boundary?"}
    CP -- no --> EACH
    CP -- yes --> T["with tables.probability_per_page:<br/>synthetic table"]
    T --> LI["with images.probability_per_page<br/>(if local_dirs set): local image"]
    LI --> CP
```

Key details:

* **Page target** is sampled once per document: `uniform(pages_range)` (floating-point).
* **Mid-batch stopping:** a single batch may span several pages (up to 60 blocks), so the estimate
  is checked before every block, not only between batches.
* **Checkpoints** are integer estimated pages (`1, 2, 3, …`). At each checkpoint, a synthetic table
  and a local image are rolled independently. If a single block crosses multiple boundaries, each
  boundary gets its own roll.
* **Batch cap** scales with target (`3 × target`, clamped to `[12, 300]`). If content runs out early,
  `WARNING: only reached X of Y targeted pages` is printed.

---

## 3. Content Sources

`content/__init__.get_content_source(name)` → callable returning `list[ContentBlock]`.

| | `wikipedia` | `fake` |
|---|---|---|
| Module | `content/wikipedia.py::fetch_random_article` | `content/fake.py::generate_fake_article` |
| Origin | random article via Wikimedia REST (`/page/random/summary` → title, then `/page/html/<title>`) | Faker across locales from `locales` |
| Language | one per article: `random.choice(locales)` → `ru`, `en`, … | random per block (mixed-language pages) |
| Blocks | article title (`h1`), `h1–h6`, paragraphs ≥ 20 chars, `ul`/`ol` lists, images ≥ 80 px (downloaded) | `h1` (`catch_phrase`) + 5 sections: `h2`, 1–3 paragraphs, 0.35 probability of a "details/IDs" paragraph, 0.4 list, 0.5 placeholder image; closing paragraph |
| Paragraph length | real paragraph trimmed to `paragraph_sentences_range` sentences; shorter ones skipped | `nb_sentences` from `paragraph_sentences_range` |
| Skipped | infoboxes, navboxes, footnotes, quotes, TOC, **tables** (size cannot be controlled by config) | — |
| Failure | after retries (respecting `Retry-After`), falls back to `fake` for that batch (one warning per process) | — |

Each block sets `ContentBlock.language`, which drives the per-language breakdown in corpus stats.

---

## 4. Tables and Images

**Tables** (`content/synthetic_table.py::generate_synthetic_table`) are independent of the text source:

```
table locale = random.choice(locales)
n_cols       = randint(cols_range);  n_rows = randint(rows_range)
columns      = random sample of kinds from content/kinds.py::column_kinds
               (Name, Company, Date, Amount, City, Address, Phone, IBAN, INN, OGRN, KPP,
                SNILS, VIN, Card Number, Passport, …)
row 0        = kind headers (is_header)
rows 1..n    = Faker/Mimesis generator values
```

The same generators power slot filling in `docgen.fill`, so a date or tax ID looks identical across
modes. This enriches pages with structured numeric fields that rarely appear in plain prose.

**Images** arrive via two paths:

1. **From the content source** (Wikipedia image or Faker placeholder). Kept with probability
   `images.probability_per_page`; all dropped when `enabled: false`.
2. **From `images.local_dirs`**. Directories are scanned recursively; images are inserted at page
   checkpoints with the same probability in addition to source images.

During `.docx` assembly, the builder rolls `style.image.insertion_probability` and picks width
(`width_cm_range`) and alignment (`alignment_weights`).

---

## 5. Page-Count Estimation

`docgen/estimate.py::estimate_pages` is a fast render-free heuristic:

```
pages = words in paragraphs & headings / 500
      + table rows / 25
      + images × 0.15
      + headings × 0.05
```

Constants assume 9–13 pt body text, 1.0–1.5 line spacing, and default margins. Actual rendered pages
can differ noticeably under landscape orientation, multi-column layouts, or large font sizes. For
exact page counts, convert via `python -m docgen.convert` and inspect the PDF.

---

## 6. Random Styling When Building `.docx`

`StyleSampler` holds a single seeded RNG per document. Every decision is recorded in `sampler.log`,
which feeds `summarize()` and corpus stats. The builder is the same `builder.build_docx` used in
template mode, but because random blocks carry no extracted style overrides, **every** axis is
sampled.

```
build_docx
├─ section 1: _configure_section_page
│    ├─ page_size          ← page_size_weights            (A4 / Letter)
│    ├─ orientation        ← landscape_probability
│    ├─ 4 margins          ← margin_cm_range (each independently; overridden by margin_*_cm_range)
│    ├─ page border        ← page_border_probability (+ style/width/color from table.border_*)
│    └─ columns            ← column_count_weights         (1 / 2 / 3)
├─ headers & footers: _configure_header_footer
│    ├─ header             ← header_probability → title | title_and_date | date
│    └─ footer             ← footer_probability → page_number | page_of_total | page_and_date (PAGE/NUMPAGES)
│       date: deterministic when seeded (2015–2024); today's date when unseeded
├─ table of contents       ← toc_probability, only if ≥ 2 headings of level ≤ 3;
│                            static list with estimated page numbers + page break
└─ per block
     ├─ heading level 1 (except first):
     │     new_section_before_heading1_probability → new section with NEW geometry & headers/footers
     │     else page_break_before_heading1_probability → page break
     ├─ heading   : named_heading_style_probability → Word "Heading N" style (outline level; look still
     │              set via direct formatting) or unstyled;
     │              font heading_font_choices / font_choices,
     │              size heading_font_size_pt_range (decreases by 2 pt per level)
     ├─ paragraph : font, body_font_size_pt_range, color (palette or fully random RGB),
     │              bold/italic/underline, alignment_weights, first_line_indent,
     │              space_before/after, line_spacing, occasional paragraph border — independent PER PARAGRAPH
     ├─ list      : bulleted or numbered (chosen by source), run style same as paragraph
     ├─ table     : named_style_probability → built-in Word style from style_names,
     │              else manual borders (border_probability, style/width/color),
     │              cell/header shading, cell padding, alignment, header_row_bold
     └─ image     : insertion_probability, width_cm_range, alignment_weights
```

---

## 7. Corpus Report (`stats_report.yaml`)

Written to `<output_dir>/stats_report.yaml` (or `--stats-report`). Lets you verify corpus balance
**before training** instead of discovering 90 % Arial or a 10:1 language skew afterward.

| Section | Contents |
|---|---|
| `config` | verbatim snapshot of the YAML config used |
| `summary` | documents, estimated pages (total/mean/min/max), tables, table rows, images, words, characters, standalone numbers |
| `by_language` | same metrics broken down by `ContentBlock.language` |
| `by_font`, `by_font_size_pt` | run counts per font and font size |
| `text_style` | bold / italic / underline shares across runs |
| `layout` | documents with header/footer/border/TOC, sections per document, breaks before h1, columns, orientation by section **and** by estimated pages, paper size, table style (named/manual) |

Stats are computed inside each worker (`compute_document_stats`), sending only a compact
`DocumentStats` object back to the parent process.

---

## 8. Reproducibility and Parallelism

* `generation.seed` (or `--seed`) sets `seed_i = seed + i` for document `i`, controlling structure
  (page target, tables, images), Faker/Mimesis values, all `StyleSampler` rolls, and header/footer
  dates. With `--source fake`, the same seed reproduces identical documents.
* **With `wikipedia`, full reproducibility is not possible** because `/random` is server-chosen.
* `seed: null` makes every run non-deterministic.
* `--parallel N` uses `multiprocessing.Pool` with a top-level worker function (Windows `spawn`-safe).
  Each document has its own isolated `StyleSampler`.

---

## 9. `config.yaml` Reference

Keys overlay dataclass defaults (`docgen/config.py`, `docgen/style.py`). Omitted keys take defaults;
**unknown keys raise an error**. `validate_config` enforces:
- `*probability*` in `[0, 1]`;
- `*_range` is a `[min, max]` pair of non-negative numbers with `min ≤ max` (or `null` where optional);
- `*_weights` is a non-empty mapping of non-negative weights with positive sum.

### `generation`

| Key | Default | Meaning |
|---|---|---|
| `n_documents` | `10` | number of documents (`--n-documents`) |
| `pages_range` | `[1, 10]` | target estimated pages per document |
| `content_source` | `wikipedia` | `wikipedia` \| `fake` (`--source`) |
| `locales` | `[ru_RU, en_US]` | languages: per block (`fake`), per article (`wikipedia`), per table |
| `output_dir` | `out` | output directory (`--out`) |
| `seed` | `null` | base seed (`--seed`) |
| `paragraph_sentences_range` | `[3, 7]` | sentences per paragraph |

### `modules`

| Key | Default | Meaning |
|---|---|---|
| `tables.enabled` | `true` | insert synthetic tables |
| `tables.probability_per_page` | `0.35` | probability of a table at each estimated page boundary |
| `tables.rows_range` / `cols_range` | `[3, 12]` / `[2, 5]` | table dimensions (excluding header row) |
| `images.enabled` | `true` | `false` drops all images |
| `images.probability_per_page` | `0.25` | probability to keep a source image and to insert a local image at a page boundary |
| `images.local_dirs` | `[]` | local image directories (scanned recursively) |

### `style.paragraph`

| Key | Meaning |
|---|---|
| `font_choices`, `heading_font_choices` | body and heading font pools (headings default to `font_choices`) |
| `body_font_size_pt_range`, `heading_font_size_pt_range`, `font_size_step_pt` | font size ranges and sampling step (default `1.0` pt) |
| `color_palette`, `random_color_probability` | text colors and probability of fully random RGB |
| `bold_probability`, `italic_probability`, `underline_probability` | per-run text emphasis |
| `alignment_weights` | `LEFT` / `JUSTIFY` / `CENTER` |
| `first_line_indent_cm_range`, `space_before_pt_range`, `space_after_pt_range`, `line_spacing_range` | paragraph indents and spacing |
| `border_probability` | paragraph border |
| `named_heading_style_probability` | probability of assigning Word "Heading N" style (optional) |

### `style.table`

| Key | Meaning |
|---|---|
| `named_style_probability`, `style_names` | probability and list of built-in Word table styles |
| `border_probability`, `border_style_choices`, `border_width_pt_range`, `border_color_palette`, `random_border_color_probability` | manual borders (when not using a named style) |
| `cell_shading_probability`, `cell_shading_palette`, `header_row_shading_probability`, `header_row_bold` | shading and header formatting |
| `cell_padding_cm_range`, `cell_alignment_weights` | cell padding and horizontal alignment weights |

### `style.page`

| Key | Meaning |
|---|---|
| `landscape_probability`, `page_size_weights` | orientation and paper size (per section) |
| `margin_cm_range` | margins; optional `margin_{top,bottom,left,right}_cm_range` override individual sides |
| `header_probability`, `header_content_weights` | header |
| `footer_probability`, `footer_content_weights` | footer |
| `page_border_probability`, `column_count_weights` | page border and column count |
| `toc_probability` | table of contents |
| `new_section_before_heading1_probability`, `page_break_before_heading1_probability` | new section or page break before each `h1` after the first |

### `style.image`

| Key | Meaning |
|---|---|
| `insertion_probability` | whether to insert the image during build |
| `width_cm_range`, `alignment_weights` | image width and alignment |

---

## 10. Limitations

* Page count is a heuristic estimate, not a rendered count.
* `wikipedia` requires internet access, is not reproducible, and skips article tables.
* Table of contents is static with estimated page numbers.
* This mode produces clean `.docx` files only — no backgrounds, stamps, signatures, scan noise, or
  rotation. Rasterization and degradation happen in downstream steps (`docgen.convert` → PDF,
  `ocr_markup` `backend.degrade`).
