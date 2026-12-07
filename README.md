# docgen — Synthetic Document Generator

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/python-3.12-blue">
  <img alt="LibreOffice" src="https://img.shields.io/badge/renderer-LibreOffice-18A303">
  <img alt="Docker" src="https://img.shields.io/badge/deploy-Docker%20Compose-2496ED">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-Apache%202.0-blue.svg"></a>
</p>

<p align="center">
  <strong>Language:</strong>
  <b>English</b> |
  <a href="docs/ru/README.md">🇷🇺 Русский</a>
</p>

`docgen` builds synthetic `.docx` documents and balanced OCR text-line datasets for training and
evaluating document-parsing and text-recognition models.

## Operating Modes

`docgen` has **three distinct modes** with different goals and maturity levels:

| Mode | Entry Point | Status | API Keys? | Input → Output | Guide |
|---|---|---|---|---|---|
| **1. Balanced OCR line dataset** | `docgen.balance` | **Ready** | No | `config.yaml` (+ optional existing `dataset.tsv` / docx / PDFs) → `dataset.tsv` + lossless WebP line crops + `balance_report.html` | [docs/BALANCER.md](docs/BALANCER.md) |
| **2. Random documents from scratch** | `docgen.generate` | **Ready** | No (`--source fake`) | `config.yaml` (Wikipedia / Faker) → diverse `.docx` corpus + `stats_report.yaml` | [docs/RANDOM_GENERATION.md](docs/RANDOM_GENERATION.md) |
| **3. Template-based generation & iterative refinement (Skill)** | `docgen.extract` → `docgen.fill` / `docgen.samples` / Coddy `/compare-fill` | **Experimental** (tested on 7 built-in templates; iterative skill loop is currently unreliable) | Optional (required for scans & agent) | Built-in template or PDF/scan → `template.yaml` → N `.docx` files with the same layout and fake slot values | [docs/TEMPLATE_PIPELINE.md](docs/TEMPLATE_PIPELINE.md) |

### Mode 1 — Balanced OCR Line Dataset (`docgen.balance`) — *Ready*

Generates a line-crop dataset (`path\ttext` or `path\ttext\tw\th` for PaddleOCR `MultiScaleDataSet`)
whose distribution matches exact targets across **40 free fonts**, font sizes (`8–24 pt`), styles
(`regular/italic/bold/bold_italic`), line lengths (`1–250` chars), languages (`ru/en/none`),
numbers, punctuation, and full model-alphabet coverage. Can ingest existing datasets/PDFs and
generate only the missing deficit, plus optional full-page scan/print degradation via `ocr_markup`
(`Augraphy`).

### Mode 2 — Random Documents from Scratch (`docgen.generate`) — *Ready*

Builds a synthetic `.docx` corpus with **deliberately wide layout randomization** (fonts, sizes,
colors, margins, landscape/portrait, multi-column sections, headers/footers, TOC, synthetic tables
with Faker/Mimesis fields, images). Designed for general document-layout training and testing;
outputs `stats_report.yaml` to verify corpus balance before training.

### Mode 3 — Template-Based Generation & Iterative Skill Refinement (`docgen.extract` / `docgen.fill` / `docgen.samples` / `/compare-fill`) — *Experimental*

Generates structured `.docx` files from a template with synthetic slot values. Currently
experimental and tested on **7 built-in synthetic templates** (`docgen.samples`: `letter`,
`bank_statement`, `receipt`, `delivery_note`, `contract`, `service_act`, `rental_agreement`) as well
as a small set of real PDFs:

- **Built-in sample templates (`docgen.samples`, no PDF / no API keys):** exercises the `fill →
  build` path on the 7 hardcoded document templates above; supports `--preview` (PNG render) and
  `--local-image-dir` (logos/stamps).
- **One-shot cloning from a real PDF (`docgen.extract` → `docgen.fill` → `compare_to_source`):**
  extracts page geometry, text blocks, tables, blanks (`____`), and regex-classified field slots into
  `template.yaml`, then refills slots with fake data. Works reasonably well on clean text-layer PDFs,
  while complex tables or scans still need manual YAML cleanup.
- **Iterative refinement via Skill (`.coddy/skills/compare-fill/SKILL.md`, `docker compose run --rm agent …`) — *Work in progress / currently unreliable***:
  runs an autonomous vision-LLM agent inside a read-only Docker sandbox. On each iteration the agent
  reads the `layout score`, `DIAGNOSIS` hints, and `side_by_side_view.png` / `diff_view.png`, then
  edits **only** `template.yaml` and rebuilds until the render matches the source.
  **Current limitations:** free/lite vision models frequently stall mid-loop, misjudge visual
  offsets, or hit API rate limits; borderless tables, dense multi-column forms, and low-quality
  scans often fail to converge without human intervention. Treat this mode as an experimental R&D
  workflow rather than a turnkey pipeline.

```
source.pdf ──extract──▶ template.yaml ──fill──▶ ContentBlock[] ──build──▶ filled.docx
                              ▲                                               │
                              │      agent YAML edits             LibreOffice → PDF → PNG
                              └──── (layout score, DIAGNOSIS, ◀── compare to source
                                     side_by_side / diff)
```

## Quick Start (Docker, recommended)

The image bundles LibreOffice, required fonts, Python dependencies, and Coddy Agent.

```bash
docker compose build
```

**Mode 1 — Balanced OCR line dataset** (requires sibling `../ocr_markup` repo):

```bash
docker compose --profile balancer run --rm balancer --n-lines 20000 --parallel 4 --append-crop-size --seed 1
```

**Mode 2 — Random documents from scratch** (no API keys required):

```bash
docker compose run --rm sandbox python -m docgen.generate --config config.yaml --source fake --n-documents 20 --seed 1
```

**Mode 3 — Template-based generation & experimental agent loop:**

```bash
# Built-in template demo (no PDF or API keys required; kinds: letter, bank_statement, receipt,
# delivery_note, contract, service_act, rental_agreement)
docker compose run --rm sandbox python -m docgen.samples --kind letter --out out/samples --n-documents 5 --seed 1
```

For real PDFs, place files in `./data/` (gitignored), copy `.env.example` to `.env`, and configure
API keys if using `llm_vision` or the agent (see [Environment Variables](#environment-variables) and
[docker/README.md](docker/README.md)):

```bash
# Single-pass pipeline (extract -> fill -> build -> compare), no agent
docker compose run --rm sandbox run_compare_fill.sh /app/data/form.pdf

# Experimental iterative agent loop (Coddy /compare-fill skill, edits template.yaml only)
docker compose run --rm agent run_compare_fill_coddy.sh /app/data/form.pdf
```

Results are written to `./out/` on the host.

## Local Installation

Requires Python 3.12 and LibreOffice (for `--renderer libreoffice` and `docgen.convert`; override the
binary path with `SOFFICE_PATH`).

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt   # Linux/macOS: .venv/bin/pip
```

`requirements-dev.txt` includes `requirements.txt`, `pytest`, `pdfminer.six`, and optional
`mammoth` + `playwright` (only needed for HTML preview via `--preview` / `--renderer mammoth`).

Running `docgen.balance` locally also requires LibreOffice Writer, the fonts listed in
`balancer.fonts`, and the sibling `ocr_markup` repository (`OCR_MARKUP_PATH`); the Docker
`balancer` profile bundles these automatically.

<!-- AUTO-GENERATED:commands -->
## Commands

| Command | Description |
|---|---|
| `python -m docgen.balance --config config.yaml --n-lines 20000 --parallel 4 --seed 1` | Balanced OCR line-dataset builder: `dataset.tsv` + crops matching target distributions across font, size, style, length, language, digits, punctuation, and alphabet coverage ([details](docs/BALANCER.md)). Flags: `--source` (repeatable), `--n-lines`, `--out`, `--parallel N`, `--seed`, `--append-crop-size` (`path\ttext\tw\th`), `--dry-run`, `--report-only`, `--no-snapshot`. Pre-crop page degradation via `balancer.degrade` (`ocr_markup/backend/degrade.py`) |
| `docker compose --profile balancer run --rm balancer --n-lines 20000 --parallel 4` | Sandboxed balancer: mounts `../ocr_markup` read-only, writes results to `./out/balance` |
| `python -m docgen.generate --config config.yaml` | Generate random documents from scratch ([details](docs/RANDOM_GENERATION.md)). Overrides: `--seed`, `--n-documents`, `--source wikipedia\|fake`, `--out`, `--parallel N`, `--stats-report` |
| `python -m docgen.samples --kind letter --out out --n-documents 3 --seed 1` | Built-in samples: `letter`, `bank_statement`, `receipt`, `delivery_note`, `contract`, `service_act`, `rental_agreement`. `--preview` renders PNGs; `--local-image-dir` injects real images |
| `python -m docgen.convert --input out --output out_pdf` | Convert `.docx` → PDF via LibreOffice |
| `python -m backend.degrade --input out_pdf --out out_pages --page-share 1` (in `ocr_markup`) | Render PDF pages with print/scan degradation (Augraphy) to lossless WebP + `pages.jsonl` |
| `python -m docgen.extract --input form.pdf --output templates/form.yaml` | Extract a template from a PDF or image ([details](docs/TEMPLATE_PIPELINE.md)). Flags: `--vision-backend none\|llm_vision\|dots_ocr\|paddleocr_vl`, `--screenshot` (repeatable), `--dpi 200`, `--save-renders`, `--max-refine-iterations 1`, `--refine-log` |
| `python -m docgen.fill --template templates/form.yaml --out out --n-documents 5 --seed 1 --locale ru_RU` | Generate N `.docx` files from a template. `--local-image-dir` (repeatable) injects real images |
| `python -m docgen.samples.compare_to_source --pdf form.pdf --out out/compare --renderer libreoffice` | Single comparison step: extract (or `--template`) → fill → build → render → layout score → DIAGNOSIS. Flags: `--renderer libreoffice\|mammoth`, `--seed 42`, `--locale ru_RU`, `--page-index 0`, `--vision-backend`, `--template`, `--reextract`, `--judge` (paid LLM call) |
| `python -m docgen.samples.layout_metric --source form.pdf --generated out/compare/filled.pdf --details` | Per-page layout blocks for both sides (`kind/x0/top/x1/text`) |
| `python -m docgen.samples.layout_metric --corpus data/ --out out/layout --baseline data/baseline.json` | Layout regression check over a folder of PDFs (fails if score drops by more than `--tolerance`, default `0.02`; `--update-baseline` refreshes baseline) |
| `docker compose run --rm agent run_compare_fill_coddy.sh <pdf> [out] [seed] [locale]` | Experimental Coddy `/compare-fill` agent loop (repo mounted read-only; writes only to `out/`) |
| `docker compose run --rm sandbox run_compare_fill.sh <pdf> [out] [seed] [locale] [vision-backend]` | Single-pass `compare_to_source` in Docker sandbox |
| `docker compose --profile g4f up -d g4f` | Optional local OpenAI-compatible gpt4free server on `127.0.0.1:1337` |
| `python -m pytest -q` | Run test suite |
<!-- /AUTO-GENERATED:commands -->

<!-- AUTO-GENERATED:env -->
## Environment Variables

Set values in `.env` (see [`.env.example`](.env.example)) next to `docker-compose.yml` (`.env` is
gitignored). All variables except `SOFFICE_PATH` and `OCR_MARKUP_PATH` are only needed for
`--vision-backend llm_vision`, `--judge`, and the experimental agent loop. Modes 1–2, built-in
samples, and plain PDF text-layer extraction work without API keys.

| Variable | Required | Description |
|---|---|---|
| `LLM_PROVIDER` | no | `anthropic` (default), `openai` (any OpenAI-compatible API), or `g4f` |
| `LLM_MODEL` | no | Model override for any provider (checked before provider-specific `*_MODEL`) |
| `ANTHROPIC_API_KEY` | for `anthropic` | Anthropic API key |
| `ANTHROPIC_BASE_URL` | no | Custom endpoint or proxy |
| `ANTHROPIC_MODEL` | no | Defaults to `claude-sonnet-5` |
| `OPENAI_API_KEY` | for `openai` / agent | OpenAI-compatible API key |
| `OPENAI_BASE_URL` | no | e.g. `https://api.groq.com/openai/v1` |
| `OPENAI_MODEL` | no / yes for agent | Defaults to `gpt-4o`. **Coddy uses the same model; it must support vision** |
| `LLM_REASONING_EFFORT` | no | Passed as `reasoning_effort` (e.g. `none`), `openai` only |
| `LLM_MAX_TOKENS` | no | Output token budget per LLM call (defaults: `4096` for `llm_vision`, `16384` for text-layer `LLMTextBackend`) |
| `G4F_MODEL`, `G4F_PROVIDER`, `G4F_API_KEY`, `G4F_BASE_URL`, `G4F_PROXY` | no | `g4f` provider settings. Requests go to third-party sites — never send confidential documents |
| `SOFFICE_PATH` | no | Path to `soffice` (set to `/usr/bin/soffice` in Docker; auto-detected locally) |
| `OCR_MARKUP_PATH` | for balancer | Path to `ocr_markup` (`backend/pdf_extract.py`, plus `backend/degrade.py` when `balancer.degrade.page_share > 0`); overrides `balancer.ocr_markup_path`. Set to `/ocr_markup` in Docker `balancer` |
<!-- /AUTO-GENERATED:env -->

## Repository Structure

```
docgen/
  balance/    Mode 1: OCR line-dataset balancer (targets, feasibility, PDF harvesting, phase 2)
  generate.py Mode 2: corpus generation from scratch via config.yaml
  content/    content sources (wikipedia, fake), field generator registry kinds.py
  samples/    Mode 3: built-in templates + compare_to_source, layout_metric, diagnostics
  extract/    Mode 3: PDF/image → TemplateDocument (pdf_layout, classify, llm_vision, schema)
  fill/       Mode 3: TemplateDocument → ContentBlock[] with synthetic slot values
  builder.py  ContentBlock[] → python-docx Document
  style.py    StyleSampler: random styles (generate) / low-variance fallback (fill)
  convert.py  docx → pdf via LibreOffice
data/fonts/   free fonts bundled for the balancer (see data/fonts/licenses/)
docker/       sandbox & balancer images, entrypoint scripts, Coddy config
.coddy/skills/compare-fill/SKILL.md   experimental agent skill (edits template.yaml only)
docs/         English guides (BALANCER.md, RANDOM_GENERATION.md, TEMPLATE_PIPELINE.md, CODEMAPS/)
docs/ru/      Russian guides (README.md, BALANCER.md, RANDOM_GENERATION.md, TEMPLATE_PIPELINE.md)
tests/        pytest suite
```

Codebase maps are available in [docs/CODEMAPS/](docs/CODEMAPS/).

## Development

* **Tests:** `python -m pytest -q`. Most tests use small in-memory fixtures and do not require real
  PDFs. LibreOffice contract tests are skipped when `soffice` is unavailable. If `ANTHROPIC_API_KEY`
  is set in the environment, one test in `tests/test_extract_llm_vision.py` makes a **live paid**
  API call.
* **Layout regression:** after changes to `extract/`, `fill/`, `builder.py`, or `style.py`, run
  `python -m pytest -q tests/test_layout_metric.py` (and `layout_metric --corpus … --baseline …` if
  you have a local PDF regression set).
* **Commits:** conventional commits (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `chore:`, `build:`).
* **Privacy:** `data/`, `out/`, `templates/`, `*.docx`, and `.env` are gitignored. In Mode 3, static
  text outside template slots is copied verbatim, so review `template.yaml` before sharing outputs
  built from a real document.

## Troubleshooting

| Symptom | Cause & Fix |
|---|---|
| `ValueError: unknown config key …` / `invalid config` | Unknown or invalid key in `config.yaml`; check the [config reference](docs/RANDOM_GENERATION.md#9-configyaml-reference) |
| `WARNING: only reached X of Y targeted pages` | Content source exhausted before reaching target; lower `pages_range` or use `--source fake` |
| `WARNING: page count differs` | Content overflowed the page; apply the overflow recipe in DIAGNOSIS (`margin_bottom_pt` / `space_before_pt`) |
| `ERROR: … template.yaml has edits` | Template was already edited; re-run with `--template <out>/template.yaml` or reset with `--reextract` |
| `page N: the source text layer is unreadable` / `is a scan` | Re-run extraction with `--vision-backend llm_vision` |
| `--renderer libreoffice requires LibreOffice` | Install LibreOffice or set `SOFFICE_PATH` |
| `source file could not be loaded` / `LibreOffice conversion did not produce a usable PDF` | Install `libreoffice-writer` or run via Docker |
| `ocr_markup not found at …` (balancer) | Set `OCR_MARKUP_PATH` or `balancer.ocr_markup_path` |
| `STOP - phase 2 yield below 50 % …` (balancer) | Inspect failing bins in the message; see [docs/BALANCER.md](docs/BALANCER.md#12-risks-and-open-questions) |
| Agent exits 0 with no edits | Model is too weak for multi-step YAML refinement; switch to a stronger model ([docker/README.md](docker/README.md)) |
| HTTP 429 / daily free-tier quota | Adjust pacing in `docker/coddy/config.yaml` or switch `OPENAI_MODEL` |

## License & Fonts

* Code is licensed under the [Apache License 2.0](LICENSE).
* Bundled fonts in [`data/fonts/`](data/fonts/) are third-party works distributed under their own
  licenses (SIL OFL, Apache 2.0, CC BY, freeware) — see [`data/fonts/licenses/`](data/fonts/licenses/).
