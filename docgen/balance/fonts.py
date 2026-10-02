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
"""
from __future__ import annotations

import dataclasses
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

from .config import STYLE_KEYS as STYLES
from .features import match_family, style_label

# Как ocr_markup/backend/pdf_extract.py определяет начертание по имени шрифта в PDF.
_BOLD_NAME = re.compile(r"bold|black|heavy|semibold|demi", re.IGNORECASE)
_ITALIC_NAME = re.compile(r"italic|oblique", re.IGNORECASE)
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


@dataclass(frozen=True)
class Face:
    families: Tuple[str, ...]
    postscript: str
    file: str
    charset: FrozenSet[int]


@dataclass(frozen=True)
class FontInfo:
    family: str
    styles: FrozenSet[str]  # настоящие начертания
    charset: Optional[FrozenSet[int]]  # None -- не проверялось (нет fontconfig)
    problem: str = ""  # почему шрифт нельзя использовать; пусто -- можно
    files: Tuple[str, ...] = ()  # файлы настоящих начертаний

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


def parse_charset(text: str) -> FrozenSet[int]:
    """'20-7e a0 401' (шестнадцатеричные диапазоны fontconfig) -> коды символов."""
    codes = set()
    for part in text.split():
        lo, _, hi = part.partition("-")
        codes.update(range(int(lo, 16), int(hi or lo, 16) + 1))
    return frozenset(codes)


def parse_face(line: str) -> Optional[Face]:
    parts = line.rstrip("\n").split("\t")
    if len(parts) != 4:
        return None
    families, postscript, file, charset = parts
    return Face(tuple(f.strip() for f in families.split(",")), postscript, file, parse_charset(charset))


def fc_family(family: str) -> str:
    """Имя семейства, экранированное для шаблона fc-match."""
    return _PATTERN_SPECIAL.sub(r"\\\1", family)


def _fc_match(pattern: str) -> Optional[Face]:
    done = subprocess.run(["fc-match", "-f", _FORMAT, pattern], capture_output=True, text=True,
                          timeout=_TIMEOUT_S, check=False)
    return parse_face(done.stdout) if done.returncode == 0 else None


def face_style(face: Face) -> str:
    return style_label(bool(_BOLD_NAME.search(face.postscript)), bool(_ITALIC_NAME.search(face.postscript)))


def describe(family: str, faces: Dict[str, Optional[Face]]) -> FontInfo:
    """Начертания и символы семейства по ответам fontconfig на четыре запроса."""
    regular = faces.get("regular")
    if regular is None or family.lower() not in (f.lower() for f in regular.families):
        return FontInfo(family, frozenset(), None, "not installed (fontconfig substitutes another family)")
    real: List[Tuple[str, Face]] = []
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


def blank_chars(file: str, chars: Iterable[str]) -> FrozenSet[int]:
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


def probe_fonts(families: Sequence[str], alphabet: Sequence[str] = ()) -> Dict[str, FontInfo]:
    """FontInfo каждого семейства; символы alphabet, нарисованные пустым местом,
    исключаются из набора. Без fontconfig (юнит-тесты вне Docker) -- все
    начертания и символы считаются доступными, как было до проверки."""
    if shutil.which("fc-match") is None:
        return {f: FontInfo(f, frozenset(STYLES), None) for f in families}
    return {f: without_blanks(describe(f, {s: _fc_match(fc_family(f) + q) for s, q in _REQUEST.items()}), alphabet)
            for f in families}


def font_summary(info: FontInfo, alphabet: Iterable[str]) -> str:
    """Строка лога: начертания и символы словаря, которых нет."""
    if not info.usable:
        return f"{info.family}: SKIPPED - {info.problem}"
    styles = "all styles" if info.complete else "/".join(s for s in STYLES if s in info.styles)
    missing = info.missing(alphabet)
    return f"{info.family}: {styles}" + (f"; missing {missing}" if missing else "")


def styles_of(fonts: Dict[str, FontInfo]) -> Dict[str, FrozenSet[str]]:
    return {family: info.styles for family, info in fonts.items()}


def phase1_fonts(fonts: Dict[str, FontInfo], alphabet: Iterable[str]) -> List[str]:
    """Шрифты для обычных документов фазы 1: там жирный/курсив и любые символы
    выпадают случайно, поэтому только семейства со всеми начертаниями и всем алфавитом."""
    chars = list(alphabet)
    return [family for family, info in fonts.items() if info.complete and not info.missing(chars)]
