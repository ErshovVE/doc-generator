"""
Pixel-level diff heatmap between two rendered document PNGs (original.png
vs generated.png from compare_to_source.py) -- purely local image math via
Pillow, no neural network involved despite the informal "pix2pix" name
this went by during design (that's a specific GAN architecture; this is
just a per-pixel `ImageChops.difference` highlighted in red over a
grayscale base, so the diff stays legible against the document's own
layout instead of floating on a blank background).

    from pathlib import Path
    from docgen.samples.pixel_diff import build_diff_png
    build_diff_png(Path("original.png"), Path("generated.png"), Path("diff.png"))

The right image is resized to the left image's exact size before
diffing (same "left is the reference scale" convention
build_side_by_side_png already uses) -- this is a heuristic visual aid,
not a pixel-perfect metric, since two different renderers (a PDF's own
vector text vs. LibreOffice/mammoth's own rendering) never produce
byte-identical output even from identical content; see
compare_to_source.py's module docstring.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageOps


def build_diff_png(left_png_path: Path, right_png_path: Path, out_png_path: Path) -> None:
    left = Image.open(left_png_path).convert("RGB")
    right = Image.open(right_png_path).convert("RGB")
    right_resized = right.resize(left.size)

    diff_magnitude = ImageChops.difference(left, right_resized).convert("L")
    zero_channel = Image.new("L", diff_magnitude.size, 0)
    # Pure-red heatmap: brighter red = bigger per-pixel difference.
    heatmap = Image.merge("RGB", (diff_magnitude, zero_channel, zero_channel))

    # Composited over a grayscale copy of the original (not a blank
    # canvas) using the diff magnitude itself as the per-pixel mask -- a
    # pixel with zero difference stays exactly grayscale (R=G=B, no red
    # tint from the page's own brightness), while a pixel that differs
    # fades toward solid red in proportion to how much it differs. This
    # keeps highlighted differences legible against the document's own
    # layout ("this red patch is where the signature line used to be")
    # instead of floating on a blank background, without a fixed blend
    # alpha making every dark pixel look reddish even when nothing changed.
    grayscale_base = ImageOps.grayscale(left).convert("RGB")
    combined = Image.composite(heatmap, grayscale_base, diff_magnitude)

    out_png_path.parent.mkdir(parents=True, exist_ok=True)
    combined.save(str(out_png_path))
