---
description: Generate a sample document via docgen.samples/docgen.fill and optionally preview it as a PNG.
argument-hint: <kind> [--n N] [--seed S] [--preview] [--local-image-dir DIR]
---

# Generate Sample Document

Generate one or more synthetic `.docx` documents from a built-in sample template, through the real `docgen.fill` pipeline (no PDF/YAML needed) -- for demoing or visually QA-ing changes to `docgen.fill`/`docgen.builder`.

## Usage

```bash
python -m docgen.samples --kind <kind> --out out/ --n-documents <N> --seed <S> [--preview] [--local-image-dir DIR]
```

`<kind>` is one of (see `docgen/samples/templates.py::SAMPLE_KINDS` for the current list):

| kind | table border style demoed | what it exercises |
|---|---|---|
| `letter` | n/a (no table) | a letterhead image block (see below) + plain paragraphs with inline FieldSlots (date/tax_id/reg_number/amount/phone/email/postal_code) |
| `bank_statement` | `full` | a data table with dates/amounts and a reg_number embedded in prose |
| `receipt` | `none` | a borderless itemized table |
| `delivery_note` | `horizontal_only` | a 6-column goods table, VAT text |
| `contract` | `full` | headings at level 2, a two-party requisites table |
| `service_act` | `none` | services table, signature line |
| `rental_agreement` | `horizontal_only` | preamble text + a two-column party-requisites table (ФИО/паспорт/адрес/телефон/расчётный счёт/ИНН/email/подпись) |

**`letter`'s letterhead logo**: by default it's filled from the bundled placeholder (`docgen/samples/assets/logo.png`, via `DEFAULT_LOGO_DIR`) -- pass `--local-image-dir <your dir>` to use a real image instead, or `--local-image-dir ''` to opt out of any image (the block then stays a safe no-op, same as an extracted template's byte-less image block). `docgen.samples` builds with `fill_style_config()`, which sets `ImageStyleConfig.insertion_probability` to 1.0 -- so the logo renders in every generated `letter` (the 0.4 default only applies to `docgen.generate`'s `RandomStyleConfig`).

## Steps

1. Parse `$ARGUMENTS` for `<kind>` (required) and optional `--n`, `--seed`, `--preview`, `--local-image-dir` flags.
2. If `<kind>` is missing or not one of `SAMPLE_KINDS`, list the table above and stop.
3. Run:
   ```bash
   python -m docgen.samples --kind <kind> --out /tmp/gen-sample-out --n-documents <N or 1> [--seed <S>] [--preview] [--local-image-dir DIR]
   ```
   Pass `--seed` only if one was given (omitting it means a random seed). Pass `--preview` only if it was requested or the user wants to "see"/"look at" the result -- it needs `mammoth` + `playwright` and fails without them, so don't add it by default.
4. If `--preview` was requested (or the user is asking to "see"/"look at" the result), the command already wrote a `.png` next to the first `.docx` -- read it with the Read tool to actually look at it before reporting back.
   - `--preview` requires `mammoth` + `playwright` (`pip install mammoth playwright` -- `requirements-dev.txt` already lists them; browser binaries may need `playwright install chromium`, or reuse this project's dev-container Chromium via the `chromium_executable` param in `docgen/samples/preview.py::render_preview_png`). Images ARE embedded in the PNG (mammoth base64-inlines them by default) -- no extra flag needed for that part.
   - **Caveat, read before trusting the PNG for anything else**: mammoth drops most other direct/inline formatting when converting to HTML. The PNG will NOT show table width (`w:tblW`) or paragraph/cell alignment (`w:jc` -- CENTER/JUSTIFY look identical to LEFT in the preview). Headings render as `<h1>`/`<h2>` etc. only on the ~50% of runs where `named_heading_style_probability` happened to assign a real "Heading N" style (`docgen/style.py`) -- the other ~50% (a deliberately kept "manually formatted heading" look) render as plain paragraphs in the PNG even though they're still visually bigger/bolder in the actual `.docx`. To check table width/alignment, or to confirm a specific run's heading-style outcome, inspect the `.docx`'s OOXML directly (e.g. via `python-docx`), not the PNG.
5. Report the output path(s) and, if relevant, send the `.docx` (and `.png` if generated) to the user via SendUserFile.

## Adding a new document kind

Add one `_build_*() -> List[TemplateBlock]` function to `docgen/samples/templates.py` and register it in `SAMPLE_KINDS` -- nothing else needs to change (the CLI, tests, and this command all read from that registry).
