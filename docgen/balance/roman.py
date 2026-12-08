"""
Римские числа -- редкое вкрапление в строки фазы 2 («глава III», «XX век»,
«Part IV»). Буквы у них латинские заглавные, поэтому features.detect_lang
не считает их буквами: «глава III» -- русская строка, а не английская.
"""
from __future__ import annotations

import random
import re

_NUMERALS = ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
             (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))
# Корректная запись 1..3999, отдельным словом (не часть слова вроде «MIXER»).
ROMAN_WORD = re.compile(r"(?<![^\W\d_])(?=[MDCLXVI])M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})(?![^\W\d_])")
# Где римские числа естественны: номер главы/тома/части, век, монарх.
_CONTEXT = {
    "ru": ["глава", "том", "часть", "раздел", "статья", "век", "съезд", "этап", "уровень", "категория"],
    "en": ["Chapter", "Part", "Volume", "Section", "Book", "Act", "Henry", "Louis", "Phase", "Level"],
}


def to_roman(value: int) -> str:
    if not 1 <= value <= 3999:
        raise ValueError(f"roman numerals cover 1..3999, got {value}")
    result = []
    for number, numeral in _NUMERALS:
        count, value = divmod(value, number)
        result.append(numeral * count)
    return "".join(result)


def random_roman(rng: random.Random) -> str:
    """Чаще маленькие (I-X), реже до XL, изредка годы (MCMXCIX)."""
    roll = rng.random()
    if roll < 0.7:
        return to_roman(rng.randint(1, 10))
    if roll < 0.95:
        return to_roman(rng.randint(11, 40))
    return to_roman(rng.randint(41, 2030))


def roman_phrase(lang: str, rng: random.Random) -> str:
    """Римское число, в половине случаев -- с поясняющим словом («глава III»).
    Языкам без списка контекста (ka/sr) достаётся просто число."""
    numeral = random_roman(rng)
    context = _CONTEXT.get(lang)
    if context and rng.random() < 0.5:
        word = rng.choice(context)
        return f"{numeral} {word}" if word == "век" else f"{word} {numeral}"
    return numeral
