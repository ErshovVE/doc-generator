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
from collections.abc import Iterable
from dataclasses import dataclass

from .alphabet import EN_LOWER, KA, RU_LOWER, SR_CYR, SR_LAT
from .roman import ROMAN_WORD

_DOT_RUN = re.compile(r"\.{2,}")

CYRILLIC = re.compile(r"[а-яёА-ЯЁ]")

_LATIN = re.compile(r"[A-Za-z]")
# Сербские specials сверх русской кириллицы и сверх английской латиницы (гайица);
# наборы символов -- из alphabet.py (единый источник).
_SR_SPECIAL = re.compile("[" + re.escape(SR_CYR + SR_CYR.upper() + SR_LAT + SR_LAT.upper()) + "]")
# Грузинская мхедрули -- только буквы алфавита модели (data/alphabets/ka.txt, U+10D0-U+10F0).
# Асомтаврули (U+10A0-U+10C5), Мтаврули (U+1C90-U+1CBF) и прочие грузинские блоки намеренно
# не включены: ka.txt этих символов не содержит (Мтаврули нормализуется в extract.py).
_GEORGIAN = re.compile("[" + re.escape(KA) + "]")
# Решающие признаки письменности внутри сербского: гайица (латиница с диакритикой)
# против сербской кириллицы сверх русской. Для detect_script.
_SR_LATIN_SPECIALS = re.compile("[" + re.escape(SR_LAT + SR_LAT.upper()) + "]")
_SR_CYRILLIC_SPECIALS = re.compile("[" + re.escape(SR_CYR + SR_CYR.upper()) + "]")
# Буквы каждой письменности для псевдоключей "<язык>:<скрипт>" (lang_script).
_SCRIPT_LETTERS = {
    "ka": KA,
    "sr_cyr": SR_CYR + SR_CYR.upper(),
    "sr_lat": SR_LAT + SR_LAT.upper(),
}
# Буквы каждого языка (для подбора редких символов в line_plan._boosts): ru -- русская
# кириллица, en -- английская латиница, ka -- мхедрули, sr -- любая кириллица и латиница
# (сербские строки содержат и общие буквы).
_LANG_SCRIPT = {
    "ru": CYRILLIC,
    "en": _LATIN,
    "ka": _GEORGIAN,
    "sr": re.compile("[" + re.escape(RU_LOWER + RU_LOWER.upper() + SR_CYR + SR_CYR.upper()
                                    + EN_LOWER + EN_LOWER.upper() + SR_LAT + SR_LAT.upper()) + "]"),
}


def lang_script(lang: str) -> re.Pattern:
    """Регэксп букв языка; неизвестный язык -- ни один символ не подходит.
    Псевдоключ "<язык>:<скрипт>" (balancer.lang, вариант A) даёт буквы только своей
    письменности: редкие символы строки sr:sr_lat ищутся среди гайицы, не среди
    всей латиницы."""
    if ":" in lang:
        _, _, script = lang.partition(":")
        chars = _SCRIPT_LETTERS.get(script)
        return re.compile("[" + re.escape(chars) + "]") if chars else re.compile("(?!)")
    return _LANG_SCRIPT.get(lang, re.compile("(?!)"))


def detect_script(text: str) -> str | None:
    """Письменность по решающим символам: мхедрули -> ka, гайица -> sr_lat,
    сербская кириллица сверх русской -> sr_cyr; None -- решающих символов нет
    (общие буквы не относят строку ни к одной частной письменности). Используется
    targets.locate для раскладки строк по псевдобинам langs вида "sr:sr_lat"."""
    if _GEORGIAN.search(text):
        return "ka"
    if _SR_LATIN_SPECIALS.search(text):
        return "sr_lat"
    if _SR_CYRILLIC_SPECIALS.search(text):
        return "sr_cyr"
    return None


def base_languages(lang_keys: Iterable[str]) -> frozenset[str]:
    """Языки прогона из ключей balancer.lang: псевдоключ "<язык>:<скрипт>" режется
    до базы ({"sr:sr_cyr", "sr:sr_lat"} -> {"sr"}), обычный ключ остаётся как есть."""
    return frozenset(key.partition(":")[0] for key in lang_keys)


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
    lang: str  # ru | en | ka | sr | none
    number_digits: tuple[int, ...]  # длина каждого числа в строке
    font: str | None = None  # семейство из balancer.fonts
    size: float | None = None  # кегль в пунктах
    style: str | None = None  # regular | italic | bold | bold_italic
    underline: bool | None = None
    punct_marks: tuple[str, ...] = ()  # каждый знак препинания/символ (P*, S*) по вхождениям
    script: str | None = None  # письменность по решающим символам (detect_script): ka/sr_cyr/sr_lat/None

    @property
    def has_number(self) -> bool:
        return bool(self.number_digits)

    @property
    def has_punct(self) -> bool:
        return bool(self.punct_marks)


def detect_lang(text: str, allowed: Iterable[str] | None = None) -> str:
    """ru/en/ka/sr по большинству букв (при равенстве -- ru); none -- букв нет.
    Грузинский блок (мхедрули) и сербские specials (ђ ј љ њ ћ џ, гайица č ć š ž đ) --
    решающие признаки: строка с ними относится к ka/sr соответственно (иначе сербский
    текст уходил бы в ru/en, а грузинский -- в none).
    Римские числа (III, XX) рядом с другими буквами -- не буквы: «глава III»
    -- русская строка; строка только из них («MIX», «III») -- латиница.

    allowed -- языки прогона (base_languages по ключам balancer.lang); меняет только
    фолбэк неразличимых письменностей: при allowed без "ru" но c "sr" чистая кириллица
    (по одному тексту неразличимая между ru и sr) относится к sr (иначе настоящий
    сербский текст вроде «БЕОГРАД СКУПШТИНА» терялся бы в ru и отбраковывался в
    sr-конфиге как out_of_range). Если в allowed также нет "en", то же правило касается
    и чистой латиницы без диакритики: она неразличима между en и sr, а бина "en" в
    осях sr-конфига нет -- без фолбэка такие строки уходили бы во весь out_of_range.
    При "ru" в allowed или без allowed поведение прежнее (равенство -> ru); если ни ru,
    ни sr не разрешены -- честная деградация к прежнему правилу. При "en" в allowed
    латиница остаётся en, как и раньше."""
    if allowed is not None:
        allowed = frozenset(allowed)
    without_roman = ROMAN_WORD.sub("", text)
    if CYRILLIC.search(without_roman) or _LATIN.search(without_roman):
        text = without_roman  # «глава III» -- ru; строка из одних «MIX»/«III» -- считаем как есть
    if _GEORGIAN.search(text):
        return "ka"
    if _SR_SPECIAL.search(text):
        return "sr"
    cyrillic = len(CYRILLIC.findall(text))
    latin = len(_LATIN.findall(text))
    if cyrillic == 0 and latin == 0:
        return "none"
    if (allowed is not None and "sr" in allowed and "ru" not in allowed
            and (cyrillic >= latin or "en" not in allowed)):
        return "sr"
    return "ru" if cyrillic >= latin else "en"


def text_features(text: str, allowed: Iterable[str] | None = None) -> LineFeatures:
    """Признаки текста; allowed -- языки прогона для контекстного кириллического
    фолбэка detect_lang (None -- слепое прежнее поведение)."""
    lang = detect_lang(text, allowed)
    script = detect_script(text)
    if lang == "sr" and script is None:
        # Чистая сербская кириллица/латиница без specials (напр. "grad Beograd"):
        # различаем по базовой письменности, чтобы латиница не уходила в sr:sr_cyr.
        cyr = len(CYRILLIC.findall(text))
        lat = len(_LATIN.findall(text))
        if cyr or lat:
            script = "sr_cyr" if cyr >= lat else "sr_lat"
    return LineFeatures(
        length=len(text),
        lang=lang,
        number_digits=tuple(len(m) for m in _NUMBER.findall(text)),
        # многоточие (две и более точки подряд) в знаки не входит: оно не точка, и квота точки (15 %) не должна
        # решать, сколько строк с «...» попадёт в датасет -- их доля задаётся отдельно (punctuation.ellipsis_share)
        punct_marks=tuple(ch for ch in _DOT_RUN.sub("", text) if unicodedata.category(ch)[0] in "PS"),
        script=script,
    )


def style_label(bold: bool, italic: bool) -> str:
    if bold and italic:
        return "bold_italic"
    if bold:
        return "bold"
    return "italic" if italic else "regular"


def _family_key(name: str) -> str:
    return _NON_ALNUM.sub("", name.lower())


def match_family(pdf_font_name: str, families: Iterable[str]) -> str | None:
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
