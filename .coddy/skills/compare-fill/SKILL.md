---
name: "compare-fill"
description: "Run extract -> fill -> build on a real source PDF, render both source and result to PNG, and iterate against the diff until they visually match."
---

Ported from this repo's Claude Code skill at `.claude/commands/compare-fill.md` -- read that
file too if anything here is ambiguous, it's the source of truth and has more context than
fits here. Take the PDF path and any `--out`/`--seed`/`--locale`/`--page-index` values from the
text typed after `/compare-fill`.

Closes the loop between "docgen.extract/docgen.fill claims to reproduce a real document" and
"does it actually look like it" -- extract -> fill -> build -> render the source PDF page and
the generated `.docx` to PNG side by side, then keep fixing code and re-running until they're
close.

**Read the "Already handled automatically" section below before touching any code.** The
extraction/fill/build pipeline already carries a real form's font, size, weight, color,
alignment, left-indent, fill-in-blank underlines, inter-block spacing, and page geometry
(orientation/paper size/margins) through to the `.docx` by default -- a fresh document run
through `docgen.fill` should already come out visually close on all of these without any
manual iteration. Don't re-derive any of it from scratch; if one of these looks wrong on a new
document, that's a bug in the existing mechanism (go fix it, per the loop below), not a sign
the mechanism is missing.

This is NOT a one-shot check. Run it, look at the result, find ONE concrete gap, fix the
extraction/builder code that caused it, re-run, look again. Repeat until "close enough" --
there's no numeric pass/fail threshold (a PDF's own vector text and a real renderer's own
output will never be byte-identical pixels even from identical OOXML), this is a judgment call
made by actually looking at both images.

## Procedure

1. Take the PDF path (required) and any `--out`/`--seed`/`--locale`/`--page-index` overrides
   from the text typed after `/compare-fill` (defaults: out /app/out/compare-fill, seed 42,
   locale ru_RU, page-index 0). Use these same values on every re-run in step 7.
2. Run this shell command in the working directory (the doc-generator repo root, `/app` in
   this sandbox):

   ```
   python -m docgen.samples.compare_to_source --pdf "<path>" --out "<OUT>" --seed <S> --locale <L> --page-index <N> --renderer libreoffice
   ```

   `--renderer libreoffice` (requires a `soffice` install -- already present in this sandbox,
   see `docgen/samples/render_via_libreoffice.py`) renders `generated.png` by converting
   `filled.docx` to PDF via a real headless LibreOffice and rasterizing it with pdfplumber --
   the same renderer family `original.png` already goes through, so both sides of the
   comparison aren't fighting two different rendering engines.

   This writes `template.yaml` (what docgen.extract actually saw -- read it if a
   text/structural gap is suspected, not just a style one), `filled.docx`, `original.png`,
   `generated.png`, `side_by_side.png`, `diff.png`, `side_by_side_view.png`, and
   `diff_view.png` into the output dir. `diff.png` (`docgen/samples/pixel_diff.py`) is a
   local, no-network Gaussian-**blurred** difference heatmap -- grayscale where the two
   images agree, red where they don't. `side_by_side_view.png`/`diff_view.png` are
   downscaled copies (max 1280px on the long side) of the same two images, made specifically
   for `view_image` -- **always `view_image` the `_view.png` ones, never the full-resolution
   `side_by_side.png`/`diff.png` directly.** `side_by_side.png` alone renders at roughly
   2500x3500px; every extra pixel is real token cost that gets paid again on every later
   turn once the image sits in conversation history (there is no image cache), and a sandbox
   run against a free-tier model has measurably stalled from exactly this.

   **Read `diff.png` by its blur, not by "is there red"**: `generated.png` is filled with
   randomized fake data, so a real name and a fake name are different pixels even at perfect
   layout fidelity -- an unblurred diff would show solid red across every line of text no
   matter how good the reproduction is. Blurring smears that into a soft, low-contrast,
   indistinct haze, which is the *expected*, ignorable result of different words in the same
   spot. If instead you see a sharp, well-defined red region -- something that still reads as
   a distinct shape or legible text-like structure even though it's blurred -- that's a real
   block-level gap (missing/extra/misplaced content, wrong margin) worth chasing. Rule of
   thumb: blur with no visible shape = fine; a shape you can still make out through the blur =
   a real bug.

   **Multi-page source -- the comparison is page by page**: every source page N is compared
   against generated page N (`filled.docx` starts a new page wherever the source did), with
   per-page files in `pages/` (`original_page_NNN.png`, `generated_page_NNN.png`,
   `side_by_side_page_NNN.png`, `diff_page_NNN.png`). `original.png`/`side_by_side*.png`/
   `diff*.png` at the top level are the `--page-index` pair. If the command prints
   `WARNING: page count differs`, that is the first gap to fix (content spilling onto an extra
   page, or a page missing): a page that exists on only one side is diffed against a blank page
   and shows up fully red. To look at another page, re-run with a different `--page-index`
   rather than opening full-resolution files from `pages/`.

   **Layout score**: the command also prints a 0..1 layout score per page and overall (saved as
   `layout_metrics.json`), with the mean dx/dy drift of matched blocks. Note it before and after
   every fix: a real fix raises it; if it drops, undo the change. It compares where blocks sit
   (left/top, and the right edge of right-aligned blocks), so the images still show you WHAT
   is wrong.
   To see which blocks are off: `python -m docgen.samples.layout_metric --source <pdf>
   --generated <out>/filled.pdf --details`.
3. Call the `view_image` tool on `side_by_side_view.png` (original on the left, generated on
   the right, scaled to the same width) and actually look at what it shows you -- don't assume
   from the code alone that a fix worked. **`read` cannot show you an image; it only returns
   raw bytes as text, which is useless for a PNG.** Call `view_image` on `diff_view.png` too if
   a gap is subtle. Once you've formed your judgment from both, write it down in one or two
   plain-text sentences (what differs, where) before moving on to steps 4-6, so the finding
   survives even if the images are later dropped from context. If your tool list has a
   context-compaction tool, call it at this point -- the images otherwise stay in conversation
   history and get resent in full on every subsequent turn for no benefit. If there is no such
   tool, just continue; do not stop or retry looking for one.
4. Find the single most visually significant remaining difference (page count/orientation
   first, then block presence/order, then alignment/indent, then font/size/color, then fine
   layout). Diagnose whether it's:
   - **missing structure** (something the source has that no `TemplateBlock`/`ContentBlock`
     field captures at all yet) -- check `docgen/extract/schema.py` and `docgen/content/base.py`
     for what's already modeled;
   - **extracted but not applied** (the YAML has the right data, but `docgen/builder.py` isn't
     using it, or `docgen/style.py`'s `fill_style_config` fallback is overriding it) -- check
     `template.yaml` first to tell these two apart;
   - **a preview-only artifact** -- inspect the `.docx` directly via `python-docx` to confirm
     before touching extraction code.
5. Fix the root cause in `docgen/extract/pdf_layout.py` (or `schema.py`/`content/base.py`/
   `fill/pipeline.py`/`builder.py`/`style.py` as needed) -- follow the existing pattern already
   used for every fix in "Already handled automatically" below: extract the real value once
   into the schema, propagate it through `fill_template`, apply it in `builder.py` as an
   override that falls back to `StyleSampler` when absent (never touch `docgen.generate`'s
   fully-random behavior). Use your file-edit tool directly on the named file -- don't paste
   the new file content as chat text and stop there, that is not a fix.
6. Add or update a test covering the fix (see `tests/test_extract_pdf_layout_style.py`,
   `tests/test_fill_pipeline.py`, `tests/test_style.py` for the established shape: small
   in-memory fixtures, no real PDF needed for most of these). Run `python -m pytest -q`.
   **After step 5 or 6, whether they succeeded, partially succeeded, or failed (a tool
   error, an edit that didn't apply, a test that still fails): always end the turn with a
   short plain-text message saying exactly what you changed and what the test run showed, or
   what went wrong and where.** A turn that ends on a tool result with no summary text is
   indistinguishable from a turn that silently did nothing at all -- this happened in
   practice with a smaller/free-tier model on this exact step, see "Known limitations" below.
7. Re-run step 2 (also run `python -m pytest -q tests/test_layout_metric.py`: it fails if the fix
   lowered the layout score of its regression documents), `view_image`
   `side_by_side_view.png`/`diff_view.png` again (then write the
   judgment down and compact context again if available, as in step 3), and go back to step 4. Stop when
   it's close enough, or when a remaining gap is a structural limitation worth flagging rather
   than fixing right now (see "Known limitations" below for the ones already flagged).
   Summarize what you found and fixed at the end.

## Already handled automatically (don't rediscover these)

- **Font, size, weight, color, italic** -- read per-block off the PDF's own glyphs
  (`pdf_layout.py::_line_to_block`), applied per-block in `builder.py::_style_run`.
- **Paragraph alignment** -- `_detect_alignment` infers left/center/right from a line's bbox
  vs. the page's own margins. Most body text gets no override.
- **Left-indent** -- `_detect_left_indent` catches a line indented well past the margin that
  isn't right-aligned or centered. Never set alongside `alignment`.
- **Fill-in-the-blank underlines** -- forms draw these as thin vector rects/lines, not text;
  `_collect_blank_bars` finds them and attaches each to the line above it. Rules inside a
  detected table are its own borders and are dropped (not turned into blank lines).
- **Vertical layout** -- every text block gets an exact line height (`line_pitch_pt`) and an
  exact gap (`space_before_pt`), computed from a measured model of where LibreOffice puts a
  glyph inside a line box -- no dependence on font metrics, no snapping.
- **Row fragments / wrapped paragraphs** -- a row's separate cells become one line with tab
  stops at their x; a paragraph wrapped over several lines is re-joined so fake values re-wrap.
- **Pictures and rules** -- a picture with no stored bytes becomes a same-size placeholder;
  a standalone rule is a 1pt bordered paragraph, not a line of `_` glyphs.
- **Page geometry** -- `compute_page_geometry` sets real orientation, page size, and margins.
- **Column-gap garbling** -- `_split_line_by_column_gap` splits two unrelated columns landing
  in the same y-band, except where a blank-bar already accounts for the gap.
- **Table cell paragraph spacing** -- real `space_before`/`space_after`/`line_spacing`.
- **`docgen.fill`'s base style is low-variance, not `docgen.generate`'s wide-open
  randomization**.
- **Source page breaks** -- the builder starts a new page wherever the source's `page_index`
  changes, so page N of `filled.docx` corresponds to page N of the source.
- **Side-by-side columns** -- detected per page (`_detect_column_split`, `_split_line_at_column`,
  `_assign_side_by_side_columns`) and rendered next to each other at their real x.
- **Checkboxes** -- small square rects become ☐/☒ (`_collect_checkbox_words`), a `checkbox` slot
  whose state docgen.fill re-rolls; options keep their x via tab stops.
- **Garbled text layers** -- `text_layer_is_garbled` routes the page to the vision backend
  (only a warning with `--vision-backend none`).
- **Table row heights and header weight, year ranges, fonts (DejaVu/PT/metric clones),
  margins, tab stops** -- all extracted
  and applied; see `.claude/commands/compare-fill.md` for details.
- **No decorative nested tables**.

## Known limitations (flag, don't silently re-fix from scratch)

- A compound line with several separate inline blanks merges them into ONE combined-width
  blank rather than reproducing each blank's own position -- accepted simplification.
- `pdfplumber`'s `page.find_tables()` misses a table when the source uses non-standard
  borders -- falls back to plain text + blank-bar extraction.
- Some fonts (Verdana, Tahoma) have no truly metric-compatible open-source substitute installed
  in this sandbox (Calibri is covered by Carlito).
- Text outside a FieldSlot is copied verbatim into `filled.docx`, so an unflagged real value
  (e.g. a person's name) from a real PDF survives unchanged -- don't share such output.
- `classify.py`'s `postal_code` regex can over-match the integer part of a comma-decimal RU
  money amount; a bare 9-digit number is ambiguous between `kpp` and a BIK bank routing code.
- A free/lite hosted model (confirmed with `gemini-3.1-flash-lite` over the OpenAI-compatible
  Google AI Studio endpoint) reliably completes the read-the-pipeline-output-and-judge-two-
  images half of this loop (steps 1-4, 7), but on multiple independent live runs went
  completely silent on step 5/6's actual file edit -- no edit applied, no error, no final
  message, process exit 0. A single-tool-call task (write one small file) on the same model/
  config worked fine, so this isn't the edit tool being categorically broken; it's specific to
  a longer, edit-then-verify tool-call chain. Mitigations applied so far (raised `models[].
  max_tokens` in `docker/coddy/config.yaml`, the explicit "use your edit tool, always end with
  a summary" wording added to steps 5-6 above) are unconfirmed guesses, not a verified fix --
  re-test after any of them before trusting this loop's step 5/6 unattended on a model this
  small. A stronger model (a non-"-lite" Gemini tier, or Claude/GPT-4o-class) is the safer
  choice for any run that's expected to actually change code, not just judge a comparison.
