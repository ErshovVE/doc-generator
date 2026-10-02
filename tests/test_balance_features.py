from __future__ import annotations

import pytest

from docgen.balance.features import match_family, style_label, text_features, with_style

FAMILIES = ["Liberation Sans", "Liberation Serif", "Liberation Mono", "Carlito", "PT Serif"]


@pytest.mark.parametrize(
    "text, lang",
    [
        ("Привет, мир", "ru"),
        ("Hello, world", "en"),
        ("ГОСТ Р 7.32-2017 отчёт Report", "ru"),  # кириллицы больше
        ("ISO 9001 и", "en"),  # латиницы больше
        ("12.05.2024 — 15:30", "none"),
        ("—", "none"),
    ],
)
def test_language_is_majority_script_or_none(text, lang):
    assert text_features(text).lang == lang


@pytest.mark.parametrize(
    "text, digits",
    [
        ("12.05.2024", (2, 2, 4)),
        ("A4 и 3D", ()),  # цифры, прилипшие к буквам, — не числа
        ("12A", ()),
        ("Сумма 1500 руб.", (4,)),
        ("№ 12/34-5", (2, 2, 1)),
        ("Текст без чисел", ()),
        ("40817810099910004312", (20,)),
    ],
)
def test_numbers_are_digit_groups_not_touching_letters(text, digits):
    features = text_features(text)

    assert features.number_digits == digits
    assert features.has_number == bool(digits)


def test_length_counts_characters_including_spaces():
    assert text_features("a b  c").length == 6
    assert text_features("я").length == 1


@pytest.mark.parametrize(
    "pdf_name, family",
    [
        ("LiberationSans", "Liberation Sans"),
        ("LiberationSans-BoldItalic", "Liberation Sans"),
        ("LiberationSerif-Italic", "Liberation Serif"),
        ("LiberationMono-Bold", "Liberation Mono"),
        ("Carlito-Regular", "Carlito"),
        ("PTSerif-BoldItalic", "PT Serif"),
        ("DejaVuSerif", None),
        ("OpenSymbol", None),
        ("", None),
    ],
)
def test_match_family_normalizes_pdf_font_names(pdf_name, family):
    assert match_family(pdf_name, FAMILIES) == family


def test_match_family_does_not_confuse_prefix_families():
    families = ["PT Serif", "PT Serif Caption"]

    assert match_family("PTSerifCaption-Italic", families) == "PT Serif Caption"
    assert match_family("PTSerif-Italic", families) == "PT Serif"


def test_match_family_keeps_dash_inside_family_name():
    families = ["Singfried-01", "Liberation Sans"]

    assert match_family("Singfried-01-Regular", families) == "Singfried-01"
    assert match_family("Singfried-01", families) == "Singfried-01"
    assert match_family("Singfried-Regular", families) is None


@pytest.mark.parametrize(
    "bold, italic, label",
    [(False, False, "regular"), (False, True, "italic"), (True, False, "bold"), (True, True, "bold_italic")],
)
def test_style_label(bold, italic, label):
    assert style_label(bold, italic) == label


def test_with_style_fills_pdf_attributes_without_mutating_input():
    base = text_features("Hello")

    styled = with_style(base, "LiberationSerif-BoldItalic", 13.02, bold=True, italic=True, families=FAMILIES)

    assert (styled.font, styled.size, styled.style) == ("Liberation Serif", 13.02, "bold_italic")
    assert base.font is None and base.style is None
