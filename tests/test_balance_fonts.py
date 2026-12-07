from __future__ import annotations

import random
from collections import Counter
from typing import ClassVar

import numpy as np
import pytest

from docgen.balance.alphabet import DIGITS, EN_LOWER, PUNCT, RU_LOWER
from docgen.balance.config import BalancerConfig
from docgen.balance.feasibility import feasibility_mask
from docgen.balance.features import match_family
from docgen.balance.fonts import (
    Face,
    FontInfo,
    describe,
    fc_family,
    parse_charset,
    parse_face,
    phase1_fonts,
    skip_sparse,
    unrenderable_share,
)
from docgen.balance.targets import build_targets

LATIN = frozenset(range(0x20, 0x7F))
CYRILLIC = frozenset(range(0x410, 0x450))
FULL = LATIN | CYRILLIC


def face(family: str, postscript: str, file: str, charset=FULL) -> Face:
    return Face((family,), postscript, file, frozenset(charset))


def test_charset_ranges_are_hex_and_inclusive():
    assert parse_charset("20-22 410 2116") == frozenset({0x20, 0x21, 0x22, 0x410, 0x2116})


def test_fc_match_line_is_split_into_families_name_file_charset():
    parsed = parse_face("Tenada,태나다체\tTenada\t/fonts/Tenada.ttf\t41-42")

    assert parsed == Face(("Tenada", "태나다체"), "Tenada", "/fonts/Tenada.ttf", frozenset({0x41, 0x42}))
    assert parse_face("garbage") is None


def test_family_name_is_escaped_for_fontconfig_pattern():
    # без экранирования "Singfried-01" -- семейство "Singfried" размером 01
    assert fc_family("Singfried-01") == r"Singfried\-01"
    assert fc_family(r"A:B,C\D") == r"A\:B\,C\\D"
    assert fc_family("KS Bistra") == "KS Bistra"


def test_family_with_four_faces_has_all_styles():
    info = describe("PT Serif", {
        "regular": face("PT Serif", "PTSerif-Regular", "r.ttf"),
        "italic": face("PT Serif", "PTSerif-Italic", "i.ttf"),
        "bold": face("PT Serif", "PTSerif-Bold", "b.ttf"),
        "bold_italic": face("PT Serif", "PTSerif-BoldItalic", "bi.ttf"),
    })

    assert info.complete
    assert info.charset == FULL


def test_synthetic_bold_is_not_a_style():
    """Jun: регулярный и курсивный файлы; на запрос жирного fontconfig отдаёт обычный файл --
    LibreOffice утолщает его сам, в PDF остаётся Jun-Regular, строка извлекается как обычная."""
    regular, italic = face("Jun", "Jun-Regular", "r.otf"), face("Jun", "Jun-Italic", "i.otf")
    info = describe("Jun", {"regular": regular, "italic": italic, "bold": regular, "bold_italic": italic})

    assert info.styles == {"regular", "italic"}
    assert info.usable and not info.complete


def test_single_heavy_face_counts_as_regular():
    """Tenada: один файл ExtraBold, но PDF-имя без «Bold» -- извлечение считает строку обычной."""
    only = face("Tenada", "Tenada", "t.ttf")
    info = describe("Tenada", {style: only for style in ("regular", "italic", "bold", "bold_italic")})

    assert info.styles == {"regular"}


def test_missing_family_is_not_usable():
    fallback = face("DejaVu Sans", "DejaVuSans", "d.ttf")
    info = describe("No Such Font", {style: fallback for style in ("regular", "italic", "bold", "bold_italic")})

    assert not info.usable
    assert "not installed" in info.problem


def test_family_whose_pdf_name_does_not_match_is_not_usable():
    """CMU Typewriter Text пишет в PDF «CMUTypewriter-Regular»: строки не сопоставились бы
    семейству и все ушли бы в отказ -- такой шрифт исключается до старта."""
    faces = {style: face("CMU Typewriter Text", "CMUTypewriter-" + name, name + ".ttf")
             for style, name in (("regular", "Regular"), ("italic", "Italic"), ("bold", "Bold"),
                                 ("bold_italic", "BoldItalic"))}

    info = describe("CMU Typewriter Text", faces)

    assert not info.usable
    assert "not matched" in info.problem


def test_charset_is_intersection_of_real_faces():
    regular = face("Jun", "Jun-Regular", "r.otf", FULL)
    italic = face("Jun", "Jun-Italic", "i.otf", FULL - {ord("~")})
    info = describe("Jun", {"regular": regular, "italic": italic, "bold": regular, "bold_italic": italic})

    assert info.missing("a~б ") == "~"


def test_unprobed_font_misses_nothing():
    assert FontInfo("X", frozenset({"regular"}), None).missing("±") == ""


def test_phase1_uses_only_complete_fonts_with_whole_alphabet():
    fonts = {
        "Full": FontInfo("Full", frozenset({"regular", "italic", "bold", "bold_italic"}), FULL),
        "NoBold": FontInfo("NoBold", frozenset({"regular", "italic"}), FULL),
        "NoTilde": FontInfo("NoTilde", frozenset({"regular", "italic", "bold", "bold_italic"}), FULL - {ord("~")}),
    }

    assert phase1_fonts(fonts, "ab~") == ["Full"]


ALPHABET = frozenset(ord(c) for c in RU_LOWER + RU_LOWER.upper() + EN_LOWER + EN_LOWER.upper() + DIGITS + PUNCT)


def regular(family: str, charset) -> FontInfo:
    return FontInfo(family, frozenset({"regular"}), frozenset(charset))


def test_font_with_whole_alphabet_draws_every_line():
    assert unrenderable_share(regular("Full", ALPHABET), BalancerConfig()) == 0.0
    assert unrenderable_share(FontInfo("X", frozenset({"regular"}), None), BalancerConfig()) == 0.0


def test_unrenderable_share_counts_digits_marks_and_letters():
    cfg = BalancerConfig()
    no_digits = unrenderable_share(regular("NoDigits", ALPHABET - {ord("7")}), cfg)
    no_tilde = unrenderable_share(regular("NoTilde", ALPHABET - {ord("~")}), cfg)
    no_cyrillic = unrenderable_share(regular("NoRu", ALPHABET - {ord("ж")}), cfg)

    assert no_digits == pytest.approx(cfg.numbers.line_share)
    assert 0 < no_tilde < 0.05  # один редкий знак из 36 -- малая доля строк
    assert no_cyrillic == pytest.approx(cfg.lang["ru"])


def test_font_without_digits_and_most_marks_is_skipped():
    cfg = BalancerConfig(fonts=["Full", "Sparse", "NoTilde"])
    sparse = ALPHABET - {ord(c) for c in DIGITS + PUNCT if c not in ".,"}  # как Inra: только точка и запятая
    fonts = skip_sparse({
        "Full": regular("Full", ALPHABET),
        "Sparse": regular("Sparse", sparse),
        "NoTilde": regular("NoTilde", ALPHABET - {ord("~")}),
    }, cfg)

    assert [f for f, info in fonts.items() if info.usable] == ["Full", "NoTilde"]
    assert "cannot draw" in fonts["Sparse"].problem


def test_mask_drops_styles_the_font_does_not_have():
    cfg = BalancerConfig(fonts=["Liberation Sans", "Liberation Serif"])
    targets = build_targets(cfg)
    styles = {"Liberation Sans": frozenset({"regular", "italic", "bold", "bold_italic"}),
              "Liberation Serif": frozenset({"regular"})}

    mask = feasibility_mask(targets, "A3", styles=styles)

    style_bins = list(targets.axes["style"].bins)
    assert mask[1, style_bins.index("regular")].any()
    for style in ("italic", "bold", "bold_italic"):
        assert not mask[1, style_bins.index(style)].any()
        assert mask[0, style_bins.index(style)].any()


@pytest.mark.parametrize("pdf_name, family", [
    ("FreeSerifBold", "FreeSerif"),
    ("FreeSansBoldOblique", "FreeSans"),
    ("FreeMono", "FreeMono"),
    ("TimesNewRoman", "Times New Roman"),
    ("Amstelvar-BoldItalic", "Amstelvar"),
])
def test_style_glued_to_family_name_is_cut(pdf_name, family):
    assert match_family(pdf_name, ["FreeSerif", "FreeSans", "FreeMono", "Times New Roman", "Amstelvar"]) == family


def test_phase2_retries_text_until_font_can_draw_it(monkeypatch):
    from docgen.balance import run as run_module

    texts = iter(["знак ±", "знак ~", "без знаков"])
    monkeypatch.setattr(run_module, "make_text", lambda spec, source, shares, rng: next(texts))

    class _Run:
        rejected: ClassVar[Counter] = Counter()
        fonts: ClassVar[dict[str, FontInfo]] = {
            "TUPIK": FontInfo("TUPIK", frozenset({"regular"}), FULL - {ord("±"), ord("~")})
        }

    class _Spec:
        font = "TUPIK"

    assert run_module._text_in_font(_Run(), _Spec(), None, [], random.Random(0)) == "без знаков"


def test_phase2_gives_up_after_attempts(monkeypatch):
    from docgen.balance import run as run_module

    monkeypatch.setattr(run_module, "make_text", lambda spec, source, shares, rng: "знак ±")
    run = type("_Run", (), {"rejected": Counter(),
                            "fonts": {"TUPIK": FontInfo("TUPIK", frozenset({"regular"}), FULL)}})()
    spec = type("_Spec", (), {"font": "TUPIK"})()

    assert run_module._text_in_font(run, spec, None, [], random.Random(0)) is None
    assert run.rejected["font_lacks_chars"] == 1


def test_glyph_drawn_as_empty_space_counts_as_missing(monkeypatch):
    """MM2: «&» в таблице символов есть, но рисуется пустым местом -- в метке он был бы, на картинке нет."""
    from docgen.balance import fonts as fonts_module

    monkeypatch.setattr(fonts_module, "blank_chars", lambda file, chars: frozenset({ord("&")}))
    info = FontInfo("MM2", frozenset({"regular"}), FULL, files=("mm2.otf",))

    assert fonts_module.without_blanks(info, "a&").missing("a & b") == "&"



def test_joint_font_style_quota_keeps_regular_for_regular_only_fonts():
    """Шрифт A со всеми начертаниями, B -- только обычное; цель обычного 40 %. По плану IPF весь
    обычный стиль уходит B, и отбор не отдаёт его A, даже пока осевые квоты A и «regular» открыты."""
    from docgen.balance.planner import generation_shares, plan_joint
    from docgen.balance.selector import Selector
    from docgen.balance.state import BalanceState

    cfg = BalancerConfig(fonts=["Liberation Sans", "Liberation Serif"],
                         style={"regular": 0.5, "italic": 0.25, "bold": 0.25, "bold_italic": 0.0})
    targets = build_targets(cfg)
    styles = {"Liberation Sans": frozenset({"regular", "italic", "bold", "bold_italic"}),
              "Liberation Serif": frozenset({"regular"})}
    reference = BalanceState.empty(targets)
    plan = plan_joint(generation_shares(reference, targets, 100), targets,
                      feasibility_mask(targets, "A3", styles=styles))
    selector = Selector(targets, reference, 100, font_style_plan=plan.joint.sum(axis=(2, 3)))

    regular = list(targets.axes["style"].bins).index("regular")
    assert selector.pair_remaining()[0, regular] == 0
    assert selector.pair_remaining()[1, regular] == 50


def test_joint_quota_counts_are_rebuilt_after_resume():
    """Продолжение из снапшота: счётчики шрифт x стиль пересчитываются по принятым строкам,
    иначе после перезапуска полные шрифты снова разбирали бы обычный стиль."""
    from docgen.balance.selector import Selector
    from docgen.balance.state import BalanceState

    cfg = BalancerConfig(fonts=["Liberation Sans", "Liberation Serif"])
    targets = build_targets(cfg)
    plan = np.full((2, 4), 1 / 8)
    selector = Selector(targets, BalanceState.empty(targets), 80, font_style_plan=plan)
    accepted = [{"font": [0], "style": [0]}] * 7 + [{"font": [1], "style": [2]}] * 3

    selector.recount_pairs(iter(accepted))

    assert selector.pair_remaining()[0, 0] == 3
    assert selector.pair_remaining()[1, 2] == 7
