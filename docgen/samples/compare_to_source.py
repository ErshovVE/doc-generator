"""
Dev/QA tool: run extract -> fill -> build on a real source PDF, render both
the source page and the filled .docx to PNG, and lay them side by side --
one command instead of hand-stitching extract/fill/render/PIL calls every
time docgen.extract or docgen.builder changes and the output needs a fresh
look against its source.

    python -m docgen.samples.compare_to_source --pdf "form.pdf" --out out/compare --seed 42

Writes into `--out`: template.yaml (the extracted template, for inspecting
what docgen.extract actually saw), filled.docx, original.png (the source
PDF page via pdfplumber), generated.png (the filled .docx via
docgen.samples.preview), and side_by_side.png (the two stitched together at
matching width) -- read side_by_side.png (or the two PNGs separately) to
spot the next concrete gap, fix the extraction/builder code that caused it,
then re-run this same command. Iterate until close enough; there is no
automatic pass/fail here, since "close enough" for a training-data
generator is a judgment call, not a pixel-diff threshold -- two different
renderers (a PDF's own vector text vs. mammoth+Chromium's HTML/CSS) will
never produce byte-identical pixels even from identical OOXML.

With `--renderer libreoffice` it also writes filled.pdf and
layout_metrics.json -- a 0..1 layout-fidelity score per page and overall
(docgen/samples/layout_metric.py), also printed -- and the comparison is
page by page: source
page N vs generated page N (docgen.builder starts a new .docx page
wherever the source's page_index changes), each pair written to
pages/{original,generated,side_by_side,diff}_page_NNN.png; the top-level
original/side_by_side/diff PNGs are the --page-index pair, and
generated.png is every generated page stacked. A page only one side has
is diffed against a blank page, and a page-count mismatch is printed.
The mammoth renderer has no page boundaries, so there the source page is
compared against the top of the whole generated flow.

Also prints a DIAGNOSIS list and writes it to diagnostics.json
(docgen/samples/page_diagnostics.py): plain-text reasons behind a low
score -- page count mismatch, a source page that is a scan or has an
unreadable text layer, an empty or overfull generated page, a systematic
offset -- so the run's output says WHY, not just how much.

Also writes diff.png (docgen/samples/pixel_diff.py): a local, no-network
pixel-difference heatmap between original.png and generated.png, red =
differs. And side_by_side_view.png/diff_view.png: downscaled, 256-color
copies of the same two images (max 1280px on the long side) for an
agent's image-reading tool call (Coddy's `read`) to consume instead of the
full-resolution originals -- see build_agent_view_png's docstring for
why that matters for token cost. Pass `--judge` to additionally send
original/generated/diff to
the configured vision LLM (docgen/samples/llm_judge.py -- same
LLM_PROVIDER/model env vars as the llm_vision extraction backend) for a
written fidelity verdict in judge_verdict.txt; this makes a real, billed
API call, so it's opt-in, never automatic.

Requires the same extras as docgen/samples/preview.py (mammoth, playwright)
plus Pillow (already a docgen dependency via python-docx) for the default
`--renderer mammoth`, or a LibreOffice install for `--renderer
libreoffice` (see render_via_libreoffice.py) -- the latter renders
generated.png through the same PDF-rasterization path as original.png
instead of mammoth's HTML/CSS approximation, at the cost of requiring
`soffice` in the environment.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path
from typing import Dict, List, Optional

import pdfplumber
from PIL import Image

from ..builder import build_docx
from ..extract.pipeline import extract_template, write_template
from ..extract.schema import TemplateDocument
from ..fill.pipeline import (
    dominant_font,
    fill_template,
    is_landscape_page,
    load_template,
    page_geometries,
    page_margins_cm,
    page_size_name,
)
from ..style import StyleSampler, fill_style_config
from .llm_judge import judge_render_fidelity
from .pixel_diff import build_diff_png
from .preview import render_preview_png
from ..convert import convert_docx_to_pdf, find_soffice
from .layout_metric import (
    LayoutReport,
    line_break_mismatches,
    measure_image_layout_fidelity,
    measure_layout_fidelity,
    write_report,
)
from .page_diagnostics import FROM_TEMPLATE, SourcePage, classify_source_pages, diagnose, line_break_hints
from .overflow import overflow_hints_for_pdfs
from .template_runs import (
    TemplateEditedError,
    check_can_extract,
    lost_text_hints,
    missing_source_text_hints,
    record_extraction,
    removed_block_count,
    removed_block_hints,
    track_best,
)
from .render_via_libreoffice import rasterize_pdf_pages, stack_pages_png

_SOURCE_RENDER_RESOLUTION_DPI = 150
# A source with one of these suffixes is a single page image (a photo or a
# scan saved as a picture), not a PDF: extracted by the vision backend,
# compared as the image itself, scored from page images.
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")


def is_image_source(source_path: Path) -> bool:
    return source_path.suffix.lower() in IMAGE_SUFFIXES


def _load_image_page(image_path: Path) -> Image.Image:
    with Image.open(image_path) as image:
        return image.convert("RGB")


def _source_page_images(source_path: Path) -> List[Image.Image]:
    if is_image_source(source_path):
        return [_load_image_page(source_path)]
    return rasterize_pdf_pages(source_path, _SOURCE_RENDER_RESOLUTION_DPI)


def render_source_page_png(pdf_path: Path, page_index: int, out_png_path: Path, resolution: int = _SOURCE_RENDER_RESOLUTION_DPI) -> None:
    """The source PDF's own page, rendered straight from its vector content
    via pdfplumber -- the ground truth to compare docgen's reproduction
    against. An image source is its own (only) page."""
    if is_image_source(pdf_path):
        _check_page_index(pdf_path, page_index, 1)
        _load_image_page(pdf_path).save(str(out_png_path))
        return
    with pdfplumber.open(str(pdf_path)) as pdf:
        _check_page_index(pdf_path, page_index, len(pdf.pages))
        pdf.pages[page_index].to_image(resolution=resolution).save(str(out_png_path))


def _check_page_index(pdf_path: Path, page_index: int, n_pages: int) -> None:
    if not 0 <= page_index < n_pages:
        raise ValueError(f"--page-index {page_index} is out of range: {pdf_path} has {n_pages} page(s)")


_AGENT_VIEW_MAX_DIMENSION_PX = 1280


def build_agent_view_png(source_png_path: Path, out_png_path: Path, max_dimension: int = _AGENT_VIEW_MAX_DIMENSION_PX) -> None:
    """A downscaled copy of an already-built comparison image, specifically
    for an agent's image-reading tool call (Coddy's `read` on a PNG) --
    not for a human, who should keep reading the
    full-resolution side_by_side.png/diff.png directly.

    side_by_side.png in particular renders at ~2500x3500px (two 150 DPI
    page renders side by side); a vision-capable LLM doesn't need that
    much resolution to judge document-level layout/structure, and every
    extra pixel is pure token cost that gets paid again on every later
    turn once the image is in conversation history (chat-completions
    resends the whole history verbatim, there is no image cache) -- see
    this project's own findings
    sandbox-testing a free-tier model that stalled under exactly this.

    Quantized to a 256-color palette (same as pixel_diff.py's own
    build_diff_png), not left as 24-bit RGB: a first attempt saved the
    resized copy as plain RGB PNG and it came out *larger* than the
    full-resolution original (167KB vs 87KB for a real test document) --
    resizing with quality resampling turns crisp, highly-compressible
    black-on-white text edges into antialiased gradients, and lossless
    24-bit PNG must keep every one of those new intermediate colors.
    Re-tried as JPEG next (lossy compression handles smooth gradients
    well) -- worse still on the real diff.png case (171KB, since the
    JPEG's own block artifacts fight the image's already-quantized
    color bands). Quantizing the *resized* RGB image directly turned out
    to beat both outright (34KB and 58KB on the same two real images):
    the antialiasing this needs to absorb only ever introduces a modest
    number of in-between colors along edges, well within a 256-color
    budget, so there is no need for lossy compression or a second image
    format/dependency at all.
    """
    with Image.open(source_png_path) as source:
        scale = min(1.0, max_dimension / max(source.size))
        resized = source if scale >= 1.0 else source.resize(
            (round(source.width * scale), round(source.height * scale))
        )
        resized.convert("RGB").quantize(colors=256, method=Image.Quantize.FASTOCTREE).save(str(out_png_path))


def build_side_by_side_png(left_png_path: Path, right_png_path: Path, out_png_path: Path) -> None:
    """Stitch two PNGs horizontally, scaling the right one to the left one's
    width (not the reverse -- the source PDF render is the reference scale)
    so a difference in overall proportions is visible rather than hidden by
    each image just filling its own frame."""
    with Image.open(left_png_path) as left, Image.open(right_png_path) as right:
        scale = left.width / right.width
        right_scaled = right.resize((left.width, round(right.height * scale)))

        canvas_height = max(left.height, right_scaled.height)
        gutter = 20
        canvas = Image.new("RGB", (left.width + gutter + right_scaled.width, canvas_height), "white")
        canvas.paste(left, (0, 0))
        canvas.paste(right_scaled, (left.width + gutter, 0))
    canvas.save(str(out_png_path))


_PAGES_SUBDIR = "pages"


def _copy_file(source: Path, dest: Path) -> None:
    dest.write_bytes(source.read_bytes())


def _blank_like(reference: "Image.Image") -> "Image.Image":
    return Image.new("RGB", reference.size, "white")


def _render_filled_pdf(docx_path: Path, out_dir: Path) -> Path:
    """filled.docx -> filled.pdf next to it, via LibreOffice -- kept (not
    a temp file) because both the page renders and the layout metric read it."""
    soffice_path = find_soffice()
    if not soffice_path:
        raise RuntimeError("--renderer libreoffice requires LibreOffice (soffice) -- install it, or set SOFFICE_PATH")
    return convert_docx_to_pdf(docx_path, out_dir, soffice_path)


def _compare_page_by_page(
    pdf_path: Path, generated_pdf: Path, out_dir: Path, page_index: int, generated_png: Path
) -> Dict[str, List[Path]]:
    """Render every page of the source PDF and every page of filled.docx
    (as LibreOffice actually paginates it) and pair them up by index:
    source page N vs generated page N, each with its own side-by-side and
    diff under out_dir/pages/. A page present on only one side is compared
    against a blank white page, so an extra or missing page shows up as a
    fully highlighted diff instead of silently shifting every later
    comparison by one. Page counts that differ are also printed -- a
    one-page source spilling onto two pages is itself the most important
    layout gap there is. Also writes `generated_png`: every real generated
    page stacked, as an overview of the whole document."""
    source_pages = _source_page_images(pdf_path)
    _check_page_index(pdf_path, page_index, len(source_pages))
    generated_pages = rasterize_pdf_pages(generated_pdf, _SOURCE_RENDER_RESOLUTION_DPI)
    if not generated_pages:
        raise RuntimeError(f"LibreOffice produced a PDF with zero pages: {generated_pdf}")
    if len(generated_pages) != len(source_pages):
        print(
            f"WARNING: page count differs -- source has {len(source_pages)} page(s), "
            f"generated has {len(generated_pages)}"
        )
    stack_pages_png(generated_pages, generated_png)

    pages_dir = out_dir / _PAGES_SUBDIR
    pages_dir.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, List[Path]] = {
        "original_pages": [], "generated_pages": [], "side_by_side_pages": [], "diff_pages": [],
    }
    for i in range(max(len(source_pages), len(generated_pages))):
        source: Optional[Image.Image] = source_pages[i] if i < len(source_pages) else None
        generated: Optional[Image.Image] = generated_pages[i] if i < len(generated_pages) else None
        source = source if source is not None else _blank_like(generated)
        generated = generated if generated is not None else _blank_like(source)

        original_path = pages_dir / f"original_page_{i:03d}.png"
        generated_path = pages_dir / f"generated_page_{i:03d}.png"
        side_by_side_path = pages_dir / f"side_by_side_page_{i:03d}.png"
        diff_path = pages_dir / f"diff_page_{i:03d}.png"
        source.save(str(original_path))
        generated.save(str(generated_path))
        build_side_by_side_png(original_path, generated_path, side_by_side_path)
        build_diff_png(original_path, generated_path, diff_path)

        paths["original_pages"].append(original_path)
        paths["generated_pages"].append(generated_path)
        paths["side_by_side_pages"].append(side_by_side_path)
        paths["diff_pages"].append(diff_path)
    return paths


def _without_slots(doc: TemplateDocument) -> TemplateDocument:
    """A copy of `doc` with no FieldSlots, so docgen.fill copies every text
    verbatim instead of substituting fake values."""
    def cells(rows):
        return [[replace(cell, slots=[]) for cell in row] for row in rows] if rows else rows

    return replace(doc, blocks=[replace(b, slots=[], table_rows=cells(b.table_rows)) for b in doc.blocks])


def _extract(source_path: Path, vision_backend: str):
    """A PDF goes through extract_template's per-page text-layer-or-vision
    routing; an image has no text layer at all, so it is a screenshot for
    the vision backend -- and without one there is nothing to extract."""
    if not is_image_source(source_path):
        return extract_template(source_path, vision_backend_name=vision_backend)
    if vision_backend == "none":
        raise ValueError(
            f"{source_path.name} is an image with no text layer -- pass --vision-backend llm_vision to extract it"
        )
    return extract_template(None, screenshots=[source_path], vision_backend_name=vision_backend)


def _measure_layout(source_path: Path, generated_pdf: Path) -> LayoutReport:
    if is_image_source(source_path):
        return measure_image_layout_fidelity(_source_page_images(source_path), generated_pdf)
    return measure_layout_fidelity(source_path, generated_pdf)


def _classify_source(source_path: Path) -> List[SourcePage]:
    if is_image_source(source_path):
        return [SourcePage(0, "image_only")]
    return classify_source_pages(source_path)


def _write_diagnostics(hints: List[str], path: Path) -> None:
    """Prints the page_diagnostics hints under a DIAGNOSIS header, right
    after the layout score, and saves them to diagnostics.json -- the
    plain-text "why" behind a low score, readable without the code."""
    if hints:
        print("DIAGNOSIS (most important first):")
        for hint in hints:
            print(f"  - {hint}")
    else:
        print("DIAGNOSIS: no page-level problems detected")
    path.write_text(json.dumps({"hints": hints}, ensure_ascii=False, indent=2), encoding="utf-8")


def compare_fill_to_source(
    pdf_path: Path,
    out_dir: Path,
    seed: int = 42,
    locale: str = "ru_RU",
    page_index: int = 0,
    vision_backend: str = "none",
    renderer: str = "mammoth",
    judge: bool = False,
    template_path: Optional[Path] = None,
    reextract: bool = False,
) -> Dict[str, Path]:
    """With `template_path`, the document is built from that (possibly
    hand-edited) template instead of re-extracting `pdf_path` -- the
    iterate-on-the-YAML loop: extract once, then edit template.yaml and
    re-run with it. The given file is never overwritten; one outside
    `out_dir` is copied to out_dir/template.yaml. `pdf_path` is still the
    source every comparison is made against, and `vision_backend` only
    matters when extracting.

    Extracting refuses (TemplateEditedError) to overwrite an out_dir
    template.yaml that has edits unless `reextract` is set, and every
    scored run records the best template so far -- see template_runs.py."""
    if renderer not in ("mammoth", "libreoffice"):
        # Fail fast, before extract/fill/build do any real work, rather
        # than only surfacing this once we reach the render step.
        raise ValueError(f"unknown renderer: {renderer!r} (expected 'mammoth' or 'libreoffice')")

    out_dir.mkdir(parents=True, exist_ok=True)

    yaml_path = out_dir / "template.yaml"
    if template_path is None:
        check_can_extract(out_dir, reextract)
        doc = _extract(pdf_path, vision_backend)
        write_template(doc, yaml_path)
        record_extraction(yaml_path)
    else:
        doc = load_template(template_path)
        if template_path.resolve() != yaml_path.resolve():
            _copy_file(template_path, yaml_path)
        else:
            yaml_path = template_path

    # 1:1 reproduction: the document is rebuilt with its own text. Fake
    # data (filling the slots) comes later, once the template reproduces
    # the source exactly.
    blocks = fill_template(_without_slots(doc), seed=seed, locale=locale)
    config = fill_style_config(
        base_font=dominant_font(blocks),
        landscape=is_landscape_page(doc),
        page_size=page_size_name(doc),
        margins_cm=page_margins_cm(doc),
    )
    sampler = StyleSampler(config, seed=seed)
    docx = build_docx(blocks, sampler, page_geometries=page_geometries(doc))
    docx_path = out_dir / "filled.docx"
    docx.save(str(docx_path))

    original_png = out_dir / "original.png"
    generated_png = out_dir / "generated.png"
    side_by_side_png = out_dir / "side_by_side.png"
    diff_png = out_dir / "diff.png"
    page_paths: Dict[str, List[Path]] = {}
    extra_paths: Dict[str, Path] = {}
    layout_report: Optional[LayoutReport] = None
    overflow: List[str] = []
    removed = removed_block_hints(out_dir, yaml_path) if template_path is not None else []
    lost_text = lost_text_hints(out_dir, yaml_path) if template_path is not None else []
    # Also against the source's own text layer: catches text the extraction
    # itself dropped, which the comparison with the extraction can't see.
    # A hint only, not a BEST blocker -- an extraction missing text would
    # otherwise never let any edit count as an improvement.
    missing_text = [] if is_image_source(pdf_path) else missing_source_text_hints(pdf_path, yaml_path)

    if renderer == "libreoffice":
        # Real page boundaries on both sides: source page N is diffed against
        # generated page N (see _compare_page_by_page), and the top-level
        # original/side_by_side/diff PNGs are the --page-index pair of those.
        generated_pdf = _render_filled_pdf(docx_path, out_dir)
        page_paths = _compare_page_by_page(pdf_path, generated_pdf, out_dir, page_index, generated_png)
        layout_report = _measure_layout(pdf_path, generated_pdf)
        layout_metrics_path = out_dir / "layout_metrics.json"
        write_report(layout_report, layout_metrics_path)
        print(layout_report.summary())
        print(track_best(
            out_dir, yaml_path, layout_report.score, fresh=template_path is None,
            removed_blocks=removed_block_count(removed), text_lost=bool(lost_text),
        ))
        # The overflow recipe reads the source PDF's own last lines; an
        # image source has none.
        if layout_report.generated_pages > layout_report.source_pages and not is_image_source(pdf_path):
            bottom_margins = {page.index: page.margin_bottom_pt for page in doc.pages if page.margin_bottom_pt is not None}
            overflow = overflow_hints_for_pdfs(pdf_path, generated_pdf, bottom_margins)
        # Lines that break differently are where a wrong layout starts -- the
        # most specific fix there is, so they come right after page count.
        if not is_image_source(pdf_path):
            overflow = line_break_hints(line_break_mismatches(pdf_path, generated_pdf)) + overflow
        extra_paths["filled_pdf"] = generated_pdf
        extra_paths["layout_metrics"] = layout_metrics_path
        _copy_file(page_paths["original_pages"][page_index], original_png)
        _copy_file(page_paths["side_by_side_pages"][page_index], side_by_side_png)
        _copy_file(page_paths["diff_pages"][page_index], diff_png)
        judge_generated_png = page_paths["generated_pages"][page_index]
    else:
        # mammoth+Chromium renders one continuous HTML page with no page
        # boundaries, so there is nothing to pair page-by-page: the source
        # page is compared against the top of the whole generated flow.
        render_source_page_png(pdf_path, page_index, original_png)
        render_preview_png(docx_path, generated_png)
        build_side_by_side_png(original_png, generated_png, side_by_side_png)
        build_diff_png(original_png, generated_png, diff_png)
        judge_generated_png = generated_png

    diagnostics_path = out_dir / "diagnostics.json"
    extracted_with = vision_backend if template_path is None else FROM_TEMPLATE
    hints = diagnose(_classify_source(pdf_path), layout_report, extracted_with)
    # Right after the page-count line: what to do about it, and what an
    # earlier edit may have cost.
    split = sum(1 for hint in hints if hint.startswith("document:"))
    _write_diagnostics(missing_text + lost_text + hints[:split] + overflow + removed + hints[split:], diagnostics_path)
    extra_paths["diagnostics"] = diagnostics_path

    side_by_side_view_png = out_dir / "side_by_side_view.png"
    build_agent_view_png(side_by_side_png, side_by_side_view_png)
    diff_view_png = out_dir / "diff_view.png"
    build_agent_view_png(diff_png, diff_view_png)

    result = {
        "template_yaml": yaml_path,
        "filled_docx": docx_path,
        "original_png": original_png,
        "generated_png": generated_png,
        "side_by_side_png": side_by_side_png,
        "diff_png": diff_png,
        "side_by_side_view_png": side_by_side_view_png,
        "diff_view_png": diff_view_png,
        **extra_paths,
        **page_paths,
    }

    if judge:
        verdict = judge_render_fidelity(original_png, judge_generated_png, diff_png)
        judge_verdict_path = out_dir / "judge_verdict.txt"
        judge_verdict_path.write_text(verdict, encoding="utf-8")
        result["judge_verdict"] = judge_verdict_path

    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--pdf", type=Path, required=True,
        help="source document: a PDF, or a single page image (.jpg/.jpeg/.png -- needs --vision-backend llm_vision)",
    )
    parser.add_argument("--out", type=Path, default=Path("out/compare"))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--locale", type=str, default="ru_RU")
    parser.add_argument("--page-index", type=int, default=0)
    parser.add_argument(
        "--vision-backend", type=str, default="none", choices=["none", "dots_ocr", "paddleocr_vl", "llm_vision"]
    )
    parser.add_argument("--renderer", type=str, default="mammoth", choices=["mammoth", "libreoffice"])
    parser.add_argument(
        "--template",
        type=Path,
        default=None,
        help="build from this (edited) template YAML instead of re-extracting --pdf; --pdf stays the comparison source",
    )
    parser.add_argument(
        "--reextract",
        action="store_true",
        help="extract again even though --out's template.yaml has edits (they are discarded)",
    )
    parser.add_argument(
        "--judge",
        action="store_true",
        help="also send original/generated/diff to the configured vision LLM for a written fidelity verdict "
        "(judge_verdict.txt) -- makes a real, billed API call",
    )
    args = parser.parse_args()

    try:
        paths = compare_fill_to_source(
            args.pdf,
            args.out,
            seed=args.seed,
            locale=args.locale,
            page_index=args.page_index,
            vision_backend=args.vision_backend,
            renderer=args.renderer,
            judge=args.judge,
            template_path=args.template,
            reextract=args.reextract,
        )
    except TemplateEditedError as exc:
        raise SystemExit(f"ERROR: {exc}") from exc
    for name, path in paths.items():
        if isinstance(path, list):
            print(f"{name}: {len(path)} file(s) in {path[0].parent if path else '-'}")
        else:
            print(f"{name}: {path}")


if __name__ == "__main__":
    main()
