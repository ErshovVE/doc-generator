from __future__ import annotations

import random
from pathlib import Path

import pytest

from docgen.balance.alphabet import CharStats, default_alphabet, load_alphabet
from docgen.balance.config import BalancerConfig
from docgen.balance.features import text_features
from docgen.balance.line_plan import LineSpec
from docgen.balance.line_text import TextSource, make_text, rare_word
from docgen.balance.punctuation import decorate
from docgen.balance.targets import build_targets


# --- алфавит и покрытие -------------------------------------------------------

def test_default_alphabet_has_ru_en_both_cases_digits_and_punct():
    groups = default_alphabet().groups

    assert len(groups["ru_lower"]) == 33 and "ё" in groups["ru_lower"] and "Ъ" in groups["ru_upper"]
    assert len(groups["en_upper"]) == 26
    assert groups["digits"] == "0123456789"
    assert set("!?…«»\"'") <= set(groups["punct"])


def test_load_alphabet_from_file_groups_chars(tmp_path: Path):
    path = tmp_path / "alphabet.txt"
    path.write_text("абвАБВ abc XYZ 0 1 ,.! §\n", encoding="utf-8")

    groups = load_alphabet(str(path)).groups

    assert groups["ru_lower"] == "абв" and groups["ru_upper"] == "АБВ"
    assert groups["en_lower"] == "abc" and groups["en_upper"] == "XYZ"
    assert groups["digits"] == "01" and groups["punct"] == ",.!§"


def test_coverage_reports_missing_and_below_floor():
    stats = CharStats()
    stats.add("а" * 100 + "б" * 100 + "в" * 5)  # среднее 205/3 ≈ 68, пол 10 % ≈ 6.8
    alphabet = load_alphabet(None)

    ru = {c.group: c for c in stats.coverage(alphabet, 0.1)}["ru_lower"]

    assert "г" in ru.missing and "ъ" in ru.missing
    assert not ru.ok
    deficits = stats.deficits(alphabet, 0.1)
    assert deficits["ъ"] > 0 and "а" not in deficits


# --- знаки препинания ---------------------------------------------------------

@pytest.mark.parametrize("mark", list(".,:;!?…-–—()[]«»\"'/"))
def test_every_mark_finds_a_natural_place(mark):
    rng = random.Random(1)

    text, skipped = decorate(["alpha", "beta", "gamma"], "en", [mark], None, False, rng)

    assert skipped == []
    assert mark in text


def test_single_word_line_still_gets_comma_dash_and_hyphen():
    rng = random.Random(2)

    for mark in ",—-":
        text, skipped = decorate(["слово"], "ru", [mark], None, False, rng)
        assert skipped == [] and mark in text


def test_number_marks_need_a_number():
    rng = random.Random(3)

    _, skipped = decorate(["alpha", "beta"], "en", ["№", "%"], None, False, rng)
    text, ok = decorate(["alpha", "12", "beta", "7"], "en", ["№", "%"], None, False, rng)
    _, one_number = decorate(["alpha", "12"], "en", ["№", "%"], None, False, rng)

    assert skipped == ["№", "%"]
    assert ok == [] and "№ " in text and "%" in text
    assert one_number == ["%"]  # у одного числа -- один знак, не «№ 12%»


def test_combo_with_closing_quote_opens_it_first():
    text, _ = decorate(["one", "two", "three"], "ru", [], "»!", False, random.Random(4))

    assert "«" in text and "»!" in text
    assert text.index("«") < text.index("»!")


def test_cluster_adds_two_or_three_marks():
    text, _ = decorate(["one", "two"], "en", [], None, True, random.Random(5))

    assert 2 <= len(text_features(text).punct_marks) <= 3


# --- текст фазы 2 со знаками, КАПСОМ и редкими буквами ------------------------

def _spec(**kw):
    base = dict(font="Carlito", style="regular", size=10.0, length=(41, 50), lang="ru", digits=None,
                underline=False)
    base.update(kw)
    return LineSpec(**base)


def test_letter_line_with_marks_stays_in_bin_and_has_them():
    rng, source = random.Random(6), TextSource(6)

    for _ in range(30):
        text = make_text(_spec(marks=(",", "(", "?")), source, [1 / 25] * 25, rng)
        assert text is not None and 41 <= len(text) <= 50
        assert {",", "(", ")", "?"} <= set(text)


def test_caps_line_is_upper_case():
    text = make_text(_spec(caps=True), TextSource(7), [1 / 25] * 25, random.Random(7))

    assert text == text.upper()


@pytest.mark.parametrize("char, lang", [("ё", "ru"), ("ъ", "ru"), ("q", "en"), ("Щ", "ru"), ("Z", "en")])
def test_rare_word_contains_the_char(char, lang):
    word = rare_word(char, lang, TextSource(8), random.Random(8))

    assert word is not None and char in word


def test_boosted_line_contains_rare_char():
    rng, source = random.Random(9), TextSource(9)

    texts = [make_text(_spec(boost="ъ", length=(61, 80)), source, [1 / 25] * 25, rng) for _ in range(10)]

    assert all(t is not None and "ъ" in t for t in texts)


def test_caps_only_letters_come_from_caps_lines():
    text = make_text(_spec(boost="Ъ", length=(41, 60)), TextSource(10), [1 / 25] * 25, random.Random(10))

    assert "Ъ" in text and text == text.upper()


# --- оси знаков ---------------------------------------------------------------

def test_punct_axes_count_marks_and_ignore_marks_outside_target():
    targets = build_targets(BalancerConfig())
    axes = targets.axes

    located = targets.locate(text_features("Итак: «да», нет × 2 = 4?"))

    assert located["has_punct"] == [axes["has_punct"].bins.index("yes")]
    marks = [axes["punct_mark"].bins[i] for i in located["punct_mark"]]
    assert sorted(marks) == sorted([":", "«", ",", "»", "?"])  # × и = вне цели -- не считаются
    assert targets.in_range(located)


# --- римские числа ------------------------------------------------------------

@pytest.mark.parametrize("value, numeral", [(1, "I"), (2, "II"), (3, "III"), (4, "IV"), (5, "V"), (9, "IX"),
                                            (14, "XIV"), (40, "XL"), (1999, "MCMXCIX")])
def test_to_roman(value, numeral):
    from docgen.balance.roman import to_roman

    assert to_roman(value) == numeral


def test_random_roman_is_always_a_valid_word():
    from docgen.balance.roman import ROMAN_WORD, random_roman

    rng = random.Random(11)

    assert all(ROMAN_WORD.fullmatch(random_roman(rng)) for _ in range(500))


@pytest.mark.parametrize("text, lang", [
    ("глава III", "ru"), ("XX век", "ru"), ("Том IV и V", "ru"), ("Part II of it", "en"),
    ("III", "en"), ("MIX", "en"),  # только римское -- латиница: капсовое MIX не становится строкой без букв
    ("MIXER and MAXIMUM", "en"),  # части слов -- не римские числа
])
def test_roman_numerals_do_not_count_as_latin_letters(text, lang):
    assert text_features(text).lang == lang


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_roman_line_contains_a_roman_numeral(lang):
    from docgen.balance.roman import ROMAN_WORD

    rng, source = random.Random(12), TextSource(12)

    for _ in range(20):
        text = make_text(_spec(lang=lang, roman=True, length=(31, 50)), source, [1 / 25] * 25, rng)
        assert text is not None and 31 <= len(text) <= 50
        assert any(ROMAN_WORD.fullmatch(w.strip(".,:;!?…()[]«»\"'")) for w in text.split())
        assert text_features(text).lang == lang
