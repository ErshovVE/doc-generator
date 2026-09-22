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

    assert _detect_left_indent(x0=60.0, left_margin=56.6, alignment=None) is None


def test_detect_left_indent_none_when_alignment_already_set():
    from docgen.extract.pdf_layout import _detect_left_indent

    assert _detect_left_indent(x0=488.7, left_margin=56.6, alignment="right") is None


def test_line_to_block_sets_left_indent_for_an_indented_label():
    line = [_word("от", size=14.0, fontname="TimesNewRomanPSMT")]
    line[0]["x0"], line[0]["x1"] = 283.0, 297.0
    block = _line_to_block(line, page_index=0, modal_size=11.0, left_margin=56.6, right_edge=552.9)
    assert block.alignment is None
    assert block.left_indent_pt == pytest.approx(226.4, abs=0.1)


def test_assign_space_before_zero_for_tight_lines():
    from docgen.extract.pdf_layout import _assign_space_before

    blocks = [
        TemplateBlock(type="paragraph", page_index=0, text="a", bbox=(56.6, 58.4, 552.9, 72.4)),
        TemplateBlock(type="paragraph", page_index=0, text="b", bbox=(56.6, 74.6, 552.9, 88.6)),  # gap=2.2pt
    ]
    _assign_space_before(blocks)
    assert blocks[0].space_before_pt is None  # first block -- nothing to measure from
    assert blocks[1].space_before_pt == 0.0


def test_assign_space_before_real_gap_for_a_field_separator():
    from docgen.extract.pdf_layout import _assign_space_before

    blocks = [
        TemplateBlock(type="paragraph", page_index=0, text="a", bbox=(56.6, 307.9, 278.8, 321.9)),
        TemplateBlock(type="paragraph", page_index=0, text="b", bbox=(56.6, 339.2, 154.6, 353.2)),  # gap=17.3pt
    ]
    _assign_space_before(blocks)
    assert blocks[1].space_before_pt == pytest.approx(13.3, abs=0.1)  # 17.3 - _TIGHT_LINE_GAP_PT(4.0)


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
    # A genuine two-real-column page (the documented, accepted "not built
    # yet" limitation) must NOT trip this merge: two ordinary same-row
    # fragments where neither is individually flagged right-aligned stay
    # as two separate blocks, same as before.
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
    assert len(row1) == 2
    assert row1[0].text == "Left column"
    assert row1[1].text == "Right column"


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
    assert page.margin_right_pt == pytest.approx(612.0 * 0.15, abs=0.1)
