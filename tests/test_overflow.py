from __future__ import annotations

from docgen.samples.overflow import GeneratedPage, map_generated_pages, overflow_hints

_FORM = {"директору", "заявление", "прошу", "провести", "оценку", "транспортного", "средства", "подпись"}
_LETTER = {"руководителю", "связи", "нарушением", "сроков", "направляем", "документы", "инженер"}


def _gen(words, top=56.0, bottom=700.0) -> GeneratedPage:
    return GeneratedPage(words=set(words), content_top_pt=top, content_bottom_pt=bottom)


def test_generated_pages_map_to_the_source_page_they_share_words_with():
    generated = [_gen(_FORM - {"подпись"}), _gen({"подпись"}), _gen(_LETTER)]

    assert map_generated_pages([_FORM, _LETTER], generated) == [0, 0, 1]


def test_a_page_sharing_no_words_maps_to_nothing():
    assert map_generated_pages([_FORM], [_gen({"xyz", "qwerty"})]) == [None]


def test_a_short_spill_suggests_a_smaller_bottom_margin_not_deleting_blocks():
    # The form's last line spilled onto an extra page: 12pt of content.
    generated = [_gen(_FORM - {"подпись"}), _gen({"подпись"}, top=56.0, bottom=68.0)]

    hints = overflow_hints([_FORM], generated, bottom_margins_pt={0: 73.8})

    assert len(hints) == 1
    hint = hints[0]
    assert hint.startswith("page 0:")
    assert "margin_bottom_pt" in hint and "73.8" in hint
    suggested = float(hint.split("to about ")[1].split("pt")[0])
    assert 30.0 <= suggested <= 60.0
    assert "do not delete" in hint.lower()


def test_a_long_spill_points_at_spacing_instead_of_the_margin():
    # Half a page spilled: no margin can absorb that.
    generated = [_gen(_FORM), _gen({"подпись"}, top=56.0, bottom=450.0)]

    hint = overflow_hints([_FORM], generated, bottom_margins_pt={0: 40.0})[0]

    assert "cannot absorb" in hint and "space_before_pt" in hint


def test_no_spill_no_hint():
    assert overflow_hints([_FORM, _LETTER], [_gen(_FORM), _gen(_LETTER)], bottom_margins_pt={}) == []
