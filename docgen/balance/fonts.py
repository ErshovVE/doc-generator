"""
Что умеет каждый шрифт из balancer.fonts: какие начертания у него настоящие
и какие символы он рисует. Спрашиваем fontconfig -- через него шрифт выбирает
и LibreOffice.

Начертание настоящее, если на запрос (жирный, курсив) fontconfig отдаёт файл
шрифта этого семейства, чьё PostScript-имя ocr_markup распознаёт как то же
начертание. Иначе LibreOffice рисует его сам (утолщает, наклоняет), а в PDF
остаётся имя обычного файла -- строка извлекается как обычная, и квота
жирного/курсива для такого шрифта никогда бы не набралась.

Символы -- пересечение наборов символов файлов настоящих начертаний: символа
нет в шрифте -- LibreOffice подставит его из другого шрифта, и строка
разъедется на куски с разными шрифтами. Символ, который в шрифте есть, но
нарисован пустым местом (MM2: «&»), тоже считается отсутствующим: на картинке
его нет, а в метке был бы.

Шрифт, которому нечем нарисовать большую долю строк (Inra: ни цифр, ни
скобок, ни двоеточия), исключается до старта: такие строки ему не отдаются,
его квота к концу прогона остаётся только в строках, которых нет в остатках
других осей, и баланс по шрифту не сходится.
"""
from __future__ import annotations

import dataclasses
import re
import shutil
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .alphabet import DIGITS, EN_LOWER, KA, RU_LOWER, SR_CYR, SR_LAT
from .config import STYLE_KEYS as STYLES
from .config import BalancerConfig
from .features import match_family, style_label
from .line_plan import MARKS_PER_LINE_WEIGHTS

# Как ocr_markup/backend/pdf_extract.py определяет начертание по имени шрифта в PDF.
_BOLD_NAME = re.compile(r"bold|black|heavy|semibold|demi", re.IGNORECASE)
_ITALIC_NAME = re.compile(
    r"italic|oblique|(?:[-_]|bold|black|heavy|semibold|demi|light|medium|regular)it\b",
    re.IGNORECASE,
)
# Запрос fontconfig на каждое начертание.
_REQUEST = {
    "regular": ":weight=regular:slant=roman",
    "italic": ":weight=regular:slant=italic",
    "bold": ":weight=bold:slant=roman",
    "bold_italic": ":weight=bold:slant=italic",
}
# Символы, которые fontconfig в строке шаблона читает как разделители
# ("Singfried-01" иначе -- семейство "Singfried" размером 01).
_PATTERN_SPECIAL = re.compile(r"([\\\-:,])")
_FORMAT = "%{family}\t%{postscriptname}\t%{file}\t%{charset}"
_TIMEOUT_S = 30
_BLANK_PROBE_PX = 48

# Буквы каждого языка и письменности -- для проверки, нарисует ли шрифт строки этого языка.
_LANG_LETTERS = {
    "ru": RU_LOWER + RU_LOWER.upper(),
    "en": EN_LOWER + EN_LOWER.upper(),
    "ka": KA,
    "sr": SR_CYR + SR_CYR.upper() + SR_LAT + SR_LAT.upper(),
    "sr:sr_cyr": SR_CYR + SR_CYR.upper(),
    "sr:sr_lat": SR_LAT + SR_LAT.upper() + EN_LOWER + EN_LOWER.upper(),
}


@dataclass(frozen=True)
class Face:
    families: tuple[str, ...]
    postscript: str
    file: str
    charset: frozenset[int]


@dataclass(frozen=True)
class FontInfo:
    family: str
    styles: frozenset[str]  # настоящие начертания
    charset: frozenset[int] | None  # None -- не проверялось (нет fontconfig)
    problem: str = ""  # почему шрифт нельзя использовать; пусто -- можно
    files: tuple[str, ...] = ()  # файлы настоящих начертаний

    @property
    def usable(self) -> bool:
        return not self.problem and bool(self.styles)

    @property
    def complete(self) -> bool:
        """Все четыре начертания: такой шрифт годится для обычных документов фазы 1."""
        return self.usable and self.styles == frozenset(STYLES)

    def missing(self, chars: Iterable[str]) -> str:
        """Символы, которых в шрифте нет (пробелы не считаются)."""
        if self.charset is None:
            return ""
        return "".join(sorted({c for c in chars if not c.isspace() and ord(c) not in self.charset}))


def parse_charset(text: str) -> frozenset[int]:
    """'20-7e a0 401' (шестнадцатеричные диапазоны fontconfig) -> коды символов."""
    codes = set()
    for part in text.split():
        lo, _, hi = part.partition("-")
        codes.update(range(int(lo, 16), int(hi or lo, 16) + 1))
    return frozenset(codes)


def parse_face(line: str) -> Face | None:
    parts = line.rstrip("\n").split("\t")
    if len(parts) != 4:
        return None
    families, postscript, file, charset = parts
    return Face(tuple(f.strip() for f in families.split(",")), postscript, file, parse_charset(charset))


def fc_family(family: str) -> str:
    """Имя семейства, экранированное для шаблона fc-match."""
    return _PATTERN_SPECIAL.sub(r"\\\1", family)


def _fc_match(pattern: str) -> Face | None:
    done = subprocess.run(["fc-match", "-f", _FORMAT, pattern], capture_output=True, text=True,
                          timeout=_TIMEOUT_S, check=False)
    return parse_face(done.stdout) if done.returncode == 0 else None


def face_style(face: Face) -> str:
    return style_label(bool(_BOLD_NAME.search(face.postscript)), bool(_ITALIC_NAME.search(face.postscript)))


def describe(family: str, faces: dict[str, Face | None]) -> FontInfo:
    """Начертания и символы семейства по ответам fontconfig на четыре запроса."""
    regular = faces.get("regular")
    if regular is None or family.lower() not in (f.lower() for f in regular.families):
        return FontInfo(family, frozenset(), None, "not installed (fontconfig substitutes another family)")
    real: list[tuple[str, Face]] = []
    for style in STYLES:
        face = faces.get(style)
        if face is not None and face.families == regular.families and face_style(face) == style:
            real.append((style, face))
    if not real:
        return FontInfo(family, frozenset(), None, f"no face is recognized by its PDF name ({regular.postscript})")
    wrong = [face.postscript for _, face in real if match_family(face.postscript, [family]) != family]
    if wrong:
        return FontInfo(family, frozenset(), None, f"PDF font name not matched to the family: {', '.join(wrong)}")
    charset = frozenset.intersection(*(face.charset for _, face in real))
    files = tuple(dict.fromkeys(face.file for _, face in real))
    return FontInfo(family, frozenset(style for style, _ in real), charset, files=files)


def blank_chars(file: str, chars: Iterable[str]) -> frozenset[int]:
    """Символы, которые файл рисует пустым местом (рамка глифа нулевой площади).
    Отсутствующий символ сюда не попадает: вместо него рисуется заглушка .notdef,
    его отсекает набор символов fontconfig."""
    from PIL import ImageFont

    font = ImageFont.truetype(file, _BLANK_PROBE_PX)
    blank = set()
    for char in chars:
        left, top, right, bottom = font.getbbox(char)
        if not char.isspace() and (right - left) * (bottom - top) == 0:
            blank.add(ord(char))
    return frozenset(blank)


def without_blanks(info: FontInfo, chars: Sequence[str]) -> FontInfo:
    if not info.usable or info.charset is None or not info.files:
        return info
    blank = frozenset().union(*(blank_chars(file, chars) for file in info.files))
    return dataclasses.replace(info, charset=info.charset - blank) if blank else info


def probe_fonts(families: Sequence[str], alphabet: Sequence[str] = ()) -> dict[str, FontInfo]:
    """FontInfo каждого семейства; символы alphabet, нарисованные пустым местом,
    исключаются из набора. Без fontconfig (юнит-тесты вне Docker) -- все
    начертания и символы считаются доступными, как было до проверки."""
    if shutil.which("fc-match") is None:
        return {f: FontInfo(f, frozenset(STYLES), None) for f in families}
    return {f: without_blanks(describe(f, {s: _fc_match(fc_family(f) + q) for s, q in _REQUEST.items()}), alphabet)
            for f in families}


def unrenderable_share(info: FontInfo, cfg: BalancerConfig) -> float:
    """Оценка доли строк датасета, которые шрифт не нарисует: строки с числом,
    если нет хоть одной цифры; ru/en-строки, если нет хоть одной буквы языка;
    строки со знаками -- по долям знаков из конфига и числу знаков в строке
    фазы 2 (1-3). Оценка снизу: редкие символы алфавита, сочетания и кучки знаков не учтены."""
    if info.charset is None:
        return 0.0
    marks = cfg.punctuation.marks
    total = sum(marks.values())
    lacking = sum(w for m, w in marks.items() if info.missing(m)) / total if total else 0.0
    line_has_lacking = sum(w * (1.0 - (1.0 - lacking) ** n) for n, w in MARKS_PER_LINE_WEIGHTS)
    parts = [
        cfg.numbers.line_share if info.missing(DIGITS) else 0.0,
        cfg.punctuation.line_share * line_has_lacking,
    ]
    # Язык из конфига (включая псевдоключи "<язык>:<скрипт>"): шрифт без букв языка/скрипта не нарисует его строки.
    for lang, share in cfg.lang.items():
        letters = _LANG_LETTERS.get(lang) or _LANG_LETTERS.get(lang.partition(":")[0], "")
        if letters and info.missing(letters):
            parts.append(share)
    renderable = 1.0
    for share in parts:
        renderable *= 1.0 - share
    return 1.0 - renderable


def skip_sparse(fonts: dict[str, FontInfo], cfg: BalancerConfig) -> dict[str, FontInfo]:
    """Шрифты, которые не нарисуют больше font_max_unrenderable строк, -- с problem (SKIPPED в логе)."""
    out = {}
    for family, info in fonts.items():
        share = unrenderable_share(info, cfg) if info.usable else 0.0
        if share > cfg.font_max_unrenderable:
            info = dataclasses.replace(info, problem=(
                f"cannot draw ~{share:.0%} of lines (limit {cfg.font_max_unrenderable:.0%}): too few digits/marks/letters"))
        out[family] = info
    return out


def font_summary(info: FontInfo, alphabet: Iterable[str]) -> str:
    """Строка лога: начертания и символы словаря, которых нет."""
    if not info.usable:
        return f"{info.family}: SKIPPED - {info.problem}"
    styles = "all styles" if info.complete else "/".join(s for s in STYLES if s in info.styles)
    missing = info.missing(alphabet)
    return f"{info.family}: {styles}" + (f"; missing {missing}" if missing else "")


def styles_of(fonts: dict[str, FontInfo]) -> dict[str, frozenset[str]]:
    return {family: info.styles for family, info in fonts.items()}


def phase1_fonts(fonts: dict[str, FontInfo], alphabet: Iterable[str]) -> list[str]:
    """Шрифты для обычных документов фазы 1: там жирный/курсив и любые символы
    выпадают случайно, поэтому только семейства со всеми начертаниями и всем алфавитом."""
    chars = list(alphabet)
    return [family for family, info in fonts.items() if info.complete and not info.missing(chars)]
