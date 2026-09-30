"""
Фаза 2: текст под спецификацию строки.

ru/en -- слова Faker нужной локали, обрезка по границе слова так, чтобы
длина попала в бин; число заданной длины вставляется отдельным словом.
none -- строка из чисел и знаков (даты, номера, суммы, коды), без букв.
"""
from __future__ import annotations

import random
from typing import Dict, List, Optional, Sequence

from faker import Faker

from .line_plan import LineSpec

_LOCALES = {"ru": "ru_RU", "en": "en_US"}
_SHORT = {"ru": ["и", "в", "с", "к", "о", "у", "я", "а", "на", "по", "не", "от", "за", "до"],
          "en": ["a", "I", "an", "at", "by", "in", "of", "on", "to", "is", "it", "we"]}
_SEPARATORS = [" ", ".", "/", "-", ", ", " — ", ":", " № ", " + ", " = ", "; ", " × "]
_WRAPS = [("", ""), ("(", ")"), ("№ ", ""), ("", "%"), ("+", ""), ("[", "]"), ("", ".")]


class TextSource:
    """Поток слов Faker по языкам; воспроизводим при заданном seed."""

    def __init__(self, seed: Optional[int]):
        self._fakers: Dict[str, Faker] = {}
        for lang, locale in _LOCALES.items():
            faker = Faker(locale)
            faker.seed_instance(seed)
            self._fakers[lang] = faker

    def words(self, lang: str, n: int) -> List[str]:
        return self._fakers[lang].words(n)


def _number(digits: int, rng: random.Random) -> str:
    first = str(rng.randint(1, 9)) if digits > 1 else str(rng.randint(0, 9))
    return first + "".join(str(rng.randint(0, 9)) for _ in range(digits - 1))


def _fit_words(words: Sequence[str], lo: int, hi: int, target: int) -> Optional[str]:
    """Префикс слов с длиной в [lo, hi], ближайший к target."""
    best, text = None, ""
    for word in words:
        text = f"{text} {word}" if text else word
        if len(text) > hi:
            break
        if len(text) >= lo and (best is None or abs(len(text) - target) < abs(len(best) - target)):
            best = text
    return best


def _letters_line(spec: LineSpec, source: TextSource, rng: random.Random) -> Optional[str]:
    lo, hi = spec.length
    target = rng.randint(lo, hi)
    number = _number(spec.digits, rng) if spec.digits else None
    if target <= 2 and number is None:
        pool = [w for w in _SHORT[spec.lang] if lo <= len(w) <= hi]
        return rng.choice(pool) if pool else None
    for _ in range(3):
        words = source.words(spec.lang, hi // 3 + 4)
        if rng.random() < 0.5:
            words[0] = words[0].capitalize()
        if number is not None:
            words.insert(rng.randint(0, min(len(words), 3)), number)
        text = _fit_words(words, lo, hi, target)
        if text and (number is None or number in text.split(" ")):
            return text
    return None


def _numeric_line(spec: LineSpec, digit_shares: Sequence[float], rng: random.Random) -> str:
    """Строка без букв: числа через разделители, длина в бине."""
    lo, hi = spec.length
    target = rng.randint(lo, hi)
    digits_pool = list(range(1, len(digit_shares) + 1))
    prefix, suffix = rng.choice(_WRAPS)
    if len(prefix) + len(suffix) + 1 > target:
        prefix, suffix = "", ""
    text = ""
    while True:
        separator = rng.choice(_SEPARATORS) if text else ""
        room = target - len(prefix) - len(suffix) - len(text) - len(separator)
        if room < 1:
            break
        options = [d for d in digits_pool if d <= room]
        weights = [digit_shares[d - 1] + 1e-9 for d in options]
        text += separator + _number(rng.choices(options, weights=weights)[0], rng)
        if len(prefix) + len(text) + len(suffix) >= lo and rng.random() < 0.3:
            break
    return prefix + text + suffix


_ATTEMPTS = 8


def make_text(spec: LineSpec, source: TextSource, digit_shares: Sequence[float],
              rng: random.Random) -> Optional[str]:
    """Текст строки или None, если под спецификацию не собрать (редко: очень
    короткий бин с длинными словами). Каждая попытка -- с новой целевой длиной."""
    lo, hi = spec.length
    for _ in range(_ATTEMPTS):
        text = _numeric_line(spec, digit_shares, rng) if spec.lang == "none" else _letters_line(spec, source, rng)
        if text is not None and lo <= len(text) <= hi:
            return text
    return None
