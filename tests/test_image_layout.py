from __future__ import annotations

from PIL import Image, ImageDraw

from docgen.samples.image_layout import image_layout_score

_W, _H = 600, 850  # an A4-ish portrait page at ~72 DPI


def _page(dx: int = 0, dy: int = 0, size=(_W, _H)) -> Image.Image:
    """A form-like page: a heading, left-aligned text lines of varying
    length, and a table outline -- asymmetric, so every rotation of it
    looks different."""
    page = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(page)
    draw.rectangle([60 + dx, 50 + dy, 400 + dx, 70 + dy], fill="black")  # heading
    for i, length in enumerate([480, 300, 420, 200, 460]):
        top = 110 + i * 28 + dy
        draw.rectangle([60 + dx, top, 60 + length + dx, top + 10], fill="black")
    draw.rectangle([60 + dx, 300 + dy, 540 + dx, 520 + dy], outline="black", width=3)  # table
    for y in (355, 410, 465):
        draw.line([60 + dx, y + dy, 540 + dx, y + dy], fill="black", width=2)
    return page


def test_identical_pages_score_one():
    score, rotation = image_layout_score(_page(), _page())
    assert score > 0.99
    assert rotation == 0


def test_blank_generated_page_scores_zero():
    score, _ = image_layout_score(_page(), Image.new("RGB", (_W, _H), "white"))
    assert score == 0.0


def test_two_blank_pages_score_one():
    blank = Image.new("RGB", (_W, _H), "white")
    assert image_layout_score(blank, blank)[0] == 1.0


def test_small_shift_is_tolerated_but_large_one_is_not():
    small, _ = image_layout_score(_page(), _page(dx=6, dy=6))
    large, _ = image_layout_score(_page(), _page(dx=0, dy=260))
    assert small > 0.85
    assert large < 0.6


def test_different_text_in_the_same_places_still_scores_high():
    # Fake data replaces the words but keeps the lines where they were: a
    # line ~20% shorter must not tank the score.
    generated = _page()
    draw = ImageDraw.Draw(generated)
    draw.rectangle([60 + 400, 110, 60 + 480, 120], fill="white")  # first line shortened
    assert image_layout_score(_page(), generated)[0] > 0.9


def test_sideways_scan_is_detected_and_compared_upright():
    # A landscape page scanned sideways: the source image is the generated
    # page turned 90 degrees counter-clockwise. Rotating it back by 270
    # (PIL's rotate() is counter-clockwise) makes it match.
    generated = _page()
    source = generated.rotate(90, expand=True)

    score, rotation = image_layout_score(source, generated)

    assert rotation == 270
    assert score > 0.9
