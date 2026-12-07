from __future__ import annotations

import random
import re
from pathlib import Path
from typing import ClassVar

import pytest

from docgen.balance.alphabet import PUNCT, CharStats, default_alphabet, load_alphabet
from docgen.balance.config import BalancerConfig
from docgen.balance.extract import normalize_text
from docgen.balance.features import text_features
from docgen.balance.line_plan import LineSpec
from docgen.balance.line_text import TextSource, make_text, rare_word
from docgen.balance.punctuation import LEADER_MIN, add_leader, decorate
from docgen.balance.targets import build_targets

# --- алфавит и покрытие -------------------------------------------------------

def test_default_alphabet_has_ru_en_both_cases_digits_and_punct():
    groups = default_alphabet().groups

    assert len(groups["ru_lower"]) == 33 and "ё" in groups["ru_lower"] and "Ъ" in groups["ru_upper"]
    assert len(groups["en_upper"]) == 26
    assert groups["digits"] == "0123456789"
    assert groups["punct"] == ".,!\"№;%:?()-=@#$_+/\\^&«»*'{}[]±<>~°—"  # 36 знаков словаря модели
    assert {"-", "—"} <= set(groups["punct"]) and "–" not in groups["punct"]  # дефис и длинное тире; «–» -> «—»
    assert "…" not in groups["punct"]  # многоточие -- три точки подряд, отдельного символа нет
    assert len(default_alphabet().chars) == 33 * 2 + 26 * 2 + 10 + 36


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

@pytest.mark.parametrize("mark", [m for m in PUNCT if m not in "№%+"])  # № % + -- только к числу
def test_every_mark_finds_a_natural_place(mark):
    rng = random.Random(1)

    text, skipped = decorate(["alpha", "beta", "gamma"], "en", [mark], None, False, rng)

    assert skipped == []
    assert mark in normalize_text(text)  # на картинке может быть типографский вариант, в метке -- знак словаря


def test_single_word_line_still_gets_comma_equals_hyphen_and_affixes():
    rng = random.Random(2)

    for mark in ",=-*#~":
        text, skipped = decorate(["слово"], "ru", [mark], None, False, rng)
        assert skipped == [] and mark in normalize_text(text)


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
    base = {"font": "Carlito", "style": "regular", "size": 10.0, "length": (41, 50), "lang": "ru", "digits": None,
                "underline": False}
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

    located = targets.locate(text_features("Итак: «да», нет × 2 — 4?"))

    assert located["has_punct"] == [axes["has_punct"].bins.index("yes")]
    marks = [axes["punct_mark"].bins[i] for i in located["punct_mark"]]
    assert sorted(marks) == sorted([":", "«", ",", "»", "—", "?"])  # × вне словаря -- не считается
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


def test_lines_with_symbols_outside_the_model_alphabet_are_rejected(tmp_path: Path, monkeypatch):
    """Строка с «…», «×», «“» и т.п. в датасет не попадает: словарь модели их не содержит (а «—» и «–» содержит)."""
    from collections import Counter

    from docgen.balance import run as run_module
    from docgen.balance.extract import Candidate
    from docgen.balance.features import text_features as features_of

    class _Run:
        alphabet = default_alphabet()
        targets = build_targets(BalancerConfig())
        rejected: ClassVar[Counter] = Counter()
        length_phase: ClassVar[dict] = {}
        fonts: ClassVar[dict] = {}

        class selector:  # принимает всё, что дошло до отбора
            generated = None

            @staticmethod
            def offer(located):
                return False

        class writer:
            pass

    import numpy as np

    def cand(text):
        return Candidate(text, features_of(text), "Carlito", np.zeros((4, 4, 3), dtype=np.uint8), 0)

    run = _Run()
    monkeypatch.setattr(run_module, "_candidates", lambda r, pdf: iter([cand("обычная строка"), cand("тире — тут"),
                                                                        cand("а … б"), cand("2 × 2"),
                                                                        cand("а “кавычки” б")]))
    extracted, accepted = run_module._harvest_pdf(run, Path("x.pdf"), 2, 0, "x.pdf")

    assert (extracted, accepted) == (5, 0)
    assert run.rejected["out_of_alphabet"] == 3  # обычная строка и «тире — тут» дошли до отбора, остальные отброшены


def test_letterless_line_planned_without_marks_is_digits_and_spaces_only():
    rng = random.Random(4)
    spec = LineSpec("Carlito", "regular", 10.0, (51, 70), "none", None, False)
    for _ in range(100):
        text = make_text(spec, None, [1.0] * 10, rng)
        assert text is not None and all(ch.isdigit() or ch == " " for ch in text)


def test_em_dash_is_placed_between_words_at_line_start_and_in_ranges_with_en_dash_glyphs():
    seen, glyphs = set(), set()
    for seed in range(300):
        text, skipped = decorate(["alpha", "12", "beta"], "en", ["—"], None, False, random.Random(seed))
        label = normalize_text(text)
        assert skipped == [] and "—" in label and "–" not in label
        glyphs |= {g for g in "–—" if g in text}
        seen.add("start" if label.startswith("—") else "range" if "12—" in label else "between")
    assert seen == {"start", "between", "range"}  # реплика «— Да», «слово — слово», диапазон «12—N» в метке
    assert glyphs == {"–", "—"}  # на картинке встречаются оба глифа


def test_normalize_text_merges_dashes_and_quotes_into_dictionary_symbols():
    assert normalize_text("а – б — в") == "а — б — в"
    assert normalize_text("“a” „б“ ”в”") == '"a" "б" "в"'
    assert normalize_text("don’t ‘x’ ‚y‘") == "don't 'x' 'y'"
    assert normalize_text("«ёлочки» \"прямые\" 'x'") == "«ёлочки» \"прямые\" 'x'"  # то, что в словаре, не меняется
    assert normalize_text("а … б") == "а … б"  # «…» не заменяется: строка отбрасывается как не из словаря


def test_typographic_quotes_and_apostrophes_appear_on_the_picture_but_not_in_the_label():
    plain, typo = 0, 0
    for seed in range(300):
        text, _ = decorate(["alpha", "beta", "gamma"], "en", ['"'], None, False, random.Random(seed))
        typo += any(ch in text for ch in "“”„")
        plain += '"' in text
        assert normalize_text(text).count('"') == 2
    assert typo > 50 and plain > 100  # и типографские, и прямые


def test_ellipsis_is_three_dots_in_its_own_share_of_lines():
    from docgen.balance.line_plan import TextPolicy, _pick_combo

    rng = random.Random(8)
    policy = TextPolicy(ellipsis_share=0.1, combo_share=0.0)
    picks = [_pick_combo(True, policy, rng) for _ in range(5000)]
    assert 0.08 < picks.count("...") / len(picks) < 0.12 and set(picks) == {None, "..."}
    assert _pick_combo(False, policy, rng) is None  # в короткую строку многоточие не помещается
    text, _ = decorate(["слово", "дальше"], "ru", [], "...", False, random.Random(1))
    assert "..." in text and "…" not in text


def test_unique_counter_counts_lines_with_three_dots():
    from docgen.balance.unique import UniqueTexts

    unique = UniqueTexts()
    for text in ("Так... да", "Просто", "Ещё... раз", "Ещё... раз"):
        unique.add(text)
    assert unique.summary()["ellipsis_lines"] == 3


def test_alphabet_file_in_docs_is_the_built_in_dictionary():
    """data/alphabets/ru_en.txt -- словарь модели одним символом на строку; должен совпадать со встроенным."""
    path = Path(__file__).resolve().parents[1] / "data" / "alphabets" / "ru_en.txt"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert all(len(line) == 1 for line in lines) and len(lines) == len(set(lines))
    built_in, from_file = default_alphabet(), load_alphabet(str(path))
    assert {g: set(c) for g, c in from_file.groups.items()} == {g: set(c) for g, c in built_in.groups.items()}


# --- отточия: «Общие положения .......... 12» ------------------------------------

_LEADER = re.compile(rf"\.{{{LEADER_MIN},}}")


@pytest.mark.parametrize("length", [(16, 20), (41, 50), (101, 150)])
def test_leader_line_has_a_dot_run_and_stays_in_bin(length):
    rng, source = random.Random(11), TextSource(11)

    for _ in range(30):
        text = make_text(_spec(leader=True, length=length), source, [1 / 25] * 25, rng)
        assert text is not None and length[0] <= len(text) <= length[1]
        assert _LEADER.search(text), text


def test_leader_puts_the_planned_number_after_the_dots():
    rng, source = random.Random(12), TextSource(12)

    for _ in range(30):
        text = make_text(_spec(leader=True, digits=2, length=(41, 60)), source, [1 / 25] * 25, rng)
        assert text is not None
        assert re.search(rf"\.{{{LEADER_MIN},}} ?\d{{2}}$", text), text


def test_leader_does_not_count_as_punctuation_or_add_numbers():
    rng, source = random.Random(13), TextSource(13)

    for _ in range(30):
        text = make_text(_spec(leader=True, length=(41, 60)), source, [1 / 25] * 25, rng)
        features = text_features(text)
        assert features.punct_marks == () and features.number_digits == (), text


def test_add_leader_fits_the_bin_or_gives_up():
    rng = random.Random(14)
    lines = [add_leader("Общие положения", (16, 60), rng) for _ in range(50)]
    assert all(line is not None and _LEADER.search(line) for line in lines)
    assert add_leader("Общие положения", (16, 18), rng) is None  # точкам нет места
