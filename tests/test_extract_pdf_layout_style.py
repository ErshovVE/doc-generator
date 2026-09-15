from __future__ import annotations

from docgen.extract.pdf_layout import (
    _color_from_non_stroking,
    _line_to_block,
    _normalize_font_name,
)


def _word(text: str, size: float = 12.0, fontname: str = "ABCDEF+TimesNewRomanPSMT", color=(0.0,)):
    return {
        "text": text, "x0": 0.0, "x1": 10.0, "top": 0.0, "bottom": 10.0,
        "size": size, "fontname": fontname, "non_stroking_color": color,
    }


def test_normalize_font_name_maps_known_pdf_fonts():
    assert _normalize_font_name("ABCDEF+TimesNewRomanPSMT") == "Times New Roman"
    assert _normalize_font_name("ArialMT") == "Arial"
    assert _normalize_font_name("Helvetica-Bold") == "Arial"
    assert _normalize_font_name("Calibri") == "Calibri"


def test_normalize_font_name_returns_none_for_unknown_font():
    assert _normalize_font_name("SomeObscureEmbeddedFont") is None
    assert _normalize_font_name(None) is None


def test_color_from_non_stroking_handles_grayscale():
    assert _color_from_non_stroking((0.0,)) == (0, 0, 0)
    assert _color_from_non_stroking((1.0,)) == (255, 255, 255)


def test_color_from_non_stroking_handles_rgb():
    assert _color_from_non_stroking((1.0, 0.0, 0.0)) == (255, 0, 0)


def test_color_from_non_stroking_handles_cmyk():
    # pure black in CMYK
    assert _color_from_non_stroking((0.0, 0.0, 0.0, 1.0)) == (0, 0, 0)


def test_color_from_non_stroking_handles_none():
    assert _color_from_non_stroking(None) is None


def test_line_to_block_recovers_font_size_bold_italic_color():
    line = [_word("Дата:", size=14.0, fontname="ABCDEF+TimesNewRomanPS-BoldMT")]
    block = _line_to_block(line, page_index=0, modal_size=11.0)
    assert block.font_name == "Times New Roman"
    assert block.font_size_pt == 14.0
    assert block.bold is True
    assert block.italic is False
    assert block.color_rgb == (0, 0, 0)


def test_line_to_block_recovers_italic():
    line = [_word("примечание", size=10.0, fontname="ABCDEF+TimesNewRomanPS-ItalicMT")]
    block = _line_to_block(line, page_index=0, modal_size=11.0)
    assert block.italic is True
    assert block.bold is False


def test_line_to_block_majority_vote_across_mixed_words():
    # Mostly plain, one bold word -- block-level bold should reflect the
    # majority (any() makes it True too, matching _is_heading_line's own
    # any()-based bold check; font_name/size still take the modal value).
    line = [
        _word("обычный", fontname="TimesNewRomanPSMT"),
        _word("текст", fontname="TimesNewRomanPSMT"),
        _word("жирный", fontname="TimesNewRomanPS-BoldMT"),
    ]
    block = _line_to_block(line, page_index=0, modal_size=11.0)
    assert block.font_name == "Times New Roman"
    assert block.bold is True
