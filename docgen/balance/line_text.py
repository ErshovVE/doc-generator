"""
Фаза 2: текст под спецификацию строки.

ru/en -- слова Faker нужной локали, обрезка по границе слова так, чтобы
длина попала в бин; число заданной длины вставляется отдельным словом,
редкий символ -- словом, где он есть; затем знаки препинания
(punctuation.decorate), изредка отточие (punctuation.add_leader) и КАПС.
none -- строка из чисел и знаков (даты, номера, суммы, коды), без букв.
"""
from __future__ import annotations

import random
from collections.abc import Sequence

from faker import Faker

from .alphabet import CAPS_ONLY_UPPER as _CAPS_ONLY_UPPER
from .line_plan import LineSpec
from .punctuation import LEADER_MAX, LEADER_MIN, add_leader, decorate
from .roman import ROMAN_WORD, roman_phrase

_LOCALES = {"ru": "ru_RU", "en": "en_US"}
_SHORT = {"ru": ["и", "в", "с", "к", "о", "у", "я", "а", "на", "по", "не", "от", "за", "до"],
          "en": ["a", "an", "at", "by", "in", "of", "on", "to", "is", "it", "we"]}  # без «I»: это и римская единица


# Слова с редкими буквами -- на случай, если в выборке Faker их нет (ё в словаре
# Faker ru почти не встречается).
_RARE_WORDS = {
    "ё": "ещё её всё ёлка жёлтый тёмный лёгкий щётка счёт отчёт учёт идёт берёза звёзды приём объём",
    "ъ": "объект объём подъезд съезд въезд разъём объявление съёмка отъезд изъян подъём субъект",
    "э": "это этаж экран эксперт электрон эпоха экзамен поэт дуэль",
    "щ": "щука ещё площадь общество щит щель помощь товарищ",
    "ю": "юг юбка рюкзак каюта брюки юрист",
    "ф": "факт фирма фонд кофе телефон график",
    "й": "йод йога край мой новый старый",
    "q": "quick quiet quote query queen quality square equal liquid unique",
    "z": "zero zone size lazy puzzle prize freeze zoom crazy",
    "j": "job just join jury major object subject enjoy jacket",
    "x": "box tax next index exact extra fix mix oxygen",
}
_WORD_SAMPLE = 300


class TextSource:
    """Поток слов Faker по языкам; воспроизводим при заданном seed."""

    def __init__(self, seed: int | None):
        self._fakers: dict[str, Faker] = {}
        for lang, locale in _LOCALES.items():
            faker = Faker(locale)
            faker.seed_instance(seed)
            self._fakers[lang] = faker

    def __contains__(self, lang: str) -> bool:
        return lang in self._fakers

    def words(self, lang: str, n: int) -> list[str]:
        return self._fakers[lang].words(n)


def no_word_source_error(lang: str) -> ValueError:
    """У языка нет источника слов Faker: установленному Faker нет такой локали.
    У ka нет годной грузинской локали (ka-контент -- только wikipedia), у sr нет sr_RS
    в этой версии Faker -- фаза 2 такие строки не генерирует."""
    return ValueError(
        f"No Faker word source for language {lang!r}: the installed Faker provides locales only for "
        f"{', '.join(sorted(_LOCALES))}. For ka/sr there is no usable Faker locale (ka is wikipedia-only; "
        f"sr_RS is absent in this Faker version) -- generate ka/sr lines via balancer.sources (existing "
        f"documents) or docgen.generate with content_source=wikipedia."
    )


def _number(digits: int, rng: random.Random) -> str:
    first = str(rng.randint(1, 9)) if digits > 1 else str(rng.randint(0, 9))
    return first + "".join(str(rng.randint(0, 9)) for _ in range(digits - 1))


def _fit_words(words: Sequence[str], lo: int, hi: int, target: int) -> list[str] | None:
    """Префикс слов с длиной (через пробел) в [lo, hi], ближайший к target."""
    best, length = None, -1
    for k, word in enumerate(words, start=1):
        length += len(word) + 1
        if length > hi:
            break
        if length >= max(lo, 1) and (best is None or abs(length - target) < abs(sum(map(len, best)) + len(best) - 1 - target)):
            best = list(words[:k])
    return best


def rare_word(char: str, lang: str, source: TextSource, rng: random.Random) -> str | None:
    """Слово с символом char: из выборки Faker или запасного списка; заглавная
    буква -- слово, которое с неё начинается."""
    lower = char.lower()
    words = [w for w in source.words(lang, _WORD_SAMPLE) if lower in w]
    words += _RARE_WORDS.get(lower, "").split()
    if char != lower and char not in _CAPS_ONLY_UPPER:
        words = [w.capitalize() for w in words if w.startswith(lower)] or [lower.upper() + w for w in words[:1]]
    return rng.choice(words) if words else None


def _mark_reserve(spec: LineSpec) -> int:
    return 2 * len(spec.marks) + (len(spec.combo) + 1 if spec.combo else 0) + (4 if spec.cluster else 0)


def _leader_reserve(spec: LineSpec, rng: random.Random) -> int:
    """Место под отточие (с пробелами): от минимума до двух третей строки."""
    if not spec.leader:
        return 0
    lo = LEADER_MIN + 2
    return rng.randint(lo, max(lo, min(LEADER_MAX, 2 * spec.length[1] // 3)))


def _base_words(spec: LineSpec, source: TextSource, rng: random.Random, number: str | None) -> list[str]:
    _lo, hi = spec.length
    words = source.words(spec.lang, hi // 3 + 4) if hi > 2 else rng.sample(_SHORT[spec.lang], 3)
    if rng.random() < 0.5:
        words[0] = words[0].capitalize()
    rare = [rare_word(spec.boost, spec.lang, source, rng) for _ in range(2 if hi > 60 else 1)] if spec.boost else []
    roman = roman_phrase(spec.lang, rng) if spec.roman else None
    extra = [w for w in [number, roman, *rare] if w]
    for word in extra:
        words.insert(rng.randint(0, min(len(words), 2)), word)
    return words


def _letters_line(spec: LineSpec, source: TextSource, rng: random.Random) -> str | None:
    lo, hi = spec.length
    reserve = _mark_reserve(spec) + _leader_reserve(spec, rng)
    target = rng.randint(lo, hi) - reserve
    number = _number(spec.digits, rng) if spec.digits else None
    words = _fit_words(_base_words(spec, source, rng, number), max(1, lo - reserve), hi - reserve, target)
    if not words or (number is not None and number not in words):
        return None
    if spec.leader and number is not None:
        words = [w for w in words if w != number] + [number]  # номер страницы -- после точек
    if spec.roman and not any(ROMAN_WORD.fullmatch(w) for w in " ".join(words).split()):
        return None  # римское число не поместилось -- другая попытка
    text, _ = decorate(words, spec.lang, spec.marks, spec.combo, spec.cluster, rng)
    if spec.leader:
        text = add_leader(text, spec.length, rng, numbered=number is not None)
        if text is None:
            return None
    if spec.caps or (spec.boost and spec.boost in _CAPS_ONLY_UPPER):
        text = text.upper()
    return text


def _numeric_line(spec: LineSpec, digit_shares: Sequence[float], rng: random.Random) -> str:
    """Строка без букв: числа через пробел, длина в бине. Знаки -- только из spec.marks
    (их расставляет тот же `decorate`, что и в строках с буквами, но числа тоже склеиваются:
    «12-34», «5/6»): иначе их доля не управляется квотами, а строка «без знаков» по плану
    оказывалась бы со знаками."""
    lo, hi = spec.length
    reserve = 2 * len(spec.marks)
    target = rng.randint(lo, hi) - reserve
    lo = max(1, lo - reserve)
    digits_pool = list(range(1, len(digit_shares) + 1))
    numbers: list[str] = []
    used = 0
    while True:
        room = target - used - (1 if numbers else 0)
        if room < 1:
            break
        options = [d for d in digits_pool if d <= room]
        weights = [digit_shares[d - 1] + 1e-9 for d in options]
        numbers.append(_number(rng.choices(options, weights=weights)[0], rng))
        used += (1 if len(numbers) > 1 else 0) + len(numbers[-1])
        if used >= lo and rng.random() < 0.3:
            break
    text, _ = decorate(numbers, "none", spec.marks, None, False, rng, numeric=True)
    return text


_ATTEMPTS = 8


def make_text(spec: LineSpec, source: TextSource, digit_shares: Sequence[float],
              rng: random.Random) -> str | None:
    """Текст строки или None, если под спецификацию не собрать (редко: очень
    короткий бин с длинными словами). Каждая попытка -- с новой целевой длиной."""
    lo, hi = spec.length
    if spec.lang != "none" and spec.lang not in source:
        raise no_word_source_error(spec.lang)
    for _ in range(_ATTEMPTS):
        text = _numeric_line(spec, digit_shares, rng) if spec.lang == "none" else _letters_line(spec, source, rng)
        if text is not None and lo <= len(text) <= hi:
            return text
    return None
