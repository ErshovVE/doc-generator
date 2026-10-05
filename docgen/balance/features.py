"""
Признаки одной строки датасета.

Из текста -- длина, язык, числа (есть всегда, в том числе у строк чужого
датасета `path\\ttext`). Из PDF -- семейство шрифта, кегль, стиль (только у
строк, которые мы сами сгенерировали и извлекли через pdfium).
"""
from __future__ import annotations

import dataclasses
import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Optional, Tuple

from .roman import ROMAN_WORD

_DOT_RUN = re.compile(r"\.{2,}")

CYRILLIC = re.compile(r"[а-яёА-ЯЁ]")

_LATIN = re.compile(r"[A-Za-z]")
# Число -- группа цифр, не соприкасающаяся с буквами и цифрами: в
# "12.05.2024" три числа, в "A4", "3D", "12A" -- ни одного.
_NUMBER = re.compile(r"(?<![^\W_])\d+(?![^\W_])")
# Хвосты имени шрифта в PDF после семейства: LiberationSans-BoldItalic,
# TimesNewRomanPS-BoldMT, PTSerif-Regular.
_STYLE_SUFFIX = re.compile(r"[-,].*$")
# Дефис в самом имени семейства (Singfried-01-Regular): отрезается только последний суффикс.
_LAST_SUFFIX = re.compile(r"[-,][^-,]*$")
# Начертание, приклеенное к семейству без дефиса: FreeSerifBold, FreeSansBoldOblique.
_GLUED_STYLE = re.compile(r"(?:bold|italic|oblique|regular|roman|book|medium)+$")
_NON_ALNUM = re.compile(r"[^0-9a-z]")


@dataclass(frozen=True)
class LineFeatures:
    length: int
    lang: str  # ru | en | none
    number_digits: Tuple[int, ...]  # длина каждого числа в строке
    font: Optional[str] = None  # семейство из balancer.fonts
    size: Optional[float] = None  # кегль в пунктах
    style: Optional[str] = None  # regular | italic | bold | bold_italic
    underline: Optional[bool] = None
    punct_marks: Tuple[str, ...] = ()  # каждый знак препинания/символ (P*, S*) по вхождениям

    @property
    def has_number(self) -> bool:
        return bool(self.number_digits)

    @property
    def has_punct(self) -> bool:
        return bool(self.punct_marks)


def detect_lang(text: str) -> str:
    """ru/en по большинству букв (при равенстве -- ru); none -- букв нет.
    Римские числа (III, XX) рядом с другими буквами -- не буквы: «глава III»
    -- русская строка; строка только из них («MIX», «III») -- латиница."""
    without_roman = ROMAN_WORD.sub("", text)
    if CYRILLIC.search(without_roman) or _LATIN.search(without_roman):
        text = without_roman  # «глава III» -- ru; строка из одних «MIX»/«III» -- считаем как есть
    cyrillic = len(CYRILLIC.findall(text))
    latin = len(_LATIN.findall(text))
    if cyrillic == 0 and latin == 0:
        return "none"
    return "ru" if cyrillic >= latin else "en"


def text_features(text: str) -> LineFeatures:
    return LineFeatures(
        length=len(text),
        lang=detect_lang(text),
        number_digits=tuple(len(m) for m in _NUMBER.findall(text)),
        # многоточие (две и более точки подряд) в знаки не входит: оно не точка, и квота точки (15 %) не должна
        # решать, сколько строк с «...» попадёт в датасет -- их доля задаётся отдельно (punctuation.ellipsis_share)
        punct_marks=tuple(ch for ch in _DOT_RUN.sub("", text) if unicodedata.category(ch)[0] in "PS"),
    )


def style_label(bold: bool, italic: bool) -> str:
    if bold and italic:
        return "bold_italic"
    if bold:
        return "bold"
    return "italic" if italic else "regular"


def _family_key(name: str) -> str:
    return _NON_ALNUM.sub("", name.lower())


def match_family(pdf_font_name: str, families: Iterable[str]) -> Optional[str]:
    """Имя шрифта из PDF -> семейство из списка или None (подмена, символьный
    шрифт LibreOffice и т.п.). Сравнение по буквам-цифрам без регистра, после
    отрезания стиля (`-BoldItalic`); хвосты PostScript-имён `PS`/`MT` тоже
    допускаются (TimesNewRomanPS-BoldMT -> Times New Roman), как и начертание без
    дефиса (FreeSerifBold -> FreeSerif) и дефис в самом имени семейства
    (Singfried-01-Regular -> Singfried-01)."""
    key = _family_key(_STYLE_SUFFIX.sub("", pdf_font_name))
    if not key:
        return None
    keys = (key, _GLUED_STYLE.sub("", key),
            _family_key(_LAST_SUFFIX.sub("", pdf_font_name)), _family_key(pdf_font_name))
    for candidate in dict.fromkeys(k for k in keys if k):
        for family in families:
            family_key = _family_key(family)
            if candidate in (family_key, family_key + "ps", family_key + "mt", family_key + "psmt"):
                return family
    return None


def with_style(
    features: LineFeatures,
    font_name: str,
    font_size: float,
    bold: bool,
    italic: bool,
    families: Iterable[str],
) -> LineFeatures:
    """Копия признаков с оформлением из PDF; семейство не из списка -> font=None."""
    return dataclasses.replace(
        features,
        font=match_family(font_name, families),
        size=font_size,
        style=style_label(bold, italic),
    )
