from __future__ import annotations

from docgen.builder import build_docx
from docgen.content.base import ContentBlock
from docgen.samples.preview import (
    _font_family_css,
    _inject_paragraph_styling,
    _page_box_css,
    _preserve_blank_run_whitespace,
    _px_from_pt,
)
from docgen.style import RandomStyleConfig, StyleSampler


def test_preserve_blank_run_whitespace_converts_spaces_inside_u_tags():
    html = "<p><u>     </u></p>"
    result = _preserve_blank_run_whitespace(html)
    assert result == "<p><u>" + " " * 5 + "</u></p>"


def test_preserve_blank_run_whitespace_leaves_other_text_alone():
    html = "<p>some  spaced   text</p><u>x</u>"
    assert _preserve_blank_run_whitespace(html) == html


def test_font_family_css_maps_known_fonts():
    assert "Times New Roman" in _font_family_css("Times New Roman")
    assert "serif" in _font_family_css("Times New Roman")
    assert "sans-serif" in _font_family_css("Arial")


def test_font_family_css_none_for_no_font():
    assert _font_family_css(None) is None


def test_px_from_pt_conversion():
    assert _px_from_pt(72.0) == 96.0  # 1 inch


def test_page_box_css_reads_real_section_margins(tmp_path):
    block = ContentBlock(type="paragraph", text="hello")
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    docx = build_docx([block], sampler)
    docx_path = tmp_path / "doc.docx"
    docx.save(str(docx_path))

    box = _page_box_css(docx_path)
    assert set(box) == {"page_width_px", "margin_top_px", "margin_bottom_px", "margin_left_px", "margin_right_px"}
    assert all(v > 0 for v in box.values())


def test_inject_paragraph_styling_sets_alignment_and_font_size(tmp_path):
    block = ContentBlock(type="paragraph", text="ЗАЯВЛЕНИЕ", alignment="center", font_size_pt=14.0, font_name="Times New Roman")
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    docx = build_docx([block], sampler)
    docx_path = tmp_path / "doc.docx"
    docx.save(str(docx_path))

    html = "<p>ЗАЯВЛЕНИЕ</p>"
    result = _inject_paragraph_styling(html, docx_path)
    assert "text-align:center" in result
    assert "font-size:14.0pt" in result


def test_inject_paragraph_styling_bails_out_on_paragraph_count_mismatch(tmp_path):
    block = ContentBlock(type="paragraph", text="one paragraph only")
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    docx = build_docx([block], sampler)
    docx_path = tmp_path / "doc.docx"
    docx.save(str(docx_path))

    html = "<p>a</p><p>b</p><p>c</p>"  # 3 tags, but the .docx has 1 paragraph
    assert _inject_paragraph_styling(html, docx_path) == html
