from __future__ import annotations

import pytest

from docgen.extract.pdf_layout import (
    _collect_blank_bars,
    _color_from_non_stroking,
    _detect_alignment,
    _line_to_block,
    _match_page_size_name,
    _normalize_font_name,
    _text_margins,
    compute_page_geometry,
)
from docgen.extract.schema import TemplateBlock, TemplatePage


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
    block = _line_to_block(line, page_index=0, modal_size=11.0, left_margin=0.0, right_edge=600.0)
    assert block.font_name == "Times New Roman"
    assert block.font_size_pt == 14.0
    assert block.bold is True
    assert block.italic is False
    assert block.color_rgb == (0, 0, 0)


def test_line_to_block_recovers_italic():
    line = [_word("примечание", size=10.0, fontname="ABCDEF+TimesNewRomanPS-ItalicMT")]
    block = _line_to_block(line, page_index=0, modal_size=11.0, left_margin=0.0, right_edge=600.0)
    assert block.italic is True
    assert block.bold is False


def test_text_margins_from_min_x0_and_max_x1():
    lines = [[_word("full", size=11.0)], [_word("short", size=11.0)]]
    lines[0][0]["x0"], lines[0][0]["x1"] = 56.6, 552.9
    lines[1][0]["x0"], lines[1][0]["x1"] = 400.0, 480.0
    assert _text_margins(lines) == (56.6, 552.9)


def test_detect_alignment_right_for_indented_block_flush_to_right_margin():
    # Mirrors the real "Директору / ФБУ Ивановская ЛСЭ / ..." address
    # block: heavily indented on the left, but every line's right edge
    # lands on the same right margin as the page's full-width paragraphs.
    assert _detect_alignment(x0=488.7, x1=553.1, left_margin=56.6, right_edge=552.9) == "right"


def test_detect_alignment_center_for_short_centered_line():
    # Mirrors "ЗАЯВЛЕНИЕ": short, centered on the body's own width.
    assert _detect_alignment(x0=260.8, x1=348.8, left_margin=56.6, right_edge=552.9) == "center"


def test_detect_alignment_none_for_a_normal_full_width_paragraph():
    assert _detect_alignment(x0=56.6, x1=552.9, left_margin=56.6, right_edge=552.9) is None


def test_detect_alignment_none_for_an_indented_label_not_flush_right():
    # "телефон:" -- indented, but its right edge stops well short of the
    # page's right margin, so it isn't a right-aligned block either.
    assert _detect_alignment(x0=240.4, x1=297.0, left_margin=56.6, right_edge=552.9) is None


def test_collect_blank_bars_filters_thin_wide_rects_only():
    from types import SimpleNamespace

    rects = [
        {"x0": 302.6, "x1": 552.9, "top": 152.4, "bottom": 152.9},  # a real blank bar
        {"x0": 10.0, "x1": 15.0, "top": 100.0, "bottom": 100.4},  # too narrow -- not a blank
        {"x0": 0.0, "x1": 600.0, "top": 50.0, "bottom": 70.0},  # too tall -- a filled box, not a rule
    ]
    page = SimpleNamespace(rects=rects, lines=[])
    bars = _collect_blank_bars(page)
    assert len(bars) == 1
    assert bars[0]["x0"] == 302.6 and bars[0]["x1"] == 552.9


def test_collect_blank_bars_also_reads_zero_height_lines():
    # Regression: a real form (a Japan visa application, confirmed by
    # opening its PDF directly) draws EVERY one of its fill-in blanks as
    # a true zero-height `page.lines` segment, not a thin `page.rects`
    # rectangle -- scanning only page.rects silently dropped every single
    # blank on that form instead of merging/simplifying them like the
    # deliberate compound-line handling elsewhere in this file.
    from types import SimpleNamespace

    lines = [
        {"x0": 210.5, "x1": 550.1, "top": 221.6, "bottom": 221.6},  # a real zero-height blank
        {"x0": 10.0, "x1": 15.0, "top": 100.0, "bottom": 100.0},  # too narrow -- not a blank
    ]
    page = SimpleNamespace(rects=[], lines=lines)
    bars = _collect_blank_bars(page)
    assert len(bars) == 1
    assert bars[0]["x0"] == 210.5 and bars[0]["x1"] == 550.1


def test_line_to_block_majority_vote_across_mixed_words():
    # Mostly plain, one bold word -- block-level bold should reflect the
    # majority (any() makes it True too, matching _is_heading_line's own
    # any()-based bold check; font_name/size still take the modal value).
    line = [
        _word("обычный", fontname="TimesNewRomanPSMT"),
        _word("текст", fontname="TimesNewRomanPSMT"),
        _word("жирный", fontname="TimesNewRomanPS-BoldMT"),
    ]
    block = _line_to_block(line, page_index=0, modal_size=11.0, left_margin=0.0, right_edge=600.0)
    assert block.font_name == "Times New Roman"
    assert block.bold is True


def test_match_page_size_name_recognizes_a4_either_orientation():
    assert _match_page_size_name(595.28, 841.89) == "A4"
    assert _match_page_size_name(841.89, 595.28) == "A4"


def test_match_page_size_name_recognizes_letter():
    assert _match_page_size_name(612.0, 792.0) == "Letter"


def test_match_page_size_name_none_for_unrecognized_size():
    assert _match_page_size_name(500.0, 500.0) is None


def test_compute_page_geometry_sets_orientation_and_size_name():
    page = TemplatePage(index=0, width_pt=595.28, height_pt=841.89, dpi=200)
    compute_page_geometry(page, [])
    assert page.orientation == "portrait"
    assert page.page_size_name == "A4"


def test_compute_page_geometry_landscape():
    page = TemplatePage(index=0, width_pt=841.89, height_pt=595.28, dpi=200)
    compute_page_geometry(page, [])
    assert page.orientation == "landscape"


def test_compute_page_geometry_margins_from_content_bbox():
    page = TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)
    blocks = [
        TemplateBlock(type="paragraph", page_index=0, text="a", bbox=(56.6, 58.4, 552.9, 72.4)),
        TemplateBlock(type="paragraph", page_index=0, text="b", bbox=(100.0, 700.0, 500.0, 720.0)),
    ]
    compute_page_geometry(page, blocks)
    assert page.margin_left_pt == pytest.approx(56.6)
    assert page.margin_top_pt == pytest.approx(58.4)
    assert page.margin_right_pt == pytest.approx(595.0 - 552.9)
    assert page.margin_bottom_pt == pytest.approx(842.0 - 720.0)


def test_compute_page_geometry_leaves_margins_none_with_no_blocks():
    page = TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)
    compute_page_geometry(page, [])
    assert page.margin_left_pt is None
    assert page.margin_top_pt is None


def test_detect_left_indent_for_an_indented_left_aligned_line():
    from docgen.extract.pdf_layout import _detect_left_indent

    # Mirrors "от" in the real form this was tuned against: indented well
    # past the margin, but not right-aligned or centered.
    assert _detect_left_indent(x0=283.0, left_margin=56.6, alignment=None) == pytest.approx(226.4, abs=0.1)


def test_detect_left_indent_none_below_threshold():
    from docgen.extract.pdf_layout import _detect_left_indent

    # sub-point jitter is glyph-bbox noise; a few points is real layout
    # (e.g. a borderless table's cell padding), in either direction
    assert _detect_left_indent(x0=57.2, left_margin=56.6, alignment=None) is None
    assert _detect_left_indent(x0=60.0, left_margin=56.6, alignment=None) == pytest.approx(3.4)
    assert _detect_left_indent(x0=51.3, left_margin=56.8, alignment=None) == pytest.approx(-5.5)


def test_detect_left_indent_none_when_alignment_already_set():
    from docgen.extract.pdf_layout import _detect_left_indent

    assert _detect_left_indent(x0=488.7, left_margin=56.6, alignment="right") is None


def test_line_to_block_sets_left_indent_for_an_indented_label():
    line = [_word("от", size=14.0, fontname="TimesNewRomanPSMT")]
    line[0]["x0"], line[0]["x1"] = 283.0, 297.0
    block = _line_to_block(line, page_index=0, modal_size=11.0, left_margin=56.6, right_edge=552.9)
    assert block.alignment is None
    assert block.left_indent_pt == pytest.approx(226.4, abs=0.1)


def test_assign_space_before_tight_lines_get_the_source_pitch_as_exact_line_height():
    # 12pt top-to-top at 11pt text: tighter than the default 1.2x line
    # height, so both lines get exactly that pitch and no extra space.
    from docgen.extract.pdf_layout import _assign_space_before

    blocks = [
        TemplateBlock(type="paragraph", page_index=0, text="a", bbox=(56.6, 58.4, 552.9, 69.4)),
        TemplateBlock(type="paragraph", page_index=0, text="b", bbox=(56.6, 70.4, 552.9, 81.4)),
    ]
    _assign_space_before(blocks)
    assert blocks[0].space_before_pt == 0.0  # first block sits right at the top margin
    assert blocks[0].line_pitch_pt == pytest.approx(12.0)
    assert blocks[1].line_pitch_pt == pytest.approx(12.0)
    assert blocks[1].space_before_pt == 0.0


def test_assign_space_before_real_gap_for_a_field_separator():
    # 31.3pt top-to-top at 11pt: one exact 13.2pt line, then the rest as
    # space -- no snapping, no font-metric guess (see _assign_space_before).
    from docgen.extract.pdf_layout import _assign_space_before

    blocks = [
        TemplateBlock(type="paragraph", page_index=0, text="a", bbox=(56.6, 307.9, 278.8, 318.9)),
        TemplateBlock(type="paragraph", page_index=0, text="b", bbox=(56.6, 339.2, 154.6, 350.2)),
    ]
    _assign_space_before(blocks)
    assert blocks[0].line_pitch_pt == pytest.approx(13.2)
    assert blocks[1].space_before_pt == pytest.approx(31.3 - 13.2, abs=0.1)


def test_assign_space_before_counts_half_a_table_rule_on_each_side():
    # A table's bbox sits on its rules' centers, but the rendered table box
    # extends half a rule past them: 1pt rules -> 0.5pt above and below.
    from docgen.extract.pdf_layout import _TABLE_SPACER_PT, _assign_space_before

    text_above = TemplateBlock(type="paragraph", page_index=0, text="a", bbox=(56.8, 103.3, 409.5, 114.3))
    table = TemplateBlock(type="table", page_index=0, bbox=(51.3, 120.7, 533.2, 255.7),
                          table_border_style="full", table_border_width_pt=1.0)
    text_below = TemplateBlock(type="paragraph", page_index=0, text="b", bbox=(56.8, 262.8, 228.0, 273.8))
    _assign_space_before([text_above, table, text_below])
    unruled_above = TemplateBlock(type="paragraph", page_index=0, text="a", bbox=(56.8, 103.3, 409.5, 114.3))
    unruled = TemplateBlock(type="table", page_index=0, bbox=(51.3, 120.7, 533.2, 255.7), table_border_style="none")
    unruled_below = TemplateBlock(type="paragraph", page_index=0, text="b", bbox=(56.8, 262.8, 228.0, 273.8))
    _assign_space_before([unruled_above, unruled, unruled_below])

    assert table.space_before_pt == pytest.approx(unruled.space_before_pt - 0.5, abs=0.1)
    assert text_below.space_before_pt == pytest.approx(unruled_below.space_before_pt - 0.5, abs=0.1)
    assert unruled_below.space_before_pt > _TABLE_SPACER_PT


def test_extract_page_blocks_merges_multiple_same_row_blanks_into_one():
    # A compound line like "«___» ________ 20__ г.    ______" has several
    # short blank bars on the same row (day/month/year/signature) --
    # previously only the widest was attached and the rest fell through to
    # ugly standalone blank rows underneath; they should all merge into one
    # combined trailing blank on the original line instead.
    from types import SimpleNamespace

    from docgen.extract.pdf_layout import extract_page_blocks

    words = [
        {"text": "«", "x0": 56.6, "x1": 65.2, "top": 650.4, "bottom": 664.5, "size": 14.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "»", "x0": 199.8, "x1": 208.0, "top": 650.4, "bottom": 664.5, "size": 14.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "20", "x0": 219.3, "x1": 232.0, "top": 650.4, "bottom": 664.5, "size": 14.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "г.", "x0": 247.6, "x1": 256.9, "top": 650.4, "bottom": 664.5, "size": 14.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
    ]
    rects = [
        {"x0": 65.2, "x1": 93.5, "top": 664.8, "bottom": 665.3},
        {"x0": 107.7, "x1": 199.8, "top": 664.8, "bottom": 665.3},
        {"x0": 219.3, "x1": 247.6, "top": 664.8, "bottom": 665.3},
        {"x0": 367.0, "x1": 552.9, "top": 664.8, "bottom": 665.3},
    ]
    page = SimpleNamespace(
        find_tables=lambda: [],
        extract_words=lambda extra_attrs=None: words,
        images=[],
        rects=rects,
        lines=[],
    )
    blocks = extract_page_blocks(page, page_index=0)
    date_block = next(b for b in blocks if b.text and "20" in b.text)
    assert date_block.trailing_blank_width_pt == pytest.approx(28.3 + 92.1 + 28.3 + 185.9, abs=0.5)
    # no leftover standalone blank rows from this line's own bars
    assert not any(b.text == "" for b in blocks)


def test_extract_page_blocks_ignores_table_border_rules_as_blanks(monkeypatch):
    # Regression: a bordered table's own horizontal row rules are exactly
    # as thin/wide as a fill-in blank, and used to come out as one extra
    # standalone "______" paragraph per rule after the table block.
    from types import SimpleNamespace

    from docgen.extract import pdf_layout
    from docgen.extract.pdf_layout import extract_page_blocks

    table = SimpleNamespace(bbox=(56.0, 100.0, 540.0, 180.0))
    monkeypatch.setattr(
        pdf_layout, "_table_to_block",
        lambda tbl, page_index, page: TemplateBlock(type="table", page_index=page_index, bbox=tuple(tbl.bbox)),
    )
    words = [
        {"text": "Label:", "x0": 56.0, "x1": 90.0, "top": 250.0, "bottom": 262.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
    ]
    table_rules = [{"x0": 56.0, "x1": 540.0, "top": y, "bottom": y + 0.5} for y in (99.8, 120.0, 140.0, 160.0, 179.9)]
    real_blank = {"x0": 95.0, "x1": 300.0, "top": 262.5, "bottom": 263.0}
    page = SimpleNamespace(
        find_tables=lambda: [table],
        extract_words=lambda extra_attrs=None: words,
        images=[],
        rects=[],
        lines=table_rules + [real_blank],
    )
    blocks = extract_page_blocks(page, page_index=0)
    assert [b.type for b in blocks] == ["table", "paragraph"]
    assert not any(b.text == "" for b in blocks)
    # the real blank outside the table still attaches to its label
    assert blocks[1].trailing_blank_width_pt == pytest.approx(205.0, abs=0.5)


def test_extract_page_blocks_rejects_a_bar_that_starts_before_the_line_begins():
    # Regression: a blank-bar grid row (e.g. one of several repeating rows
    # under a DIFFERENT, earlier line) can land within the vertical
    # attach-tolerance above an unrelated, more-indented line without
    # actually being that line's trailing blank -- if its left edge sits
    # well before the line's own left edge, it must not attach (it
    # previously inflated a caption's rendered width by 200+pt, wrapping a
    # line that fit on one row in the source PDF onto two in the .docx).
    from types import SimpleNamespace

    from docgen.extract.pdf_layout import extract_page_blocks

    words = [
        {"text": "(caption)", "x0": 317.8, "x1": 400.0, "top": 179.0, "bottom": 189.0, "size": 10.0, "fontname": "TimesNewRomanPS-ItalicMT", "non_stroking_color": (0.0,)},
    ]
    rects = [
        # starts at x0=302.6 -- BEFORE the line's own x0=317.8 -- an
        # unrelated grid-row bar, not this line's trailing blank.
        {"x0": 302.6, "x1": 552.9, "top": 189.4, "bottom": 189.9},
    ]
    page = SimpleNamespace(
        find_tables=lambda: [],
        extract_words=lambda extra_attrs=None: words,
        images=[],
        rects=rects,
        lines=[],
    )
    blocks = extract_page_blocks(page, page_index=0)
    caption_block = next(b for b in blocks if b.text == "(caption)")
    assert caption_block.trailing_blank_width_pt is None
    # the bar becomes its own standalone blank row instead of being dropped
    assert any(b.text == "" and b.trailing_blank_width_pt is not None for b in blocks)


def test_extract_page_blocks_indents_a_standalone_blank_under_an_indented_label():
    # A second blank row under an indented label ("от ______" followed by
    # a bare continuation underline on the next line) previously always
    # rendered flush against the page's left margin, splitting what should
    # look like one continuous indented field -- it should instead pick up
    # the same left-indent its own x-position implies.
    from types import SimpleNamespace

    from docgen.extract.pdf_layout import extract_page_blocks

    words = [
        {"text": "Body", "x0": 56.6, "x1": 90.0, "top": 50.0, "bottom": 64.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
    ]
    rects = [
        # Far below the body line (no line close enough above to attach to),
        # indented well past the 56.6pt left margin.
        {"x0": 302.6, "x1": 552.9, "top": 664.8, "bottom": 665.3},
    ]
    page = SimpleNamespace(
        find_tables=lambda: [],
        extract_words=lambda extra_attrs=None: words,
        images=[],
        rects=rects,
        lines=[],
    )
    blocks = extract_page_blocks(page, page_index=0)
    standalone_blank = next(b for b in blocks if b.text == "")
    assert standalone_blank.left_indent_pt == pytest.approx(246.0, abs=0.1)


def test_extract_page_blocks_merges_a_same_row_right_aligned_label_pair():
    # A resume's "JSC GREENATOM ... Moscow, Russia" (label left, location
    # flush to the page's right margin, on ONE visual row in the source)
    # lands as two unrelated same-y-band fragments after column-gap
    # splitting -- left unmerged, each becomes its own paragraph, so the
    # pair renders as two stacked lines at the wrong position instead of
    # one line, and (repeated across a whole resume) adds enough extra
    # paragraph lines to spill a one-page source onto two.
    from types import SimpleNamespace

    from docgen.extract.pdf_layout import extract_page_blocks

    words = [
        {"text": "JSC", "x0": 56.6, "x1": 90.0, "top": 100.0, "bottom": 112.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "GREENATOM", "x0": 92.0, "x1": 150.0, "top": 100.0, "bottom": 112.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "Moscow,", "x0": 490.0, "x1": 525.0, "top": 100.0, "bottom": 112.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "Russia", "x0": 527.0, "x1": 552.9, "top": 100.0, "bottom": 112.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
    ]
    page = SimpleNamespace(
        find_tables=lambda: [],
        extract_words=lambda extra_attrs=None: words,
        images=[],
        rects=[],
        lines=[],
    )
    blocks = extract_page_blocks(page, page_index=0)

    assert len(blocks) == 1
    assert blocks[0].text == "JSC GREENATOM\tMoscow, Russia"
    assert blocks[0].right_tab_stop_pt == pytest.approx(552.9, abs=0.1)
    assert blocks[0].alignment is None  # the merged block itself stays left-anchored


def test_extract_page_blocks_does_not_merge_two_left_aligned_lines():
    # Two ordinary same-row fragments where neither is flagged
    # right-aligned must NOT become a right-flush pair (right_tab_stop_pt);
    # they are one row joined by a LEFT tab stop at the second fragment's
    # own x (_merge_row_fragments), not two blocks stacked one under the
    # other as they used to be.
    from types import SimpleNamespace

    from docgen.extract.pdf_layout import extract_page_blocks

    words = [
        {"text": "Left", "x0": 56.6, "x1": 90.0, "top": 100.0, "bottom": 112.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "column", "x0": 92.0, "x1": 150.0, "top": 100.0, "bottom": 112.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "Right", "x0": 300.0, "x1": 340.0, "top": 100.0, "bottom": 112.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "column", "x0": 342.0, "x1": 400.0, "top": 100.0, "bottom": 112.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        # A separate, unrelated full-width row -- without this, a 2-fragment
        # page's own right_edge (from _text_margins) trivially equals
        # "Right column"'s own x1, making it *look* right-aligned by
        # definition rather than by any real signal. A genuine multi-row
        # page's right_edge comes from many rows, not the one under test.
        {"text": "wide", "x0": 56.6, "x1": 552.9, "top": 130.0, "bottom": 142.0, "size": 12.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
    ]
    page = SimpleNamespace(
        find_tables=lambda: [],
        extract_words=lambda extra_attrs=None: words,
        images=[],
        rects=[],
        lines=[],
    )
    blocks = extract_page_blocks(page, page_index=0)

    row1 = [b for b in blocks if b.bbox[1] == 100.0]
    assert len(row1) == 1
    assert row1[0].text == "Left column\tRight column"
    assert row1[0].tab_stops_pt == [300.0]
    assert row1[0].right_tab_stop_pt is None


def test_group_words_into_lines_splits_unrelated_columns():
    from docgen.extract.pdf_layout import _group_words_into_lines

    # Mirrors the real utility-bill receipt this was tuned against:
    # "ЕРШОВА" (left column, x1=95.8) and "Расчетный" (right column,
    # x0=350.8) landed in the same y-band and were silently concatenated
    # into one garbled string before this fix.
    words = [
        {"text": "ЕРШОВА", "x0": 50.4, "x1": 95.8, "top": 73.9, "bottom": 86.9, "size": 13.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "Расчетный", "x0": 350.8, "x1": 390.6, "top": 73.8, "bottom": 86.8, "size": 13.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
    ]
    lines = _group_words_into_lines(words, blank_bars=[])
    assert len(lines) == 2
    assert lines[0][0]["text"] == "ЕРШОВА"
    assert lines[1][0]["text"] == "Расчетный"


def test_group_words_into_lines_keeps_a_compound_line_together_when_blanks_fill_the_gaps():
    from docgen.extract.pdf_layout import _group_words_into_lines

    # Mirrors the real "«___» ________ 20__ г.        _____" date line --
    # huge word-to-word gaps (up to 183pt), but each one is a genuine
    # inline blank (a fill-in rule), not a second column -- must stay one
    # line, not get shredded into fragments by _COLUMN_GAP_MIN_PT alone.
    words = [
        {"text": "«", "x0": 56.6, "x1": 63.7, "top": 650.4, "bottom": 664.5, "size": 14.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "»", "x0": 93.6, "x1": 100.6, "top": 650.4, "bottom": 664.5, "size": 14.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "20", "x0": 205.2, "x1": 219.4, "top": 650.4, "bottom": 664.5, "size": 14.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
        {"text": "г.", "x0": 247.6, "x1": 256.9, "top": 650.4, "bottom": 664.5, "size": 14.0, "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)},
    ]
    blank_bars = [
        {"x0": 65.2, "x1": 93.5, "top": 664.8, "bottom": 665.3},
        {"x0": 107.7, "x1": 199.8, "top": 664.8, "bottom": 665.3},
        {"x0": 219.3, "x1": 247.6, "top": 664.8, "bottom": 665.3},
    ]
    lines = _group_words_into_lines(words, blank_bars)
    assert len(lines) == 1
    assert [w["text"] for w in lines[0]] == ["«", "»", "20", "г."]


def test_compute_page_geometry_clamps_negative_margins_to_zero():
    # A real PDF's content can extend right up to, or fractionally past,
    # the nominal page edge (a wide table, rounding) -- content_x1 beyond
    # page.width_pt must not produce a negative margin_right_pt, which
    # crashes python-docx outright when fed to section.right_margin.
    page = TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)
    blocks = [
        TemplateBlock(type="table", page_index=0, bbox=(10.0, 10.0, 620.0, 850.0)),
    ]
    compute_page_geometry(page, blocks)
    assert page.margin_right_pt == 0.0
    assert page.margin_bottom_pt == 0.0
    assert page.margin_left_pt == 10.0
    assert page.margin_top_pt == 10.0


def test_compute_page_geometry_caps_trailing_margins_on_a_short_page():
    # Regression: a page whose content only fills its top part (a short
    # letter) used to get margin_bottom ~= the whole empty rest of the
    # page, shrinking the .docx text area to a sliver.
    page = TemplatePage(index=0, width_pt=612.0, height_pt=792.0, dpi=150)
    blocks = [TemplateBlock(type="paragraph", page_index=0, text="short", bbox=(84.6, 73.8, 300.0, 163.2))]
    compute_page_geometry(page, blocks)
    assert page.margin_top_pt == pytest.approx(73.8)
    assert page.margin_left_pt == pytest.approx(84.6)
    assert page.margin_bottom_pt == pytest.approx(792.0 * 0.15, abs=0.1)
    # capped at the left margin too (never wider than it), which is tighter here
    assert page.margin_right_pt == pytest.approx(84.6, abs=0.1)


def _checkbox_page(rects, words, lines=(), curves=()):
    from types import SimpleNamespace

    return SimpleNamespace(
        find_tables=lambda: [],
        extract_words=lambda extra_attrs=None: list(words),
        images=[], rects=list(rects), lines=list(lines), curves=list(curves),
    )


def _plain_word(text, x0, x1, top=100.0, bottom=111.0):
    return {"text": text, "x0": x0, "x1": x1, "top": top, "bottom": bottom, "size": 11.0,
            "fontname": "TimesNewRomanPSMT", "non_stroking_color": (0.0,)}


def test_checkboxes_become_glyphs_in_line_text_and_checkbox_slots():
    # "☐ Мужской ☒ Женский": the second box has an "X" glyph inside it,
    # which is consumed as its checked state rather than kept as text.
    from docgen.extract.classify import classify_text
    from docgen.extract.pdf_layout import extract_page_blocks

    rects = [
        {"x0": 60.0, "x1": 69.0, "top": 101.0, "bottom": 110.0, "fill": False},
        {"x0": 140.0, "x1": 149.0, "top": 101.0, "bottom": 110.0, "fill": False},
    ]
    words = [
        _plain_word("Мужской", 72.0, 120.0),
        _plain_word("X", 141.5, 147.5, 101.5, 109.5),
        _plain_word("Женский", 152.0, 200.0),
    ]
    blocks = extract_page_blocks(_checkbox_page(rects, words), page_index=0)
    # the ~20pt gap before the second option becomes a tab to its real x
    assert [b.text for b in blocks] == ["☐ Мужской\t☒ Женский"]
    assert blocks[0].tab_stops_pt == [140.0]
    assert blocks[0].type == "paragraph"  # the pseudo-words must not make it a heading
    assert [s.kind for s in classify_text(blocks[0].text)] == ["checkbox", "checkbox"]


def test_checkbox_marks_filled_inner_square_and_ignores_its_own_outline():
    from docgen.extract.pdf_layout import extract_page_blocks

    rects = [
        {"x0": 60.0, "x1": 70.0, "top": 100.0, "bottom": 110.0, "fill": False},
        {"x0": 62.5, "x1": 67.5, "top": 102.5, "bottom": 107.5, "fill": True},  # inner fill = checked
        {"x0": 140.0, "x1": 150.0, "top": 100.0, "bottom": 110.0, "fill": False},
    ]
    outline = {"x0": 140.0, "x1": 150.0, "top": 100.0, "bottom": 110.0}  # box drawn again as a path
    words = [_plain_word("Да", 73.0, 90.0), _plain_word("Нет", 153.0, 175.0)]
    blocks = extract_page_blocks(_checkbox_page(rects, words, curves=[outline]), page_index=0)
    assert [b.text for b in blocks] == ["☒ Да\t☐ Нет"]


def test_small_square_inside_a_table_is_not_a_checkbox(monkeypatch):
    from types import SimpleNamespace

    from docgen.extract import pdf_layout
    from docgen.extract.pdf_layout import extract_page_blocks

    table = SimpleNamespace(bbox=(50.0, 90.0, 300.0, 130.0))
    monkeypatch.setattr(
        pdf_layout, "_table_to_block",
        lambda tbl, page_index, page: TemplateBlock(type="table", page_index=page_index, bbox=tuple(tbl.bbox)),
    )
    page = _checkbox_page([{"x0": 60.0, "x1": 69.0, "top": 101.0, "bottom": 110.0, "fill": False}], [])
    page.find_tables = lambda: [table]
    blocks = extract_page_blocks(page, page_index=0)
    assert [b.type for b in blocks] == ["table"]


def test_fill_rerolls_checkbox_state():
    from docgen.extract.classify import classify_text
    from docgen.fill.pipeline import fill_template
    from docgen.extract.schema import TemplateDocument

    text = " ".join(["☐"] * 40)
    doc = TemplateDocument(
        source_pdf="x.pdf", extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[TemplateBlock(type="paragraph", page_index=0, text=text, slots=classify_text(text))],
    )
    filled = fill_template(doc, seed=5).pop().text
    assert set(filled.split()) == {"☐", "☒"}
    assert fill_template(doc, seed=5).pop().text == filled  # reproducible per seed


def test_normalize_font_name_maps_clones_and_keeps_dejavu_pt():
    assert _normalize_font_name("ABCDEF+LiberationSerif-Bold") == "Times New Roman"
    assert _normalize_font_name("NimbusSans-Regular") == "Arial"
    assert _normalize_font_name("PTAstraSerif-Regular") == "Times New Roman"
    assert _normalize_font_name("ArialNarrow") == "Arial Narrow"
    assert _normalize_font_name("DejaVuSansMono") == "DejaVu Sans Mono"
    assert _normalize_font_name("DejaVu Serif") == "DejaVu Serif"
    assert _normalize_font_name("PTSans-Regular") == "PT Sans"
    assert _normalize_font_name("Carlito") == "Calibri"


def test_garbled_text_ratio_flags_broken_encodings_but_not_real_text():
    from docgen.extract.pdf_layout import garbled_text_ratio

    assert garbled_text_ratio("Договор аренды № 12 от 01.02.2024 г., ИНН 7707083893") < 0.05
    assert garbled_text_ratio("Café résumé naïve -- déjà vu, façade") < 0.3  # real accented Latin
    assert garbled_text_ratio("(cid:12)(cid:45)(cid:7) (cid:88)(cid:3)") > 0.9
    assert garbled_text_ratio("Ïðèâåò, ìèð! Äîãîâîð àðåíäû") > 0.5  # cp1251 read as Latin-1
    assert garbled_text_ratio(" ") > 0.9  # private-use glyphs
    assert garbled_text_ratio("") == 0.0


# A scan's broken OCR layer (АПП МСК_391 page 0 in data/): real Unicode
# letters, but shredded into lone characters -- no broken-encoding
# signature for garbled_text_ratio to catch.
_OCR_FRAGMENT_TEXT = "о т э Ф т Ф Ф Ф Ф о ь х Ё о хз о х т Ё х ь д с Ф Ф Ф о б з Б Б с Е о х о о " * 3


def test_ocr_fragment_ratio_flags_shredded_ocr_but_not_real_text():
    from docgen.extract.pdf_layout import ocr_fragment_ratio

    assert ocr_fragment_ratio(_OCR_FRAGMENT_TEXT) > 0.8
    # Even unusually preposition-dense Russian prose (6 of 16 words here;
    # the real-document maximum measured was 0.20) stays below the 0.5
    # threshold.
    prose = "Первичные документы сдал на проверку в отдел и с ними к бухгалтеру о сроках у нас " * 3
    assert ocr_fragment_ratio(prose) < 0.5
    # Table digits/punctuation are not letters and never count.
    assert ocr_fragment_ratio("1 2 3 4 5 6 7 8 9 № | - 1 2 3 4 5 6 7 8 9 " * 3) == 0.0
    # Too few words to judge -> no verdict.
    assert ocr_fragment_ratio("а б в") == 0.0


def test_text_layer_is_garbled_catches_shredded_ocr_layer():
    from types import SimpleNamespace

    from docgen.extract.pdf_layout import text_layer_is_garbled

    assert text_layer_is_garbled(SimpleNamespace(extract_text=lambda: _OCR_FRAGMENT_TEXT)) is True
    real = "Акт приема-передачи первичных документов по договору поставки от 06 августа " * 3
    assert text_layer_is_garbled(SimpleNamespace(extract_text=lambda: real)) is False


def test_garbled_page_goes_to_vision_backend_only_when_one_is_configured(capsys):
    from types import SimpleNamespace

    from docgen.extract.pipeline import _use_vision_for_garbled_page

    garbled = SimpleNamespace(extract_text=lambda: "(cid:1)(cid:2)(cid:3)(cid:4)(cid:5)")
    clean = SimpleNamespace(extract_text=lambda: "Обычный текст страницы договора")
    assert _use_vision_for_garbled_page(garbled, 0, "llm_vision") is True
    assert _use_vision_for_garbled_page(garbled, 0, "none") is False
    assert "garbled" in capsys.readouterr().out
    assert _use_vision_for_garbled_page(clean, 0, "llm_vision") is False


def _column_page(word_rows):
    from types import SimpleNamespace

    words = [_plain_word(text, x0, x1, top, top + 11.0) for text, x0, x1, top in word_rows]
    return SimpleNamespace(find_tables=lambda: [], extract_words=lambda extra_attrs=None: words,
                           images=[], rects=[], lines=[], curves=[])


def test_side_by_side_columns_are_detected_even_with_offset_baselines():
    # Right column lines sit 10pt lower than the left column's (independent
    # line flow), and the first row's left text runs to within ~16pt of the
    # right column -- below _COLUMN_GAP_MIN_PT, so only the column split
    # can separate them.
    from docgen.extract.pdf_layout import extract_page_blocks

    rows = [
        ("Получатель:", 90.0, 150.0, 98.5), ("Мария", 250.0, 290.0, 98.5), ("Период:", 306.0, 350.0, 98.5),
        ("Петровна", 90.0, 146.0, 113.2), ("ИНН", 306.0, 330.0, 123.2),
        ("Казань", 90.0, 140.0, 137.9), ("Р/с", 306.0, 325.0, 147.9),
        ("Лицевой", 90.0, 140.0, 162.6), ("Сумма", 306.0, 340.0, 172.6),
        ("Итого", 90.0, 120.0, 211.9), ("начислено", 125.0, 460.0, 211.9),
    ]
    blocks = extract_page_blocks(_column_page(rows), page_index=0)
    by_text = {b.text.split()[0]: b for b in blocks}
    assert by_text["Получатель:"].column == 0 and by_text["Период:"].column == 1
    assert by_text["ИНН"].column == 1 and by_text["ИНН"].column_x0_pt == pytest.approx(306.0)
    assert by_text["Петровна"].column == 0 and by_text["Петровна"].column_x0_pt == pytest.approx(90.0)
    assert by_text["Итого"].column is None  # full-width line after the region
    # each column's spacing is measured within its own column
    assert by_text["ИНН"].space_before_pt == pytest.approx(123.2 - (98.5 + 13.2), abs=0.2)


def test_an_indented_block_without_text_beside_it_is_not_a_column():
    from docgen.extract.pdf_layout import extract_page_blocks

    rows = [("Основной", 90.0, 460.0, 100.0)] + [
        (f"Подпись{i}", 320.0, 400.0, 130.0 + 25.0 * i) for i in range(4)
    ]
    blocks = extract_page_blocks(_column_page(rows), page_index=0)
    assert all(b.column is None for b in blocks)


def test_label_and_checkbox_options_stay_one_line_across_wide_gaps():
    # "Пол:" is ~125pt left of its first option -- far past
    # _COLUMN_GAP_MIN_PT -- but a gap before a checkbox is never a column
    # split; it becomes a tab to the option's own x.
    from docgen.extract.pdf_layout import extract_page_blocks

    rects = [
        {"x0": 220.0, "x1": 229.0, "top": 101.0, "bottom": 110.0, "fill": False},
        {"x0": 340.0, "x1": 349.0, "top": 101.0, "bottom": 110.0, "fill": False},
    ]
    words = [_plain_word("Пол:", 70.0, 95.0), _plain_word("Мужской", 233.0, 280.0), _plain_word("Женский", 353.0, 400.0)]
    blocks = extract_page_blocks(_checkbox_page(rects, words), page_index=0)
    assert [b.text for b in blocks] == ["Пол:\t\u2610 Мужской\t\u2610 Женский"]
    assert blocks[0].tab_stops_pt == [220.0, 340.0]


@pytest.mark.parametrize("fonts, expected", [
    (["Arial-BoldMT", "Arial-BoldMT", "ArialMT"], True),
    (["ArialMT", "ArialMT", "Arial-BoldMT"], False),
    ([], None),
])
def test_table_header_bold_follows_the_majority_of_header_words(fonts, expected):
    from types import SimpleNamespace

    from docgen.extract.pdf_layout import _table_header_bold

    words = [{"text": "h", "fontname": f} for f in fonts]
    page = SimpleNamespace(crop=lambda bbox: SimpleNamespace(extract_words=lambda extra_attrs=None: words))
    table = SimpleNamespace(rows=[SimpleNamespace(bbox=(0.0, 0.0, 100.0, 12.0))])
    assert _table_header_bold(page, table) is expected


def test_wrapped_lines_merge_into_one_paragraph_only_when_the_line_really_wrapped():
    from docgen.extract.pdf_layout import _merge_wrapped_lines

    def line(text, x1, top):
        return TemplateBlock(type="paragraph", page_index=0, text=text, bbox=(56.8, top, x1, top + 11.0), font_size_pt=11.0)

    wrapped = [line("Общая стоимость услуг составляет 10 000 рублей и оплачивается в течение пяти", 537.7, 243.3),
               line("рабочих дней с даты подписания акта.", 250.0, 257.8)]
    merged = _merge_wrapped_lines(wrapped, right_edge=538.0)
    assert len(merged) == 1
    assert merged[0].text.endswith("пяти рабочих дней с даты подписания акта.")
    assert merged[0].line_pitch_pt == pytest.approx(14.5)

    # the first line ended well short of the edge: "Итого" would have fit -> a new paragraph
    separate = [line("Короткая строка.", 150.0, 100.0), line("Итого начислено.", 200.0, 114.5)]
    assert len(_merge_wrapped_lines(separate, right_edge=538.0)) == 2


def test_duplicate_rule_drawn_as_rect_and_line_is_collected_once():
    from types import SimpleNamespace

    rule = {"x0": 51.3, "x1": 533.2, "top": 120.7, "bottom": 121.2}
    page = SimpleNamespace(rects=[rule], lines=[{**rule, "bottom": 120.7}])
    assert len(_collect_blank_bars(page)) == 1


def test_table_border_width_is_the_modal_rule_thickness():
    from types import SimpleNamespace

    from docgen.extract.pdf_layout import _table_border_width_pt

    cropped = SimpleNamespace(
        lines=[{"linewidth": 0.5}, {"linewidth": 0.5}, {"linewidth": 1.0}],
        rects=[{"x0": 0.0, "x1": 200.0, "top": 10.0, "bottom": 10.5}, {"x0": 0.0, "x1": 50.0, "top": 0.0, "bottom": 40.0}],
    )
    page = SimpleNamespace(crop=lambda bbox: cropped)
    assert _table_border_width_pt(page, SimpleNamespace(bbox=(0, 0, 200, 40))) == 0.5
