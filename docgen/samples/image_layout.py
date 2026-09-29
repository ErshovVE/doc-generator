"""
Layout similarity of two page IMAGES, for source pages whose text layer
can't be trusted (a scan with no text layer, or one whose OCR layer is
junk -- pdf_layout.text_layer_is_garbled): layout_metric.py normally
compares text blocks re-extracted from both PDFs, but such a page's
"source blocks" are nothing or noise, so a faithful reproduction of it
used to score 0.

    score, rotation_deg = image_layout_score(source_image, generated_image)

Both pages are reduced to a coarse grid of "has ink" cells (a cell is
about a text line high), and the score is the F1 of the two masks with a
one-cell tolerance: generated ink near source ink counts as placed right,
and vice versa. Fake data changes the words but not where the lines are,
so it barely moves this score; a missing block, an extra one, or a shift
of more than a line does.

A source whose text runs sideways (a landscape page scanned in
portrait) is detected from its ink profiles -- text lines make the ink
per pixel ROW alternate sharply (line, gap, line), sideways text makes
the ink per COLUMN do that instead -- and compared upright: of the two
quarter turns (PIL's counter-clockwise rotate(90) / rotate(270)), the
one that matches the generated page better is used and returned, so the
caller can say so. The score is taken over the whole page frame, so a
generated page in the wrong orientation still costs.
"""
from __future__ import annotations

from typing import List, Tuple

from PIL import Image, ImageChops, ImageFilter

# Grid the page frame is reduced to (columns, rows): ~12pt cells on A4.
_GRID = (50, 70)
# Ink profiles for the sideways check are taken at 1/_PROFILE_DOWNSCALE
# of the page resolution -- still several samples per text line.
_PROFILE_DOWNSCALE = 3
# Grayscale value below which a pixel is ink (scans have a light grey
# background and speckle; this keeps text, rules, stamps and signatures).
_INK_THRESHOLD = 150
# A cell counts as ink when at least this share of its pixels are ink.
_CELL_INK_SHARE = 0.03
# Text is sideways when its column profile alternates this many times
# more than its row profile: measured 3.3x and 4.4x on sideways scans but
# only 1.32x on a sideways diploma photo (a decorative border stripe adds
# row alternation), against at most 0.58x on the upright pages of every
# real document in data/ and on generated pages.
_SIDEWAYS_RATIO = 1.0


def _ink(image: Image.Image) -> Image.Image:
    """1-bit-like L image: 255 where the page has ink."""
    return image.convert("L").point(lambda value: 255 if value < _INK_THRESHOLD else 0)


def _cells(ink: Image.Image, grid: Tuple[int, int]) -> Image.Image:
    """Ink reduced to grid cells: 255 where a cell has enough ink."""
    cutoff = round(255 * _CELL_INK_SHARE)
    return ink.resize(grid, Image.BOX).point(lambda value: 255 if value >= cutoff else 0)


def _count(mask: Image.Image) -> int:
    return sum(mask.histogram()[1:])


def _mask_f1(source: Image.Image, generated: Image.Image) -> float:
    """F1 of two same-size cell masks, each side allowed a one-cell miss."""
    n_source, n_generated = _count(source), _count(generated)
    if n_source == 0 and n_generated == 0:
        return 1.0
    if n_source == 0 or n_generated == 0:
        return 0.0
    near_source = source.filter(ImageFilter.MaxFilter(3))
    near_generated = generated.filter(ImageFilter.MaxFilter(3))
    precision = _count(ImageChops.multiply(generated, near_source)) / n_generated
    recall = _count(ImageChops.multiply(source, near_generated)) / n_source
    return 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)


def _alternation(profile: List[int]) -> float:
    """Total variation of an ink profile relative to its total ink: high
    when it alternates between ink and gaps, as across text lines."""
    total = sum(profile)
    if total == 0:
        return 0.0
    return sum(abs(b - a) for a, b in zip(profile, profile[1:])) / total


def text_is_sideways(ink: Image.Image) -> bool:
    """True when the page's text lines run vertically (see module
    docstring): the column ink profile alternates much more than the row one."""
    small = ink.resize(
        (max(1, ink.width // _PROFILE_DOWNSCALE), max(1, ink.height // _PROFILE_DOWNSCALE)), Image.BOX
    )
    width, height = small.size
    pixels = small.load()
    rows = [sum(pixels[x, y] for x in range(width)) for y in range(height)]
    columns = [sum(pixels[x, y] for y in range(height)) for x in range(width)]
    row_alternation = _alternation(rows)
    return row_alternation > 0 and _alternation(columns) > _SIDEWAYS_RATIO * row_alternation


def image_layout_score(source: Image.Image, generated: Image.Image) -> Tuple[float, int]:
    """(0..1 layout score, rotation in degrees counter-clockwise that was
    applied to `source` to compare it upright -- 0 unless its text runs
    sideways, then 90 or 270)."""
    source_ink, generated_ink = _ink(source), _ink(generated)
    generated_cells = _cells(generated_ink, _GRID)
    rotations = (90, 270) if text_is_sideways(source_ink) else (0,)
    score, rotation = max(
        (_mask_f1(_cells(source_ink.rotate(angle, expand=True), _GRID), generated_cells), angle)
        for angle in rotations
    )
    return round(score, 4), rotation
