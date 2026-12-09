"""
Фаза 2: текст под спецификацию строки.

ru/en -- слова Faker нужной локали, обрезка по границе слова так, чтобы
длина попала в бин; число заданной длины вставляется отдельным словом,
редкий символ -- словом, где он есть; затем знаки препинания
(punctuation.decorate), изредка отточие (punctuation.add_leader) и КАПС.
none -- строка из чисел и знаков (даты, номера, суммы, коды), без букв.
ka/sr (и любой язык без локали Faker) -- слова из реестра balancer.words_source:
взвешенный пул источников на язык (файлы слов с glob и Faker-локали); старый ключ
balancer.words_file продолжает работать (deprecation warning, источник с весом 1.0).
У языка без источника строка честно пропускается (диагностика -- в run.phase2_texts).
"""
from __future__ import annotations

import glob
import random
from collections.abc import Sequence
from pathlib import Path

from faker import Faker

from .alphabet import CAPS_ONLY_UPPER as _CAPS_ONLY_UPPER
from .features import detect_script
from .line_plan import LineSpec
from .punctuation import LEADER_MAX, LEADER_MIN, add_leader, decorate
from .roman import ROMAN_WORD, roman_phrase

_LOCALES = {"ru": "ru_RU", "en": "en_US"}
# Языки со встроенными словами из Faker; остальные (ka/sr) берут слова из
# balancer.words_source (или устаревшего balancer.words_file).
FAKER_LANGUAGES = frozenset(_LOCALES)
_SHORT = {"ru": ["и", "в", "с", "к", "о", "у", "я", "а", "на", "по", "не", "от", "за", "до"],
          "en": ["a", "an", "at", "by", "in", "of", "on", "to", "is", "it", "we"]}  # без «I»: это и римская единица
# Захарадкоженные списки -- ПРИОРИТЕТНЫЙ пример для ru/en (план multialphabet-generation,
# задача 3): для новых языков короткие слова выводятся из собственного словаря языка
# (_short_words), а резервы редких букв -- из выборки и полного vocabularia языка
# (rare_word); правки кода под новый язык не нужны.


# Слова с редкими буквами -- приоритетный пример ru/en на случай, если в выборке
# Faker их нет (ё в словаре Faker ru почти не встречается). Для других языков
# резерв редкой буквы ищется в собственных словарях языка (rare_word -> file_words).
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


def _load_words_file(path: str) -> list[str]:
    """Слова из файла (разделены любым пробелом), в нижнем регистре, уникальные
    в порядке первого вхождения. Пустой список -- файл отсутствует/не читается/пуст."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return []
    return list(dict.fromkeys(w.lower() for w in text.split() if w.strip()))


def _expand_paths(pattern: str) -> list[str]:
    """Один путь или glob-шаблон -> отсортированный список существующих файлов
    (детерминированный порядок для воспроизводимости под seed)."""
    matches = sorted(p for p in glob.glob(pattern) if Path(p).is_file())
    return matches or ([pattern] if Path(pattern).is_file() else [])


class TextSource:
    """Поток слов по языкам, воспроизводимый при заданном seed.

    Источники на язык -- взвешенный пул (balancer.words_source): файлы слов
    (в том числе glob-пути) и Faker-локали; устаревший balancer.words_file работает
    как источник с весом 1.0. Языки без явных источников сохраняют встроенное
    поведение: ru/en -- Faker (_LOCALES).

    Псевдоключи "<язык>:<скрипт>" (balancer.lang, вариант A) обслуживаются так:
    сначала источники языка с меткой script == скрипт, иначе -- источники без метки.
    Непрочитанные/пустые файлы и недоступные Faker-локали честно деградируют
    (warn один раз на источник): фаза 2 пропускает такие строки, а не падает."""

    def __init__(self, seed: int | None, words_files: dict[str, str] | None = None,
                 words_source: dict[str, list[dict]] | None = None, warn=None):
        self._seed = seed
        self._warn = warn
        self._fakers: dict[str, Faker] = {}
        for lang, locale in _LOCALES.items():
            faker = Faker(locale)
            faker.seed_instance(seed)
            self._fakers[lang] = faker
        self._faker_instances: dict[str, Faker] = {}
        # базовый язык -> список источников {kind, words|locale, weight, script}
        self._pools: dict[str, list[dict]] = {}
        for lang, path in (words_files or {}).items():  # устаревший words_file: вес 1.0, без скрипта
            self._add_path_entry(lang, path, 1.0, None)
        for lang, entries in (words_source or {}).items():
            for entry in entries:
                weight = float(entry.get("weight", 1.0))
                script = entry.get("script")
                if "faker" in entry:
                    self._add_faker_entry(lang, entry["faker"], weight, script)
                else:
                    self._add_path_entry(lang, entry["path"], weight, script)
        for pool in self._pools.values():
            self._dedupe(pool)
        self._rng = random.Random(seed)

    def _warn_once(self, message: str) -> None:
        if self._warn is not None:
            self._warn(message)

    def _add_path_entry(self, lang: str, pattern: str, weight: float, script: str | None) -> None:
        paths = _expand_paths(pattern)
        words: list[str] = []
        seen: set[str] = set()
        readable = False
        for path in paths:
            try:
                Path(path).read_text(encoding="utf-8")
                readable = True
            except OSError:
                continue
            for word in _load_words_file(path):
                if word not in seen:
                    seen.add(word)
                    words.append(word)
        if not words:
            cause = "нет совпадений glob-пути" if not paths or len(paths) > 1 and not readable else f"из {pattern!r}"
            self._warn_once(f"balancer.words_source.{lang}: не загружено ни слова {cause} "
                            f"-- фаза 2 будет пропускать {lang}-строки без этого источника")
            return
        self._pools.setdefault(lang, []).append(
            {"kind": "file", "words": words, "weight": weight, "script": script})

    def _add_faker_entry(self, lang: str, locale: str, weight: float, script: str | None) -> None:
        try:
            faker = Faker(locale)
            faker.seed_instance(self._seed)
        except Exception as error:  # нет такой локали у установленного Faker -- честная деградация
            self._warn_once(f"balancer.words_source.{lang}: Faker-локаль {locale!r} недоступна ({error}) "
                            f"-- фаза 2 будет пропускать {lang}-строки без этого источника")
            return
        self._faker_instances[locale] = faker
        self._pools.setdefault(lang, []).append(
            {"kind": "faker", "locale": locale, "weight": weight, "script": script})

    @staticmethod
    def _dedupe(pool: list[dict]) -> None:
        """Дедупликация слов между источниками одного языка (как раньше делал
        _load_words_file внутри файла): слово остаётся у первого источника-владельца."""
        seen: set[str] = set()
        for entry in pool:
            if entry["kind"] != "file":
                continue
            kept = [w for w in entry["words"] if w not in seen]
            seen.update(kept)
            entry["words"] = kept
        pool[:] = [e for e in pool if e["kind"] != "file" or e["words"]]

    def _entries_for(self, lang: str) -> list[dict]:
        """Источники языка; псевдоключ '<язык>:<скрипт>' -- сначала tagged этим
        скриптом, иначе все источники без метки. Пустой список -- источника нет."""
        base, _, script = lang.partition(":")
        pool = self._pools.get(base, [])
        if not script:
            return pool
        tagged = [e for e in pool if e["script"] == script]
        return tagged or [e for e in pool if not e["script"]]

    def __contains__(self, lang: str) -> bool:
        base, _, _ = lang.partition(":")
        return bool(self._entries_for(lang)) or (":" not in lang and base in self._fakers)

    def words(self, lang: str, n: int) -> list[str]:
        entries = self._entries_for(lang)
        base, _, script = lang.partition(":")
        if not entries:
            if base in self._fakers:
                return self._fakers[base].words(n)
            return []
        total = sum(e["weight"] for e in entries)
        raw = [n * e["weight"] / total for e in entries]
        counts = [int(r) for r in raw]
        for i in sorted(range(len(raw)), key=lambda i: -(raw[i] - counts[i]))[: n - sum(counts)]:
            counts[i] += 1  # остаток -- источникам с наибольшими дробными частями (детерминированно)
        out: list[str] = []
        contributors = 0
        for entry, count in zip(entries, counts):
            if not count:
                continue
            contributors += 1
            if entry["kind"] == "faker":
                out += self._faker_instances[entry["locale"]].words(count)
            else:
                out += self._prefer_script_words(entry["words"], script, count)
        if contributors > 1:
            self._rng.shuffle(out)
        return out

    def _prefer_script_words(self, words: list[str], script: str | None, count: int) -> list[str]:
        """count слов из файлового источника. Для псевдоключа '<язык>:<скрипт>'
        сначала берутся слова, где detect_script подтверждает этот скрипт: строка
        только из общих букв (без решающих символов) ложится в первый псевдобин
        языка и ломала бы раскладку письменностей (чистая латиница без гаицы
        попадала бы в sr:sr_cyr вместо sr:sr_lat). Решающих слов нет -- обычная
        выборка, поведение как раньше."""
        if not script:
            return self._rng.choices(words, k=count)
        matched = [w for w in words if detect_script(w) == script]
        if not matched:
            return self._rng.choices(words, k=count)
        rest = [w for w in words if detect_script(w) != script]
        if not rest:  # все слова решающие -- выборка из них
            return self._rng.choices(matched, k=count)
        picked = self._rng.choices(matched, k=min(count, len(matched)))
        if len(picked) < count:
            picked += self._rng.choices(rest, k=count - len(picked))
        return picked

    def file_words(self, lang: str) -> list[str] | None:
        """Объединённый список слов языка из всех его файловых источников
        (все письменности); None -- у языка только Faker-источники или их нет."""
        base, _, _ = lang.partition(":")
        merged = [w for e in self._pools.get(base, []) if e["kind"] == "file" for w in e["words"]]
        return merged or None


def no_word_source_error(lang: str) -> ValueError:
    """У языка нет источника слов: установленному Faker нет такой локали и
    balancer.words_source (или words_file) не дал ни одного читаемого источника."""
    return ValueError(
        f"No word source for language {lang!r}: the installed Faker provides locales only for "
        f"{', '.join(sorted(_LOCALES))}. For {lang!r} add sources to balancer.words_source "
        f"(word files, optionally by glob, or Faker locales with weights) or take the lines via balancer.sources."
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
    if not words:
        full = source.file_words(lang)  # у файлового источника ищем по всему словарю
        if full:
            words = [w for w in full if lower in w]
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


def _short_words(lang: str, source: TextSource, rng: random.Random) -> list[str] | None:
    """Короткие слова для бина 1-2 символа: захарадкоженный список ru/en -- приоритет;
    для новых языков выводятся из самых коротких слов собственного словаря языка (новый язык
    не требует правок кода). None -- вывести нечего (длина >= порога): вызывающий
    берёт слова обычного выбора."""
    base, _, _ = lang.partition(":")
    hardcoded = _SHORT.get(base)
    if hardcoded:
        return hardcoded
    sample = source.words(lang, 60)
    candidates = sorted({w for w in sample if 1 < len(w) <= 4}, key=len)
    return candidates[:8] if len(candidates) >= 3 else None


def _base_words(spec: LineSpec, source: TextSource, rng: random.Random, number: str | None) -> list[str]:
    _lo, hi = spec.length
    if hi > 2:
        words = source.words(spec.lang, hi // 3 + 4)
    else:
        short = _short_words(spec.lang, source, rng)  # у ka/sr списка нет -- выводим из словаря языка
        words = rng.sample(short, 3) if short else source.words(spec.lang, 3)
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
    text, _ = decorate(words, spec.lang.split(":")[0], spec.marks, spec.combo, spec.cluster, rng)  # кавычки -- по базовому языку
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
    if spec.lang != "none" and (source is None or spec.lang not in source):
        # Честная деградация: спец пропускается (диагностика -- в run.phase2_texts и warn TextSource)
        return None
    for _ in range(_ATTEMPTS):
        text = _numeric_line(spec, digit_shares, rng) if spec.lang == "none" else _letters_line(spec, source, rng)
        if text is not None and lo <= len(text) <= hi:
            return text
    return None
