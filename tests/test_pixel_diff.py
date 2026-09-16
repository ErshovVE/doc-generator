from __future__ import annotations

from pathlib import Path

from PIL import Image

from docgen.samples.pixel_diff import build_diff_png


def _mean_red_excess(png_path: Path) -> float:
    """Mean (R - G) across the image -- zero wherever a pixel is untouched
    grayscale (R=G=B, regardless of how bright the page itself is),
    positive wherever the red heatmap has been composited in."""
    image = Image.open(png_path).convert("RGB")
    red, green, _blue = image.split()
    reds = list(red.getdata())
    greens = list(green.getdata())
    return sum(r - g for r, g in zip(reds, greens)) / len(reds)


def test_build_diff_png_is_dim_for_identical_images(tmp_path: Path):
    left = tmp_path / "left.png"
    right = tmp_path / "right.png"
    Image.new("RGB", (40, 60), color=(120, 150, 180)).save(left)
    Image.new("RGB", (40, 60), color=(120, 150, 180)).save(right)

    out_png_path = tmp_path / "diff.png"
    build_diff_png(left, right, out_png_path)

    assert out_png_path.exists()
    with Image.open(out_png_path) as diff_image:
        assert diff_image.size == (40, 60)
    # Identical inputs -> zero pixel difference -> no red tint at all,
    # regardless of how bright the (120, 150, 180) page background is.
    assert _mean_red_excess(out_png_path) == 0


def test_build_diff_png_highlights_a_differing_region(tmp_path: Path):
    left = tmp_path / "left.png"
    right = tmp_path / "right.png"
    left_image = Image.new("RGB", (40, 60), color=(0, 0, 0))
    right_image = Image.new("RGB", (40, 60), color=(0, 0, 0))
    right_image.paste((255, 255, 255), (0, 0, 20, 60))  # left half diverges
    left_image.save(left)
    right_image.save(right)

    out_png_path = tmp_path / "diff.png"
    build_diff_png(left, right, out_png_path)

    with Image.open(out_png_path) as diff_image:
        left_half = diff_image.crop((0, 0, 20, 60))
        right_half = diff_image.crop((20, 0, 40, 60))
        left_half_red = sum(px[0] for px in left_half.getdata()) / (20 * 60)
        right_half_red = sum(px[0] for px in right_half.getdata()) / (20 * 60)

    assert left_half_red > right_half_red


def test_build_diff_png_resizes_right_image_to_left_size(tmp_path: Path):
    left = tmp_path / "left.png"
    right = tmp_path / "right.png"
    Image.new("RGB", (100, 200), color=(50, 50, 50)).save(left)
    Image.new("RGB", (30, 90), color=(50, 50, 50)).save(right)  # different size

    out_png_path = tmp_path / "diff.png"
    build_diff_png(left, right, out_png_path)

    with Image.open(out_png_path) as diff_image:
        assert diff_image.size == (100, 200)
