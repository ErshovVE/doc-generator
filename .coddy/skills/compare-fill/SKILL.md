---
name: "compare-fill"
description: "Extract a real source PDF into a template YAML, render a filled document from it, compare against the source, and iteratively improve ONLY the template YAML until the render matches."
---

You are operating docgen as a FINISHED TOOL inside a sandbox. Your job is to make the generated
document look like the source by improving the extracted template YAML -- nothing else.

## Hard rules

- **Edit only the template YAML** (`<OUT>/template.yaml`). Never edit, create or delete anything
  under `docgen/`, `tests/`, `docker/` or any other source file -- the repository is mounted
  read-only here anyway, so such an edit will fail.
- **Do not read the code** (`docgen/**/*.py`) to find out why something looks wrong. Everything
  you need is in the run's output: the layout score, the `DIAGNOSIS` list, `layout_metric
  --details`, and the images. The template fields are described below.
- Take the PDF path and any `--out`/`--seed`/`--locale`/`--page-index` values from the text
  typed after `/compare-fill` (defaults: out /app/out/compare-fill, seed 42, locale ru_RU,
  page-index 0). Use the same seed/locale on every run so runs are comparable.

## Loop

1. **Extract once** (writes `<OUT>/template.yaml` and renders the first comparison):

   ```
   python -m docgen.samples.compare_to_source --pdf "<PDF>" --out "<OUT>" --seed <S> --locale <L> --page-index <N> --renderer libreoffice --vision-backend llm_vision
   ```

   Always with `--vision-backend llm_vision`, for a PDF and for an image (`.jpg`/`.jpeg`/`.png`)
   alike: the model builds the template of every page -- from the page's text layer (words with
   their boxes, fonts and drawn rules) when the PDF has one, from the page image when it doesn't
   (a scan, a photo, an image file). Extract once: after template.yaml
   has an edit, extraction refuses to overwrite it (the `--reextract` flag that would discard
   your edits is not for you -- keep improving the YAML instead).

2. **Read the numbers first**, from the command's output:
   - `layout score` (0..1, overall and per page) with the mean `dx`/`dy` drift of matched words.
     The document is rebuilt 1:1 with its own text, and the score compares the two PDFs' text
     layers word by word: the word sequences are aligned by text; each word's x is compared
     directly (a line at the wrong x or alignment costs all its words), its y relative to the
     word before it -- so one wrong line break costs only the words where it happens, and
     fixing it raises the score right away. A page marked "from page images" is a scan whose text layer is unusable: it
     is scored by where the ink is on the two page images (a sideways scan is turned upright
     first), so `--details` says nothing about it -- use the images;
   - the `DIAGNOSIS` list -- plain-text reasons for a low score, most important first
     (also saved in `<OUT>/diagnostics.json`);
   - for exactly which words are off:
     `python -m docgen.samples.layout_metric --source "<PDF>" --generated "<OUT>/filled.pdf" --details`
     (per page: missing words, extra words, and `break` lines -- the words placed wrong relative
     to the word before them, worst first. Fix the first break and what follows it moves along).
   Write down, in one or two sentences, the score and the top diagnosis before moving on.

3. **Then look at the images** with `read` -- only the `_view.png` files:
   `<OUT>/side_by_side_view.png` (source left, generated right) and `<OUT>/diff_view.png`.
   `read` on a PNG shows you the picture itself. Never `read` the full-resolution `side_by_side.png`/`diff.png` or files in `pages/`:
   each costs tokens again on every later turn. To look at another page, re-run step 4 with
   `--page-index <that page>`.
   The generated document has the source's own text, so red in the diff is a real difference:
   a sharp red shape (a block, a table outline, a text line) is missing, extra or misplaced
   content or a wrong margin; a thin red fringe along text is a small offset or a different font.
   Write down what you see in one or two sentences.

4. **Fix ONE gap in `<OUT>/template.yaml`, then rebuild from it** (no re-extraction):

   ```
   python -m docgen.samples.compare_to_source --pdf "<PDF>" --out "<OUT>" --seed <S> --locale <L> --page-index <N> --renderer libreoffice --template "<OUT>/template.yaml"
   ```

   Priority: page count first, then missing/extra/misordered blocks, then position
   (margins, indents, spacing), then font/size/weight, then fine layout.
   When the DIAGNOSIS gives a concrete recipe (e.g. "lower pages[0].margin_bottom_pt from 73.8
   to about 43.8pt"), apply exactly that first. **Never delete a block that is in the source**
   to make things fit -- it loses content and shifts everything below, even if the score goes
   up because a page was saved. If the DIAGNOSIS says blocks were removed, restore them.

5. **Keep or revert**: every scored run prints a `BEST:` line and keeps the best template so
   far in `<OUT>/template.best.yaml`. If the line says this run is worse, restore the best one
   with the `cp` command it prints, then try a different edit. If the YAML failed to load, undo
   that edit. Stop when the score stops improving and the images look close, or when the
   remaining gap cannot be expressed in the template (say which, and why).

6. **Finish with a short plain-text summary**: score before -> after, what you changed in the
   YAML and why, and what is still off. Always end with this summary, even if an edit failed.

## Template YAML, what you can change

Top level: `source_pdf`, `extracted_at` (leave them), `pages`, `blocks`.

`pages[]` -- one per source page: `index`, `width_pt`, `height_pt`, `orientation`
(`portrait`/`landscape`), `page_size_name` (A4, A3, A5, Letter, Legal), `margin_top_pt`,
`margin_bottom_pt`, `margin_left_pt`, `margin_right_pt`. Each page's `orientation` and
`page_size_name` are honored: a page that differs from the one before it starts its own
section (a landscape table page inside a portrait letter works). `dpi` must stay.

`blocks[]` -- in reading order; each block is rendered on page `page_index`:
- `type`: `heading`, `paragraph`, `list`, `table`, `image`; `text`; `level` (heading level).
- The document is a .docx: a flow of blocks top to bottom with NO coordinates. A block's place is
  set only by the position fields below, relative to the page margins and the block above.
  `bbox` exists only on image blocks, for the picture's size.
- position: `left_indent_pt`; `space_before_pt` (gap above the block -- blocks flow top to
  bottom, so this is how a block moves down/up); `line_pitch_pt` (exact line height); `alignment`
  (`left`/`center`/`right`); `tab_stops_pt`, `right_tab_stop_pt` (a `\t` in `text` jumps to
  the next stop); `column` 0/1 + `column_x0_pt` for side-by-side columns.
- font: `font_name`, `font_size_pt`, `bold`, `italic`, `color_rgb` [r, g, b].
- fill-in blanks: `trailing_blank_width_pt` (width of the `_____` line after the text).
- `slots` -- spans of `text` marked as fields (used by `docgen.fill`; `compare_to_source` keeps
  the source text 1:1 to score layout fidelity). If you change `text`, fix or remove the slots whose offsets it breaks.
- tables: `table_rows` (rows of cells: `text`, `row_span`, `col_span`, `is_header`, `slots`),
  `table_column_widths_pt`, `table_row_heights_pt`, `table_font_size_pt`, `table_header_bold`,
  `table_border_style` (`none`/`full`/`horizontal_only`), `table_border_width_pt`.

Typical fixes: delete junk blocks (text that is not in the source), merge or split blocks,
fix `page_index` so blocks land on the right page, correct `space_before_pt`/`left_indent_pt`
when the diagnosis reports a systematic dx/dy, fix a wrong `font_size_pt`, set a table's
column widths.

## Known limitations (report, don't work around)

- A page whose text layer is junk and that was not re-extracted with `--vision-backend
  llm_vision` has junk blocks in the template -- delete or rewrite them, or re-extract first.
- For a scanned page with a usable OCR layer the metric still compares OCR words, so expect
  some noise from OCR positions; the images are the ground truth there.
- The output has the source document's real text (1:1) -- don't share it if the source is private.
- A free/lite model may go silent in long edit-then-verify chains; keep each step small and
  always end with the step 6 summary.
