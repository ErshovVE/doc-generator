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

`docgen` generates synthetic `.docx` files that look like real documents (forms, invoices, contracts, certificates) populated with fake data. It is designed for building training and evaluation corpora for document parsing and OCR.

Three generation modes are supported:

| Mode | Input | Output |
|---|---|---|
| **From a real document** (primary) | PDF or scan/photo | `template.yaml` → any number of `.docx` files with the same layout and new fake data |
| **Built-in samples** | sample name | `.docx` letter, bank statement, receipt, delivery note, contract, service act, rental agreement |
| **From scratch** | `config.yaml` | corpus with random content (Wikipedia / Faker) and randomized styling |

Detailed documentation (currently in Russian):

* **[docs/TEMPLATE_PIPELINE.md](docs/TEMPLATE_PIPELINE.md)** — how a source document becomes a template, how an agent iteratively refines the template to match the source, and how a corpus is generated from it.
* **[docs/RANDOM_GENERATION.md](docs/RANDOM_GENERATION.md)** — generating random documents from scratch: content assembly, tables and images, randomized styling, corpus report, and `config.yaml` reference.
* **[docs/BALANCER.md](docs/BALANCER.md)** — balanced OCR line-dataset generator (`docgen.balance`).

```
source.pdf ──extract──▶ template.yaml ──fill──▶ ContentBlock[] ──build──▶ filled.docx
                              ▲                                               │
                              │      YAML edits by agent          LibreOffice → PDF → PNG
                              └──── (layout score, DIAGNOSIS, ◀── comparison with source
                                     side_by_side / diff)
```

## Quick Start (Docker, recommended)

The image ships with LibreOffice, required fonts, Python dependencies, and Coddy Agent.

```bash
docker compose build
```

Place source PDFs in `./data/` (ignored by git so real documents are never committed), copy `.env.example` to `.env`, and fill in the keys you need (see [Environment variables](#environment-variables)).

**Agent loop:** the model extracts a template and iteratively edits only `template.yaml`:

```bash
docker compose run --rm agent run_compare_fill_coddy.sh /app/data/form.pdf
```

**Single pipeline pass** (extract → fill → build → compare), without an agent:

```bash
docker compose run --rm sandbox run_compare_fill.sh /app/data/form.pdf
```

Outputs are written to `./out/` on the host. See [docker/README.md](docker/README.md) for services, models, and free-tier rate limits.

**Random documents from scratch** (no source document, no API keys required):

```bash
docker compose run --rm sandbox python -m docgen.generate --config config.yaml --source fake --n-documents 20 --seed 1
```

Using `--source wikipedia` (default in `config.yaml`) requires internet access. Generated documents and `stats_report.yaml` (breakdown by fonts, languages, and styling) are saved to `./out/`.

## Local Installation

Requires Python 3.12 and LibreOffice (for `--renderer libreoffice` and `docgen.convert`; override the binary path with `SOFFICE_PATH`).

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt   # Linux/macOS: .venv/bin/pip install -r requirements-dev.txt
```

`requirements-dev.txt` includes `requirements.txt`, `pytest`, `pdfminer.six`, and optional `mammoth` + `playwright` (only needed for HTML preview via `--preview` / `--renderer mammoth`).

Running the OCR line balancer (`docgen.balance`) locally additionally requires LibreOffice Writer, the Liberation, Carlito, and PT Serif fonts (see `balancer.fonts`), and the sibling [`ocr_markup`](https://github.com/ErshovVE/ocr_markup) repository; all of these are preinstalled in the Docker image.

<!-- AUTO-GENERATED:commands -->
## Commands

| Command | Purpose |
|---|---|
| `python -m docgen.extract --input form.pdf --output templates/form.yaml` | Extract a template from a PDF or image. Flags: `--vision-backend none\|llm_vision\|dots_ocr\|paddleocr_vl`, `--screenshot` (repeatable), `--dpi 200`, `--save-renders`, `--max-refine-iterations 1`, `--refine-log` |
| `python -m docgen.fill --template templates/form.yaml --out out --n-documents 5 --seed 1 --locale ru_RU` | Generate N `.docx` files from a template. `--local-image-dir` (repeatable) injects real images |
| `python -m docgen.samples.compare_to_source --pdf form.pdf --out out/compare --renderer libreoffice` | Single loop step: extract (or `--template`) → fill → build → render → score → DIAGNOSIS. Flags: `--seed 42`, `--locale ru_RU`, `--page-index 0`, `--vision-backend`, `--template`, `--reextract`, `--judge` (paid LLM call) |
| `python -m docgen.samples.layout_metric --source form.pdf --generated out/compare/filled.pdf --details` | Per-page block dump for both sides (`kind`/`x0`/`top`/`x1`/`text`) |
| `python -m docgen.samples.layout_metric --corpus data/ --out out/layout --baseline data/baseline.json` | Layout regression check over a folder of PDFs (fails if score drops by more than `--tolerance`, default `0.02`; `--update-baseline` updates the baseline) |
| `python -m docgen.samples --kind letter --out out --n-documents 3 --seed 1` | Built-in samples: `letter`, `bank_statement`, `receipt`, `delivery_note`, `contract`, `service_act`, `rental_agreement`. `--preview` renders PNGs; `--local-image-dir` injects real images |
| `python -m docgen.generate --config config.yaml` | Generate from scratch ([details](docs/RANDOM_GENERATION.md)). Overrides: `--seed`, `--n-documents`, `--source wikipedia\|fake`, `--out`, `--parallel N`, `--stats-report` |
| `python -m docgen.convert --input out --output out_pdf` | Convert `.docx` → PDF via LibreOffice |
| `python -m backend.degrade --input out_pdf --out out_pages --page-share 1` (in `ocr_markup`) | Render PDF pages with print/scan degradation (Augraphy) to lossless WebP + `pages.jsonl` |
| `python -m docgen.balance --config config.yaml --n-lines 20000 --parallel 4 --seed 1` | OCR line-dataset balancer: produces `dataset.tsv` (`path\ttext`) + crops with target distributions across font, size, style, length, language, digits, punctuation, and alphabet characters ([details](docs/BALANCER.md)). Flags: `--source` (existing docx/PDF, repeatable), `--n-lines`, `--out`, `--parallel N`, `--seed`, `--append-crop-size` (`path\ttext\tw\th`), `--dry-run`, `--report-only`, `--no-snapshot`. Page degradation before cropping: `balancer.degrade` (`ocr_markup`'s `backend/degrade.py`) |
| `docker compose --profile balancer run --rm balancer --n-lines 20000 --parallel 4` | Run the balancer in Docker: mounts `../ocr_markup` read-only and writes output to `./out/balance` |
| `python -m pytest -q` | Run tests |
| `docker compose run --rm agent run_compare_fill_coddy.sh <pdf> [out] [seed] [locale]` | Coddy `/compare-fill` agent loop (repo mounted read-only; writes only to `out/`) |
| `docker compose run --rm sandbox run_compare_fill.sh <pdf> [out] [seed] [locale] [vision-backend]` | Single `compare_to_source` run in sandbox |
| `docker compose --profile g4f up -d g4f` | Optional local OpenAI-compatible `gpt4free` server on `127.0.0.1:1337` |
<!-- /AUTO-GENERATED:commands -->

<!-- AUTO-GENERATED:env -->
## Environment Variables

Copy `.env.example` to `.env` next to `docker-compose.yml` (`.env` is gitignored). All variables except `SOFFICE_PATH` and `OCR_MARKUP_PATH` are only needed for `--vision-backend llm_vision`, `--judge`, and the agent loop. Standard PDF extraction (with a text layer) and `--source fake` work without API keys.

| Variable | Required | Description |
|---|---|---|
| `LLM_PROVIDER` | no | `anthropic` (default), `openai` (any OpenAI-compatible API), or `g4f` |
| `LLM_MODEL` | no | Model override for any provider (checked before provider-specific `*_MODEL`) |
| `ANTHROPIC_API_KEY` | for `anthropic` | Anthropic API key |
| `ANTHROPIC_BASE_URL` | no | Custom endpoint or proxy |
| `ANTHROPIC_MODEL` | no | Default: `claude-sonnet-5` |
| `OPENAI_API_KEY` | for `openai` / agent | OpenAI-compatible API key |
| `OPENAI_BASE_URL` | no | e.g. `https://api.groq.com/openai/v1` |
| `OPENAI_MODEL` | no / yes for agent | Default: `gpt-4o`. **Coddy uses the same model; it must support vision inputs** |
| `LLM_REASONING_EFFORT` | no | Passed as `reasoning_effort` (e.g. `none`), `openai` only |
| `LLM_MAX_TOKENS` | no | Output token budget per `llm_vision` call, default `4096` |
| `G4F_MODEL`, `G4F_PROVIDER`, `G4F_API_KEY`, `G4F_BASE_URL`, `G4F_PROXY` | no | `g4f` provider settings. Requests go to third-party sites — never send confidential documents |
| `SOFFICE_PATH` | no | Path to `soffice`. Set to `/usr/bin/soffice` in Docker; auto-detected locally |
| `OCR_MARKUP_PATH` | for balancer | Path to the `ocr_markup` repo (needs `backend/pdf_extract.py`, and `backend/degrade.py` when `balancer.degrade.page_share > 0`); overrides `balancer.ocr_markup_path`. Set to `/ocr_markup` in the `balancer` service |
<!-- /AUTO-GENERATED:env -->

## Repository Layout

```
docgen/
  extract/    PDF/image → TemplateDocument (pdf_layout, classify, llm_vision, schema)
  fill/       TemplateDocument → ContentBlock[] with fake values in slots
  builder.py  ContentBlock[] → python-docx Document
  style.py    StyleSampler: randomized styles (generate) / fixed fallback (fill)
  content/    content sources (wikipedia, fake), field generator registry (kinds.py)
  samples/    compare_to_source, layout_metric, diagnostics, overflow, built-in samples
  balance/    OCR line-dataset balancer (per-axis targets, PDF line selection, phase-2 targeted lines)
  generate.py from-scratch generation via config.yaml
  convert.py  docx → pdf via LibreOffice
docker/       sandbox image, runner scripts, Coddy config
data/fonts/   bundled fonts for the dataset balancer (licenses in data/fonts/licenses/)
.coddy/skills/compare-fill/SKILL.md   agent instructions (edits YAML only)
.claude/commands/compare-fill.md      developer workflow (edits docgen code)
docs/         TEMPLATE_PIPELINE.md, RANDOM_GENERATION.md, BALANCER.md, CODEMAPS/, ru/
tests/        pytest suite
```

Code maps for quick navigation live in [docs/CODEMAPS/](docs/CODEMAPS/).

## Development

* **Tests:** `python -m pytest -q`. Most tests use small in-memory fixtures and do not need real PDFs. Contract `docx → pdf` tests are skipped if LibreOffice is absent. If `ANTHROPIC_API_KEY` is set in the environment, one test in `tests/test_extract_llm_vision.py` makes a **real paid** API call.
* **Layout regression:** after changes in `extract/`, `fill/`, `builder.py`, or `style.py`, run `python -m pytest -q tests/test_layout_metric.py`. If you have a local folder of real PDFs, also run `layout_metric --corpus … --baseline …`.
* **Commits:** Conventional Commits (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `chore:`, `build:`).
* **Privacy:** `data/`, `out/`, `templates/`, `*.docx`, and `.env` are gitignored. Static text outside slots is copied verbatim into generated documents, so review `template.yaml` before sharing outputs derived from real documents.

## Troubleshooting

| Symptom | Cause & Fix |
|---|---|
| `ValueError: unknown config key …` / `invalid config` | `config.yaml` contains an unknown key or invalid value. Check [docs/RANDOM_GENERATION.md](docs/RANDOM_GENERATION.md#9-справочник-configyaml) |
| `WARNING: only reached X of Y targeted pages` | Content source ran out before reaching the target page count. Lower `pages_range` or switch to `--source fake` |
| `WARNING: page count differs` | Content overflowed onto an extra page. Apply the overflow suggestion from `DIAGNOSIS` (`margin_bottom_pt` or `space_before_pt`) |
| `ERROR: … template.yaml has edits` | Template was already edited. Re-run with `--template <out>/template.yaml` or reset with `--reextract` |
| `page N: the source text layer is unreadable` / `is a scan` | Re-run extraction with `--vision-backend llm_vision` |
| `--renderer libreoffice requires LibreOffice` | Install LibreOffice or set `SOFFICE_PATH` |
| `source file could not be loaded` / `LibreOffice conversion did not produce a usable PDF` | LibreOffice Writer (`libreoffice-writer`) is missing. Install it or run in Docker |
| `ocr_markup not found at …` (balancer) | Set `OCR_MARKUP_PATH` or `balancer.ocr_markup_path` to your `ocr_markup` checkout |
| `STOP - phase 2 yield below 50 % …` (balancer) | Check the failing bins reported in the message and [docs/BALANCER.md](docs/BALANCER.md#12-риски-и-открытые-вопросы) |
| Agent exits with code 0 without edits | Weak/lite models may stall on long edit chains; use a stronger vision-capable model (see [docker/README.md](docker/README.md)) |
| HTTP 429 or daily quota limit | Adjust pacing in `docker/coddy/config.yaml` or switch `OPENAI_MODEL` |

## License & Fonts

* Code is licensed under the [Apache License 2.0](LICENSE).
* Fonts bundled in `data/fonts/` for the OCR dataset balancer are third-party assets distributed under their respective licenses — see [`data/fonts/licenses/`](data/fonts/licenses/) for full license texts and attributions.
