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
from pathlib import Path
from typing import Dict

import pdfplumber

from ..builder import build_docx
from ..extract.pipeline import extract_template, write_template
from ..fill.pipeline import dominant_font, fill_template, is_landscape_page, page_margins_cm, page_size_name
from ..style import StyleSampler, fill_style_config
from .preview import render_preview_png
from .render_via_libreoffice import render_docx_png_via_libreoffice

_SOURCE_RENDER_RESOLUTION_DPI = 150


def render_source_page_png(pdf_path: Path, page_index: int, out_png_path: Path, resolution: int = _SOURCE_RENDER_RESOLUTION_DPI) -> None:
    """The source PDF's own page, rendered straight from its vector content
    via pdfplumber -- the ground truth to compare docgen's reproduction
    against."""
    with pdfplumber.open(str(pdf_path)) as pdf:
        pdf.pages[page_index].to_image(resolution=resolution).save(str(out_png_path))


def build_side_by_side_png(left_png_path: Path, right_png_path: Path, out_png_path: Path) -> None:
    """Stitch two PNGs horizontally, scaling the right one to the left one's
    width (not the reverse -- the source PDF render is the reference scale)
    so a difference in overall proportions is visible rather than hidden by
    each image just filling its own frame."""
    from PIL import Image

    left = Image.open(left_png_path)
    right = Image.open(right_png_path)
    scale = left.width / right.width
    right_scaled = right.resize((left.width, round(right.height * scale)))

    canvas_height = max(left.height, right_scaled.height)
    gutter = 20
    canvas = Image.new("RGB", (left.width + gutter + right_scaled.width, canvas_height), "white")
    canvas.paste(left, (0, 0))
    canvas.paste(right_scaled, (left.width + gutter, 0))
    canvas.save(str(out_png_path))


def compare_fill_to_source(
    pdf_path: Path,
    out_dir: Path,
    seed: int = 42,
    locale: str = "ru_RU",
    page_index: int = 0,
    vision_backend: str = "none",
    renderer: str = "mammoth",
) -> Dict[str, Path]:
    if renderer not in ("mammoth", "libreoffice"):
        # Fail fast, before extract/fill/build do any real work, rather
        # than only surfacing this once we reach the render step.
        raise ValueError(f"unknown renderer: {renderer!r} (expected 'mammoth' or 'libreoffice')")

    out_dir.mkdir(parents=True, exist_ok=True)

    doc = extract_template(pdf_path, vision_backend_name=vision_backend)
    yaml_path = out_dir / "template.yaml"
    write_template(doc, yaml_path)

    blocks = fill_template(doc, seed=seed, locale=locale)
    config = fill_style_config(
        base_font=dominant_font(blocks),
        landscape=is_landscape_page(doc),
        page_size=page_size_name(doc),
        margins_cm=page_margins_cm(doc),
    )
    sampler = StyleSampler(config, seed=seed)
    docx = build_docx(blocks, sampler)
    docx_path = out_dir / "filled.docx"
    docx.save(str(docx_path))

    original_png = out_dir / "original.png"
    render_source_page_png(pdf_path, page_index, original_png)

    generated_png = out_dir / "generated.png"
    if renderer == "libreoffice":
        render_docx_png_via_libreoffice(docx_path, generated_png)
    else:
        render_preview_png(docx_path, generated_png)

    side_by_side_png = out_dir / "side_by_side.png"
    build_side_by_side_png(original_png, generated_png, side_by_side_png)

    return {
        "template_yaml": yaml_path,
        "filled_docx": docx_path,
        "original_png": original_png,
        "generated_png": generated_png,
        "side_by_side_png": side_by_side_png,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("out/compare"))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--locale", type=str, default="ru_RU")
    parser.add_argument("--page-index", type=int, default=0)
    parser.add_argument("--vision-backend", type=str, default="none", choices=["none", "dots_ocr", "paddleocr_vl"])
    parser.add_argument("--renderer", type=str, default="mammoth", choices=["mammoth", "libreoffice"])
    args = parser.parse_args()

    paths = compare_fill_to_source(
        args.pdf,
        args.out,
        seed=args.seed,
        locale=args.locale,
        page_index=args.page_index,
        vision_backend=args.vision_backend,
        renderer=args.renderer,
    )
    for name, path in paths.items():
        print(f"{name}: {path}")


if __name__ == "__main__":
    main()
