from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from docgen.samples import compare_to_source
from docgen.samples.compare_to_source import (
    build_agent_view_png,
    compare_fill_to_source,
)


def test_compare_fill_to_source_rejects_unknown_renderer_before_doing_any_work(tmp_path: Path):
    # A nonexistent pdf_path proves this is truly a fail-fast check: if the
    # renderer validation ran after extract/fill/build (as it originally
    # did, only at the render step), this would instead fail on the
    # missing PDF, not on the bad --renderer value.
    missing_pdf_path = tmp_path / "does-not-exist.pdf"

    with pytest.raises(ValueError, match="unknown renderer"):
        compare_fill_to_source(missing_pdf_path, tmp_path / "out", renderer="not-a-real-renderer")


def _stub_out_the_extract_fill_build_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace every extract/fill/build/render step with a cheap stand-in
    so this test exercises only compare_fill_to_source's own
    orchestration (diff.png, --judge) without needing a real PDF,
    LibreOffice, or mammoth/playwright."""
    monkeypatch.setattr(compare_to_source, "extract_template", lambda *a, **k: SimpleNamespace(pages=[]))
    monkeypatch.setattr(compare_to_source, "overflow_hints_for_pdfs", lambda *a, **k: [])
    monkeypatch.setattr(compare_to_source, "write_template", lambda *a, **k: None)
    monkeypatch.setattr(compare_to_source, "classify_source_pages", lambda *a, **k: [])
    monkeypatch.setattr(compare_to_source, "fill_template", lambda *a, **k: [])
    monkeypatch.setattr(compare_to_source, "_without_slots", lambda doc: doc)
    monkeypatch.setattr(compare_to_source, "missing_source_text_hints", lambda *a, **k: [])
    monkeypatch.setattr(compare_to_source, "dominant_font", lambda *a, **k: "Arial")
    monkeypatch.setattr(compare_to_source, "is_landscape_page", lambda *a, **k: False)
    monkeypatch.setattr(compare_to_source, "page_size_name", lambda *a, **k: "A4")
    monkeypatch.setattr(compare_to_source, "page_margins_cm", lambda *a, **k: (2.0, 2.0, 2.0, 2.0))
    monkeypatch.setattr(compare_to_source, "page_geometries", lambda *a, **k: {})
    monkeypatch.setattr(compare_to_source, "fill_style_config", lambda **k: object())
    monkeypatch.setattr(compare_to_source, "StyleSampler", lambda *a, **k: object())

    class _FakeDocx:
        def save(self, path: str) -> None:
            Path(path).write_bytes(b"fake docx")

    monkeypatch.setattr(compare_to_source, "build_docx", lambda *a, **k: _FakeDocx())
    monkeypatch.setattr(
        compare_to_source,
        "render_source_page_png",
        lambda pdf_path, page_index, out_png_path, **k: Image.new("RGB", (20, 30), "white").save(out_png_path),
    )
    monkeypatch.setattr(
        compare_to_source,
        "render_preview_png",
        lambda docx_path, out_png_path: Image.new("RGB", (20, 30), "white").save(out_png_path),
    )


def test_compare_fill_to_source_writes_diff_png_and_skips_judge_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _stub_out_the_extract_fill_build_pipeline(monkeypatch)

    def _never_called(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("judge_render_fidelity must not run unless judge=True")

    monkeypatch.setattr(compare_to_source, "judge_render_fidelity", _never_called)

    result = compare_fill_to_source(tmp_path / "irrelevant.pdf", tmp_path / "out")

    assert result["diff_png"].exists()
    assert result["side_by_side_view_png"].exists()
    assert result["diff_view_png"].exists()
    assert "judge_verdict" not in result


def test_compare_fill_to_source_prints_and_saves_diagnosis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    from docgen.samples.page_diagnostics import SourcePage

    _stub_out_the_extract_fill_build_pipeline(monkeypatch)
    monkeypatch.setattr(
        compare_to_source, "classify_source_pages", lambda *a, **k: [SourcePage(0, "unreadable_text_layer")]
    )

    result = compare_fill_to_source(tmp_path / "irrelevant.pdf", tmp_path / "out")

    assert "DIAGNOSIS" in capsys.readouterr().out
    hints = json.loads(result["diagnostics"].read_text(encoding="utf-8"))["hints"]
    assert hints and hints[0].startswith("page 0:")


def test_compare_fill_to_source_builds_from_an_edited_template_without_re_extracting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # The sandbox loop: the agent edits out/template.yaml and re-runs with
    # --template pointing at it -- extraction must not run (it would
    # discard the edit) and the edited file must not be overwritten.
    _stub_out_the_extract_fill_build_pipeline(monkeypatch)

    def _no_extraction(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("extract_template must not run when a template is given")

    monkeypatch.setattr(compare_to_source, "extract_template", _no_extraction)
    monkeypatch.setattr(compare_to_source, "write_template", _no_extraction)
    loaded: list[Path] = []
    monkeypatch.setattr(compare_to_source, "load_template", lambda path: loaded.append(path) or object())
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    edited = out_dir / "template.yaml"
    edited.write_text("edited: true\n", encoding="utf-8")

    result = compare_fill_to_source(tmp_path / "irrelevant.pdf", out_dir, template_path=edited)

    assert loaded == [edited]
    assert edited.read_text(encoding="utf-8") == "edited: true\n"
    assert result["template_yaml"] == edited


def test_compare_fill_to_source_copies_an_external_template_into_out_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _stub_out_the_extract_fill_build_pipeline(monkeypatch)
    monkeypatch.setattr(compare_to_source, "load_template", lambda path: object())
    external = tmp_path / "my_template.yaml"
    external.write_text("mine: 1\n", encoding="utf-8")

    result = compare_fill_to_source(tmp_path / "irrelevant.pdf", tmp_path / "out", template_path=external)

    assert result["template_yaml"].read_text(encoding="utf-8") == "mine: 1\n"


def test_build_agent_view_png_downscales_when_over_the_cap(tmp_path: Path):
    source = tmp_path / "big.png"
    Image.new("RGB", (2800, 200), "white").save(source)  # over the 1400px cap on the long side

    out_png_path = tmp_path / "big_view.png"
    build_agent_view_png(source, out_png_path, max_dimension=1400)

    with Image.open(out_png_path) as view_image:
        assert max(view_image.size) == 1400
        # Aspect ratio preserved.
        assert view_image.size == (1400, 100)


def test_build_agent_view_png_leaves_small_images_at_the_same_resolution(tmp_path: Path):
    source = tmp_path / "small.png"
    Image.new("RGB", (400, 300), "white").save(source)

    out_png_path = tmp_path / "small_view.png"
    build_agent_view_png(source, out_png_path, max_dimension=1400)

    with Image.open(out_png_path) as view_image:
        assert view_image.size == (400, 300)


def test_build_agent_view_png_quantization_beats_plain_resize_on_a_real_document(tmp_path: Path):
    """The whole reason this quantizes instead of just resizing: a plain
    resized copy of a crisp black-on-white document picks up antialiased
    edges that a 24-bit PNG (lossless) must faithfully preserve, which
    made a first attempt come out *larger* than the full-resolution
    original (167KB vs 87KB on a real test document) despite having far
    fewer pixels. A diagonal edge is enough to reproduce that -- unlike an
    axis-aligned one, it always picks up a run of distinct in-between
    gray levels under any resampling filter, the same way a resized
    glyph edge does."""
    from PIL import Image as PILImage
    from PIL import ImageDraw

    source = tmp_path / "text_like.png"
    canvas = PILImage.new("RGB", (2600, 400), "white")
    ImageDraw.Draw(canvas).line([(0, 0), (2600, 400)], fill=(0, 0, 0), width=40)
    canvas.save(source)

    quantized_out = tmp_path / "text_like_view.png"
    build_agent_view_png(source, quantized_out, max_dimension=1280)

    plain_resize_out = tmp_path / "text_like_plain_resize.png"
    with PILImage.open(source) as full:
        scale = 1280 / max(full.size)
        full.resize((round(full.width * scale), round(full.height * scale))).convert("RGB").save(plain_resize_out)

    assert quantized_out.stat().st_size < plain_resize_out.stat().st_size


def test_compare_fill_to_source_writes_judge_verdict_when_judge_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _stub_out_the_extract_fill_build_pipeline(monkeypatch)

    calls: list[Any] = []

    def _fake_judge(original_png_path: Path, generated_png_path: Path, diff_png_path: Path) -> str:
        calls.append((original_png_path, generated_png_path, diff_png_path))
        return "verdict text"

    monkeypatch.setattr(compare_to_source, "judge_render_fidelity", _fake_judge)

    result = compare_fill_to_source(tmp_path / "irrelevant.pdf", tmp_path / "out", judge=True)

    assert len(calls) == 1
    assert result["judge_verdict"].read_text(encoding="utf-8") == "verdict text"


def _stub_libreoffice_side(monkeypatch: pytest.MonkeyPatch, source_pages, generated_pages) -> None:
    """No real LibreOffice/PDFs: filled.pdf is a marker path, rasterizing
    returns canned pages per side, and the layout metric returns a stub."""
    from docgen.samples.layout_metric import LayoutReport

    def _fake_render_filled_pdf(docx_path: Path, out_dir: Path) -> Path:
        pdf = out_dir / "filled.pdf"
        pdf.write_bytes(b"%PDF fake")
        return pdf

    monkeypatch.setattr(compare_to_source, "_render_filled_pdf", _fake_render_filled_pdf)
    monkeypatch.setattr(compare_to_source, "line_break_mismatches", lambda *a, **k: [])
    monkeypatch.setattr(
        compare_to_source, "rasterize_pdf_pages",
        lambda pdf_path, *a, **k: generated_pages if Path(pdf_path).name == "filled.pdf" else source_pages,
    )
    monkeypatch.setattr(
        compare_to_source, "measure_layout_fidelity",
        lambda *a, **k: LayoutReport(source_pages=len(source_pages), generated_pages=len(generated_pages), score=0.5),
    )


def test_libreoffice_renderer_diffs_page_by_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    # Source: 2 pages; generated: 3 pages (spilled). Page N must be diffed
    # against page N -- not against a stacked strip of the whole document
    # -- and the extra generated page against a blank page.
    from PIL import ImageStat

    _stub_out_the_extract_fill_build_pipeline(monkeypatch)

    def _page(band_top: int) -> Image.Image:
        page = Image.new("RGB", (100, 140), "white")
        page.paste((0, 0, 0), (10, band_top, 90, band_top + 20))
        return page

    source_pages = [_page(10), _page(60)]
    generated_pages = [_page(10), _page(60), _page(100)]
    _stub_libreoffice_side(monkeypatch, source_pages, generated_pages)

    result = compare_fill_to_source(tmp_path / "irrelevant.pdf", tmp_path / "out", renderer="libreoffice", page_index=1)

    assert len(result["diff_pages"]) == 3
    assert "page count differs" in capsys.readouterr().out

    def _red_excess(path: Path) -> float:
        with Image.open(path) as image:
            red, green, _ = ImageStat.Stat(image.convert("RGB")).mean
        return red - green

    # Matching pages are clean; the extra generated page lights up.
    assert _red_excess(result["diff_pages"][0]) < 1.0
    assert _red_excess(result["diff_pages"][1]) < 1.0
    assert _red_excess(result["diff_pages"][2]) > 2.0
    # The top-level diff/original are the --page-index pair.
    assert result["diff_png"].read_bytes() == result["diff_pages"][1].read_bytes()
    assert result["original_png"].read_bytes() == result["original_pages"][1].read_bytes()
    with Image.open(result["generated_png"]) as stacked:
        assert stacked.height > 3 * 140  # all three real generated pages
    assert '"score": 0.5' in result["layout_metrics"].read_text(encoding="utf-8")


def test_image_source_is_extracted_by_vision_and_diffed_against_the_image_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    # A .jpg source has no PDF: it is extracted as a screenshot through the
    # vision backend, the image itself is the source page, and the score
    # comes from page images.
    from docgen.samples.layout_metric import LayoutReport

    _stub_out_the_extract_fill_build_pipeline(monkeypatch)
    extract_calls: list[Any] = []
    monkeypatch.setattr(
        compare_to_source, "extract_template",
        lambda *a, **k: extract_calls.append((a, k)) or SimpleNamespace(pages=[]),
    )
    source_jpg = tmp_path / "scan.jpg"
    source_image = Image.new("RGB", (100, 140), "white")
    source_image.paste((0, 0, 0), (10, 10, 90, 30))
    source_image.save(source_jpg)
    _stub_libreoffice_side(monkeypatch, [], [source_image.copy()])
    image_scored: list[Any] = []
    monkeypatch.setattr(
        compare_to_source, "measure_image_layout_fidelity",
        lambda sources, generated_pdf: image_scored.append(sources) or LayoutReport(1, 1, 0.9),
    )

    result = compare_fill_to_source(source_jpg, tmp_path / "out", renderer="libreoffice", vision_backend="llm_vision")

    (args, kwargs), = extract_calls
    assert args[0] is None and kwargs["screenshots"] == [source_jpg]
    assert kwargs["vision_backend_name"] == "llm_vision"
    assert len(image_scored) == 1 and image_scored[0][0].size == (100, 140)
    assert result["original_png"].exists() and result["diff_png"].exists()
    assert '"score": 0.9' in result["layout_metrics"].read_text(encoding="utf-8")
    assert "scan with no text layer" in capsys.readouterr().out


def test_image_source_without_a_vision_backend_fails_fast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _stub_out_the_extract_fill_build_pipeline(monkeypatch)
    source_jpg = tmp_path / "scan.jpg"
    Image.new("RGB", (10, 10), "white").save(source_jpg)
    with pytest.raises(ValueError, match="--vision-backend llm_vision"):
        compare_fill_to_source(source_jpg, tmp_path / "out", renderer="libreoffice")


def test_libreoffice_renderer_rejects_out_of_range_page_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _stub_out_the_extract_fill_build_pipeline(monkeypatch)
    _stub_libreoffice_side(monkeypatch, [Image.new("RGB", (10, 10), "white")], [Image.new("RGB", (10, 10), "white")])
    with pytest.raises(ValueError, match="out of range"):
        compare_fill_to_source(tmp_path / "irrelevant.pdf", tmp_path / "out", renderer="libreoffice", page_index=3)
