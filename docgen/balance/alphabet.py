"""
Алфавит модели и покрытие символов.

Алфавит -- все символы, которые OCR-модель должна уметь читать: русские и
английские буквы (строчные и заглавные), цифры, 36 знаков (дефис `-` и длинное тире `—` -- разные символы; среднее тире `–`
в словаре нет, в метке оно заменяется на `—`, см. extract.normalize_text; многоточие --
три точки подряд, отдельного символа `…` в словаре нет). По умолчанию --
встроенный набор (словарь модели); balancer.alphabet.file подменяет его полным
алфавитом из файла (все символы файла, кроме пробельных). Строки с символами
вне алфавита в датасет не попадают (отказ out_of_alphabet).

Покрытие проверяется «полом», а не квотой: частые буквы остаются частыми,
но каждый символ группы должен встретиться не реже char_floor от средней
частоты символа своей группы -- ы, ъ, й, ё и заглавные Ъ, Ы, Ь обязаны быть.
"""
from __future__ import annotations

import unicodedata
import warnings
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

RU_LOWER = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
EN_LOWER = "abcdefghijklmnopqrstuvwxyz"
KA = "აბგდევზთიკლმნოპჟრსტუფქღყშჩცძწჭხჯჰ"  # мхедрули: регистра нет (одна группа)
SR_CYR = "ђјљњћџ"  # сербская кириллица сверх русской (остальная сербская кириллица общая с русской)
SR_LAT = "čćšžđ"  # сербская латиница (гаица) сверх английской (остальная -- общая с английской)
DIGITS = "0123456789"
PUNCT = ".,!\"№;%:?()-=@#$_+/\\^&«»*'{}[]±<>~°—"  # 36 знаков словаря модели
GROUP_ORDER = ("ru_lower", "ru_upper", "en_lower", "en_upper", "ka", "sr_cyr", "sr_lat", "digits", "punct", "other")
# Письменности (скрипты) -- группы алфавита, не делящиеся на строчные/заглавные:
# их можно использовать как суффикс псевдоключа языка "<язык>:<скрипт>" в
# balancer.lang (вариант A плана multialphabet-generation). Выводится из GROUP_ORDER,
# поэтому новая группа письменности в алфавите сразу становится допустимым скриптом.
SCRIPT_GROUPS = tuple(g for g in GROUP_ORDER if not g.endswith(("_lower", "_upper")) and g not in ("digits", "punct", "other"))
CAPS_ONLY_UPPER = "ЪЫЬ"  # с этих букв слова не начинаются -- заглавными они бывают только в КАПСЕ


@dataclass(frozen=True)
class Alphabet:
    groups: dict[str, str]  # группа -> символы в порядке

    @property
    def chars(self) -> str:
        return "".join(self.groups.values())


def _group_of(char: str) -> str:
    if char in DIGITS:
        return "digits"
    if char in KA:
        return "ka"  # у мхедрули нет регистра: ни строчных, ни заглавных
    lower = char.lower()
    if lower in RU_LOWER:  # сравнение строк («a» <= x <= «z») пропускало многосимвольный lower() вроде «İ»
        return "ru_lower" if char.islower() else "ru_upper"
    if lower in EN_LOWER:
        return "en_lower" if char.islower() else "en_upper"
    if lower in SR_CYR:
        return "sr_cyr"
    if lower in SR_LAT:
        return "sr_lat"
    if unicodedata.category(char)[0] in "PS":
        return "punct"
    return "other"


def default_alphabet() -> Alphabet:
    return Alphabet({
        "ru_lower": RU_LOWER, "ru_upper": RU_LOWER.upper(), "en_lower": EN_LOWER, "en_upper": EN_LOWER.upper(),
        "digits": DIGITS, "punct": PUNCT,
    })


def load_alphabet(path: str | None) -> Alphabet:
    """Алфавит из файла (любые символы, пробельные игнорируются) или встроенный."""
    if not path:
        return default_alphabet()
    text = Path(path).read_text(encoding="utf-8")
    seen: dict[str, list[str]] = {}
    for char in dict.fromkeys(ch for ch in text if not ch.isspace()):
        seen.setdefault(_group_of(char), []).append(char)
    if other := seen.get("other"):
        warnings.warn(
            f"alphabet {path}: {len(other)} chars outside known groups -> 'other': {''.join(other)}",
            stacklevel=2,
        )
    return Alphabet({g: "".join(seen[g]) for g in GROUP_ORDER if g in seen})


@dataclass(frozen=True)
class GroupCoverage:
    group: str
    total: int
    floor: float  # минимум вхождений символа
    missing: str  # символы, которых нет вовсе
    below: tuple[tuple[str, int], ...]  # (символ, сколько есть) -- есть, но ниже пола

    @property
    def ok(self) -> bool:
        return not self.missing and not self.below


class CharStats:
    """Счётчик символов датасета (без пробельных)."""

    def __init__(self, counts: dict[str, int] | None = None):
        self.counts: Counter = Counter(counts or {})

    def add(self, text: str) -> None:
        self.counts.update(ch for ch in text if not ch.isspace())

    def coverage(self, alphabet: Alphabet, floor: float) -> list[GroupCoverage]:
        report = []
        for group, chars in alphabet.groups.items():
            total = sum(self.counts[c] for c in chars)
            minimum = floor * total / len(chars)
            missing = "".join(c for c in chars if self.counts[c] == 0)
            below = tuple((c, self.counts[c]) for c in chars if 0 < self.counts[c] < minimum)
            report.append(GroupCoverage(group, total, minimum, missing, below))
        return report

    def deficits(self, alphabet: Alphabet, floor: float) -> dict[str, float]:
        """Сколько вхождений не хватает каждому символу до пола (>0 -- дефицит)."""
        result = {}
        for cov in self.coverage(alphabet, floor):
            minimum = max(cov.floor, 1.0)
            for c in alphabet.groups[cov.group]:
                if self.counts[c] < minimum:
                    result[c] = minimum - self.counts[c]
        return result
