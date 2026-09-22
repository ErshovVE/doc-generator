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

The right image is scaled to the left image's WIDTH, keeping its own
aspect ratio (same "left is the reference scale" convention
build_side_by_side_png already uses), then cropped -- or padded with
white -- to the left image's height. Stretching it straight to the left's
exact size (the old behavior) squashed a multi-page generated.png's whole
flow into one page's height, which made the diff meaningless for any
multi-page source; now its first page lines up with the single source
page instead. This is a heuristic visual aid,
not a pixel-perfect metric, since two different renderers (a PDF's own
vector text vs. LibreOffice/mammoth's own rendering) never produce
byte-identical output even from identical content; see
compare_to_source.py's module docstring.

Both images are Gaussian-blurred before diffing (the sharp originals are
kept only as the legible background under the heatmap). This is
deliberate, not a quality compromise: `generated.png` is filled with
randomized fake data (docgen is a synthetic-document generator, not a
copier), so a real name and a fake name are always different pixels at
the glyph level even when the layout is pixel-perfect -- an unblurred
diff would show solid red across every line of text regardless of how
good the reproduction is, drowning out the one signal that actually
matters here (does the STRUCTURE match). Blurring smears individual
glyph shapes into a similar "ink density" texture per line/block, so
same-layout-different-words washes out to a faint, soft haze, while a
genuine structural problem (a missing block, a shifted paragraph, a
wrong margin) still shows up as a sharp, well-defined red region because
the *shape* of the difference survives blurring even when its exact
pixels don't.

**Reading this for compare_fill.md's iteration loop**: a soft, diffuse,
low-contrast red haze evenly spread across text lines is expected and
NOT a bug to chase -- that's just the fake text being different text.
A sharp, distinctly-shaped red blob, or something that still reads as
legible text-shaped structure in the diff, means a real block-level
misalignment or missing/extra content and IS worth investigating.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageOps

_BLUR_RADIUS_PX = 4.0  # tuned for the ~150 DPI renders compare_to_source.py produces


def _fit_to_reference(image: Image.Image, reference_size: tuple) -> Image.Image:
    """Scale `image` to reference_size's width (aspect ratio kept), then
    crop or white-pad its bottom so it's exactly reference_size."""
    ref_width, ref_height = reference_size
    scaled_height = max(1, round(image.height * ref_width / image.width))
    scaled = image.resize((ref_width, scaled_height))
    canvas = Image.new("RGB", (ref_width, ref_height), "white")
    canvas.paste(scaled.crop((0, 0, ref_width, min(scaled_height, ref_height))), (0, 0))
    return canvas


def build_diff_png(
    left_png_path: Path,
    right_png_path: Path,
    out_png_path: Path,
    blur_radius: float = _BLUR_RADIUS_PX,
) -> None:
    left = Image.open(left_png_path).convert("RGB")
    right = Image.open(right_png_path).convert("RGB")
    right_resized = _fit_to_reference(right, left.size)

    blur = ImageFilter.GaussianBlur(radius=blur_radius)
    left_blurred = left.filter(blur)
    right_blurred = right_resized.filter(blur)

    diff_magnitude = ImageChops.difference(left_blurred, right_blurred).convert("L")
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
    # Quantized to a 256-color palette (same approach pdfplumber's own
    # PageImage.save uses for original.png) -- the blur turns what used to
    # be a handful of flat colors into a smooth gradient with many unique
    # RGB values, which made this file balloon from ~100KB to ~470KB in
    # practice. That matters beyond disk space: an agent that calls
    # view_image on this (docker/coddy/patches/view_image.go) re-sends it
    # as base64 on every subsequent turn for the rest of the conversation
    # (plain chat-completions history, no image caching) -- a run against
    # a free-tier model measurably stalled under the compounding token
    # cost after only ~15 turns with two queued images in history.
    # Quantizing doesn't fix that structurally, but cuts the recurring
    # cost of this specific file substantially for free.
    combined.quantize(colors=256, method=Image.Quantize.FASTOCTREE).save(str(out_png_path))
