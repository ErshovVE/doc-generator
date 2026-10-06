"""
Фаза 2: знаки препинания на естественных местах строки.

Строка -- список слов (число -- тоже слово). Каждый заказанный знак ставится
туда, где он бывает в тексте: точка/?/!/… -- в конец, запятая/;/: -- после
слова, скобки и кавычки -- вокруг 1-3 слов, тире -- между словами, дефис и
косая черта -- внутри пары слов, №/%/+ -- у числа, апостроф -- в английском
(it's), ={}<> -- парой вокруг слов, @ _ \\ ^ -- внутри пары слов, = & -- между словами,
* ° -- после слова/числа, # $ ± ~ -- перед словом/числом. Изредка -- сочетание знаков
(?!, ..., »!) или случайная кучка из 2-3 знаков в любом месте. Отдельно -- отточие
(add_leader): ряд точек перед последним словом или числом, как в оглавлении.
"""
from __future__ import annotations

import random
import re
from typing import List, Optional, Sequence, Tuple

from .alphabet import PUNCT

END_MARKS = ".?!"
AFTER_WORD = ",;:"
PAIRS = {"(": ")", ")": "(", "[": "]", "]": "[", "«": "»", "»": "«", "{": "}", "}": "{", "<": ">", ">": "<"}
OPENERS = "([«{<"
JOIN_MARKS = "/\\@_^"  # внутри пары слов: путь, почта, snake_case, степень
SPACED_MARKS = "=&—"  # отдельным знаком между словами (тире -- ещё в начале реплики и между числами)
# Типографские кавычки на картинке, прямые в метке (extract.normalize_text): так выглядят автозамены Word
TYPO_QUOTE_SHARE = 0.4
DOUBLE_QUOTE_VARIANTS = (("\u201c", "\u201d"), ("\u201e", "\u201c"), ("\u201d", "\u201d"))  # “…”, „…“, ”…”
SINGLE_QUOTE_VARIANTS = (("\u2018", "\u2019"), ("\u201a", "\u2018"))  # ‘…’, ‚…‘
EN_DASH_SHARE = 0.4  # доля тире, нарисованных средним «–»: на картинке «–», в метке «—» (extract.normalize_text)
SUFFIX_MARKS = "*°"  # после слова или числа
PREFIX_MARKS = "#$±~"  # перед словом или числом
# Сочетания знаков; закрывающая скобка/кавычка в начале -- открывающая ставится раньше.
COMBOS = ("?!", "!?", "!!", "?..", "!..", ":—", ",—", "»!", "»?", "»,", ").", "),", "?»", "!»", ".»", "\".")
ELLIPSIS = "..."  # три точки подряд: модель должна уметь их выдать; символа «…» в словаре нет
CLUSTER_CHARS = PUNCT  # кучка -- любые знаки алфавита
LEADER_MIN, LEADER_MAX = 4, 60  # отточие: столько точек, сколько нарисовано (метка = картинка)
LEADER_AT_END_SHARE = 0.2  # отточие в конце строки («Подпись ........»), остальные -- перед последним словом
LEADER_SPACE_SHARE = 0.5  # пробел между отточием и словом с каждой стороны: бывает и «Введение.....3»


_NUMBER_WORD = re.compile(r"(№ |\+)?\d+%?")


def _is_number(word: str) -> bool:
    """Число, в том числе уже со знаком: «№ 12», «+7», «15%»."""
    return bool(_NUMBER_WORD.fullmatch(word))


def _pick(rng: random.Random, indices: Sequence[int]) -> Optional[int]:
    return rng.choice(list(indices)) if indices else None


def _wrap(words: List[str], opener: str, closer: str, rng: random.Random) -> bool:
    span = rng.randint(1, min(3, len(words)))
    start = rng.randint(0, len(words) - span)
    words[start] = opener + words[start]
    words[start + span - 1] = words[start + span - 1] + closer
    return True


def _join(words: List[str], glue: str, rng: random.Random, numeric: bool = False) -> bool:
    """Склеить пару соседних слов знаком; в числовой строке склеиваются и числа («12-34», «5/6»)."""
    i = _pick(rng, [k for k in range(len(words) - 1)
                    if numeric or not _is_number(words[k]) and not _is_number(words[k + 1])])
    if i is None:
        return False
    words[i:i + 2] = [words[i] + glue + words[i + 1]]
    return True


def _place(words: List[str], mark: str, lang: str, rng: random.Random, numeric: bool = False) -> bool:
    """Ставит один знак; False -- в этой строке ему места нет."""
    numbers = [i for i, w in enumerate(words) if _is_number(w)]
    last = len(words) - 1
    if mark in END_MARKS:
        if words[last][-1:] in END_MARKS and last > 0:
            i = rng.randint(0, last - 1)  # второе предложение внутри строки
            words[i] += mark
            words[i + 1] = words[i + 1][:1].upper() + words[i + 1][1:]
        else:
            words[last] += mark
        return True
    if mark in AFTER_WORD:
        # и в конце: строка -- визуальная, абзац продолжается на следующей («слово,»)
        words[rng.randint(0, last)] += mark
        return True
    if mark in PAIRS:
        opener = mark if mark in OPENERS else PAIRS[mark]
        return _wrap(words, opener, PAIRS[opener], rng)
    if mark == '"':
        opener, closer = rng.choice(DOUBLE_QUOTE_VARIANTS) if rng.random() < TYPO_QUOTE_SHARE else ('"', '"')
        return _wrap(words, opener, closer, rng)
    if mark == "'":
        if lang == "en" and rng.random() < 0.6:
            i = rng.randint(0, last)
            if not _is_number(words[i]):
                apostrophe = "\u2019" if rng.random() < TYPO_QUOTE_SHARE else "'"
                words[i] += apostrophe + rng.choice(["s", "t", "ll", "re"])
                return True
        opener, closer = rng.choice(SINGLE_QUOTE_VARIANTS) if rng.random() < TYPO_QUOTE_SHARE else ("'", "'")
        return _wrap(words, opener, closer, rng)
    if mark == "—" and numbers and rng.random() < 0.3:
        words[numbers[0]] += "–" + str(rng.randint(1, 99))  # диапазон «5–12»: на картинке среднее, в метке «—»
        return True
    if mark in SPACED_MARKS:
        # «a = b», «слово — слово»; тире иногда -- реплика в начале строки («— Да»)
        dialogue = mark == "—" and rng.random() < 0.25
        glyph = "–" if mark == "—" and rng.random() < EN_DASH_SHARE else mark
        words.insert(0 if dialogue or not last else rng.randint(1, last), glyph)
        return True
    if mark in SUFFIX_MARKS:
        i = rng.choice(numbers) if numbers and rng.random() < 0.5 else rng.randint(0, last)
        words[i] += mark
        return True
    if mark in PREFIX_MARKS:
        i = rng.choice(numbers) if numbers and rng.random() < 0.5 else rng.randint(0, last)
        words[i] = mark + words[i]
        return True
    if mark == "-":
        if last == 0 or rng.random() < 0.2:
            i = rng.randint(0, last)  # перенос слова в конце строки («сло-»)
            if not _is_number(words[i]) and len(words[i]) > 3:
                words[i] = words[i][: rng.randint(2, len(words[i]) - 2)] + "-"
                return True
        return _join(words, "-", rng, numeric)
    if mark in JOIN_MARKS:
        return _join(words, mark, rng, numeric)
    # у одного числа -- один знак: «№ 12», «+7», «15%», но не «№ 628%»
    plain = [i for i in numbers if words[i].isdigit()]
    if mark in "№+%" and plain:
        i = rng.choice(plain)
        words[i] = words[i] + "%" if mark == "%" else ("№ " if mark == "№" else "+") + words[i]
        return True
    return False


def _combo(words: List[str], combo: str, rng: random.Random) -> None:
    i = len(words) - 1 if rng.random() < 0.7 else rng.randint(0, len(words) - 1)
    closer = combo[0]
    if closer in PAIRS and closer not in OPENERS:
        start = rng.randint(max(0, i - 2), i)
        words[start] = PAIRS[closer] + words[start]
    elif closer == '"':
        words[max(0, i - 1)] = '"' + words[max(0, i - 1)]
    words[i] += combo


def _cluster(words: List[str], rng: random.Random) -> None:
    marks = "".join(rng.choice(CLUSTER_CHARS) for _ in range(rng.randint(2, 3)))
    i = rng.randint(0, len(words) - 1)
    if rng.random() < 0.5:
        words[i] += marks
    else:
        words.insert(i, marks)


def decorate(words: Sequence[str], lang: str, marks: Sequence[str], combo: Optional[str], cluster: bool,
             rng: random.Random, numeric: bool = False) -> Tuple[str, List[str]]:
    """(строка со знаками, знаки, которые поставить не удалось). numeric -- строка из одних чисел."""
    result = list(words)
    skipped = []
    for mark in marks:
        if not result or not _place(result, mark, lang, rng, numeric):
            skipped.append(mark)
    if result and combo:
        _combo(result, combo, rng)
    if result and cluster:
        _cluster(result, rng)
    return " ".join(result), skipped


def add_leader(text: str, length: Tuple[int, int], rng: random.Random, numbered: bool = False) -> Optional[str]:
    """Отточие, как в оглавлении: «Общие положения .......... 12». Точек столько, чтобы
    строка попала в бин длины; None -- не помещается даже LEADER_MIN. numbered -- последнее
    слово строки -- номер страницы, точки всегда перед ним."""
    head, _, tail = text.rpartition(" ")
    if not head or not numbered and rng.random() < LEADER_AT_END_SHARE:
        head, tail = text, ""
    left = " " if rng.random() < LEADER_SPACE_SHARE else ""
    right = " " if tail and rng.random() < LEADER_SPACE_SHARE else ""
    fixed = len(head) + len(left) + len(right) + len(tail)
    lo, hi = max(LEADER_MIN, length[0] - fixed), min(LEADER_MAX, length[1] - fixed)
    if lo > hi:
        return None
    return head + left + "." * rng.randint(lo, hi) + right + tail
