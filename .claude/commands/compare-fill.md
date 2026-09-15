---
description: Run extract -> fill -> build on a real source PDF, render both source and result to PNG, and iterate against the diff until they visually match.
argument-hint: <path-to-pdf> [--seed S] [--locale L] [--page-index N]
---

# Compare Fill Output to Its Source

Closes the loop between "docgen.extract/docgen.fill claims to reproduce a real document" and "does it actually look like it" -- extract → fill → build → render the source PDF page and the generated `.docx` to PNG side by side, then keep fixing code and re-running until they're close.

This is NOT a one-shot check. Run it, look at the result, find ONE concrete gap, fix the extraction/builder code that caused it, re-run, look again. Repeat until "close enough" -- there's no numeric pass/fail threshold (a PDF's own vector text and mammoth+Chromium's HTML/CSS rendering will never be byte-identical pixels even from identical OOXML), this is a judgment call made by actually looking at both images.

## Steps

1. Parse `$ARGUMENTS` for the PDF path (required) and optional `--seed`, `--locale`, `--page-index`.
2. Run:
   ```bash
   python -m docgen.samples.compare_to_source --pdf "<path>" --out /tmp/compare-fill-out --seed <S or 42> --locale <L or ru_RU>
   ```
   This writes `template.yaml` (what docgen.extract actually saw -- read it if a text/structural gap is suspected, not just a style one), `filled.docx`, `original.png`, `generated.png`, and `side_by_side.png` into the output dir.
3. Read `side_by_side.png` (original on the left, generated on the right, scaled to the same width) with the Read tool -- actually look at it, don't assume from the code alone that a fix worked.
4. Find the single most visually significant remaining difference (page count/orientation first, then block presence/order, then alignment/indent, then font/size/color, then fine layout). Diagnose whether it's:
   - **missing structure** (something the source has that no `TemplateBlock`/`ContentBlock` field captures at all yet) -- check `docgen/extract/schema.py` and `docgen/content/base.py` for what's already modeled;
   - **extracted but not applied** (the YAML has the right data, but `docgen/builder.py` isn't using it, or `docgen/style.py`'s `fill_style_config` fallback is overriding it) -- check `template.yaml` first to tell these two apart;
   - **a preview-only artifact** (mammoth/Chromium drops something the actual `.docx` gets right) -- read `docgen/samples/preview.py`'s module docstring for the current list of known preview gaps before chasing a phantom bug; inspect the `.docx` directly via `python-docx` to confirm before touching extraction code.
5. Fix the root cause in `docgen/extract/pdf_layout.py` (or `schema.py`/`content/base.py`/`fill/pipeline.py`/`builder.py`/`style.py` as needed) -- follow the existing pattern already used for font/color/alignment/indent/blank-bars/page-geometry: extract the real value once into the schema, propagate it through `fill_template`, apply it in `builder.py` as an override that falls back to `StyleSampler` when absent (never touch `docgen.generate`'s fully-random behavior).
6. Add or update a test covering the fix (see `tests/test_extract_pdf_layout_style.py`, `tests/test_fill_pipeline.py`, `tests/test_style.py` for the established shape: small in-memory fixtures, no real PDF needed for most of these).
7. Re-run step 2, re-read `side_by_side.png`, and go back to step 4. Stop when the user says it's close enough, or when remaining gaps are structural limitations worth flagging rather than fixing right now (say which, and why).

## Known limitations to not re-discover from scratch

- LibreOffice (`soffice`) may not work in this sandbox -- `docgen/samples/preview.py`'s mammoth+Chromium route is what `generated.png` uses instead; it has its own documented gaps (see that module's docstring) that are already patched where practical (alignment, left-indent, underline) and explicitly NOT patched where not (table width, run color, cell-level alignment).
- A compound line with multiple inline blanks (e.g. a date line `«___» ________ 20__ г.` with several separate fill-in spans) only gets its widest blank attached inline; the rest render as extra standalone blank lines below it -- a known, accepted simplification (see `docgen/extract/pdf_layout.py::_BLANK_BAR_ATTACH_TOLERANCE_PT`'s docstring), not a bug to keep rediscovering.
