"""
Фаза 2: спецификации строк под оставшийся дефицит.

Совместная цель шрифт × стиль × кегль × длина -- IPF по оставшимся квотам
с маской достижимости, клетки -- систематической выборкой (несмещённой;
наибольшие остатки на тысячах клеток с долей < 1 строки систематически
перекашивали шрифты с меньшим числом допустимых клеток).
Язык, числа, знаки препинания и подчёркивание раздаются поверх: строки «без
букв» -- самым коротким спецификациям (длинная строка из одних цифр съела бы
квоты number_digits), число -- тем, где под него хватает места, знаки -- по
оставшимся долям punct_mark (№ % + -- только строкам с числом). Редкие
символы алфавита (ниже пола покрытия) подтягиваются словом, где они есть,
заглавные Ъ/Ы/Ь -- строкой КАПСОМ.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .alphabet import CAPS_ONLY_UPPER
from .features import CYRILLIC
from .planner import JOINT_AXES, ipf
from .punctuation import COMBOS
from .selector import Selector, apportion
from .targets import Targets

# Минимум символов вокруг числа в строке с буквами: число + пробел + слово.
_ROOM_AROUND_NUMBER = 2
_NUMBER_MARKS = "№%+"  # ставятся только к числу
_MARKS_PER_LINE_WEIGHTS = ((1, 0.5), (2, 0.35), (3, 0.15))
_MIN_LENGTH_FOR_COMBO = 5
_MAX_BOOST_SHARE = 0.8  # не больше 80 % строк с буквами несут «редкое» слово
_BOOST_MARGIN = 2.0  # закрывать дефицит с запасом: часть строк не пройдёт отбор


@dataclass(frozen=True)
class TextPolicy:
    combo_share: float = 0.0
    cluster_share: float = 0.0
    caps_share: float = 0.0
    roman_share: float = 0.0
    deficits: Dict[str, float] = field(default_factory=dict)  # символ -> сколько не хватает до пола


@dataclass(frozen=True)
class LineSpec:
    font: str
    style: str
    size: float
    length: Tuple[int, int]  # бин длины, включительно
    lang: str  # ru | en | none
    digits: Optional[int]  # длина числа в строке с буквами; None -- без числа
    underline: bool
    marks: Tuple[str, ...] = ()  # знаки препинания для строки с буквами
    combo: Optional[str] = None  # сочетание знаков (?!, ..., :—)
    cluster: bool = False  # случайная кучка из 2-3 знаков
    caps: bool = False  # строка КАПСОМ
    boost: Optional[str] = None  # редкий символ, который должен войти в строку
    roman: bool = False  # римское число (глава III, XX век)


def _shares(selector: Selector, axis: str) -> np.ndarray:
    """Доли для плана -- по остатку квот. У оси «по вхождениям» остаток может
    кончиться раньше строк (вхождений на строку больше, чем заложено), а
    потолок отбора растёт вместе с их числом -- тогда план берёт саму цель."""
    remaining = np.array(selector.remaining(axis), dtype=float)
    if remaining.sum() > 0:
        return remaining / remaining.sum()
    if selector.targets.axes[axis].per == "item":
        return np.array(selector.targets.axes[axis].shares, dtype=float)
    return remaining


def _joint_cells(selector: Selector, targets: Targets, mask: np.ndarray, n: int,
                 rng: random.Random) -> List[Tuple[int, ...]]:
    """n клеток систематической выборкой по совместной цели: точки
    (u + k) / n на накопленной сумме в порядке font, style, size, length --
    шрифт и стиль выходят точно (±1), остальные оси -- без смещения."""
    joint, _ = ipf([_shares(selector, axis) for axis in JOINT_AXES], mask)
    total = joint.sum()
    if not np.isfinite(total) or total <= 0 or n <= 0:
        # остаток квот только в клетках, закрытых маской: планировать нечего (не 0/0 -> NaN
        # и не «все строки в первую клетку», как было)
        return []
    weights = joint.ravel() / total
    cumulative = np.cumsum(weights)
    points = (rng.random() + np.arange(n)) / n
    last = int(np.flatnonzero(weights)[-1])  # хвост накопленной суммы -- последняя непустая клетка
    flat = np.minimum(np.searchsorted(cumulative, points, side="right"), last)
    return [tuple(int(i) for i in np.unravel_index(f, joint.shape)) for f in flat]


def _bin_bounds(label: str) -> Tuple[int, int]:
    lo, hi = label.split("-", 1)
    return int(lo), int(hi)


def _pick_digits(shares: Sequence[float], labels: Sequence[str], max_digits: int, rng: random.Random) -> Optional[int]:
    options = [(int(label), w) for label, w in zip(labels, shares) if int(label) <= max_digits and w > 0]
    if not options:
        return None
    values, weights = zip(*options)
    return rng.choices(values, weights=weights)[0]


def _draw_marks(shares: Sequence[float], labels: Sequence[str], k: int, has_number: bool,
                rng: random.Random) -> Tuple[str, ...]:
    options = [(m, w) for m, w in zip(labels, shares) if w > 0 and (has_number or m not in _NUMBER_MARKS)]
    if not options:
        return ()
    values, weights = zip(*options)
    return tuple(rng.choices(values, weights=weights, k=k))


def _boosts(letters: List[int], langs: Dict[int, str], deficits: Dict[str, float],
            rng: random.Random) -> Dict[int, str]:
    """Строкам с буквами -- редкий символ своего языка, по весу дефицита."""
    result: Dict[int, str] = {}
    budget = min(len(letters) * _MAX_BOOST_SHARE, _BOOST_MARGIN * sum(deficits.values()))
    for i in rng.sample(letters, len(letters)):
        if len(result) >= budget:
            break
        lang = langs[i]
        pool = [(c, w) for c, w in deficits.items()
                if (lang == "ru") == bool(CYRILLIC.match(c)) and c.isalpha()]
        if pool:
            chars, weights = zip(*pool)
            result[i] = rng.choices(chars, weights=weights)[0]
    return result


def plan_specs(selector: Selector, targets: Targets, mask: np.ndarray, n: int, underline_share: float,
               rng: random.Random, policy: Optional[TextPolicy] = None) -> List[LineSpec]:
    policy = policy or TextPolicy()
    axes = targets.axes
    cells = _joint_cells(selector, targets, mask, n, rng)
    if not cells:
        return []
    rng.shuffle(cells)
    lengths = [_bin_bounds(axes["length"].bins[c[3]]) for c in cells]

    lang_counts = dict(zip(axes["lang"].bins, apportion(_shares(selector, "lang").tolist(), len(cells))))
    by_length = sorted(range(len(cells)), key=lambda i: lengths[i][1])
    langs: Dict[int, str] = {i: "none" for i in by_length[: lang_counts["none"]]}
    letters = [i for i in range(len(cells)) if i not in langs]
    ru = set(rng.sample(letters, min(lang_counts["ru"], len(letters))))
    langs.update({i: "ru" if i in ru else "en" for i in letters})

    yes = apportion(_shares(selector, "has_number").tolist(), len(cells))[0]
    with_room = [i for i in letters if lengths[i][1] > _ROOM_AROUND_NUMBER]
    numbered = set(rng.sample(with_room, max(0, min(yes - lang_counts["none"], len(with_room)))))
    digit_shares = _shares(selector, "number_digits").tolist()

    # строки «без букв» сами состоят из чисел и знаков -- знаки раздаются строкам с буквами
    punct_yes = apportion(_shares(selector, "has_punct").tolist(), len(cells))[0]
    punctuated = set(rng.sample(letters, max(0, min(punct_yes - lang_counts["none"], len(letters)))))
    mark_shares = _shares(selector, "punct_mark").tolist()
    boosts = _boosts(letters, langs, policy.deficits, rng)
    upper_deficit = any(c in CAPS_ONLY_UPPER for c in policy.deficits)
    caps_share = min(1.0, policy.caps_share * (3 if upper_deficit else 1))

    specs = []
    for i, (f, s, z, _) in enumerate(cells):
        digits = None
        if i in numbered:
            digits = _pick_digits(digit_shares, axes["number_digits"].bins,
                                  lengths[i][1] - _ROOM_AROUND_NUMBER, rng)
        marks: Tuple[str, ...] = ()
        if i in punctuated:
            k = rng.choices(*zip(*_MARKS_PER_LINE_WEIGHTS))[0] if lengths[i][1] > 10 else 1
            marks = _draw_marks(mark_shares, axes["punct_mark"].bins, k, digits is not None, rng)
        long_enough = lengths[i][1] >= _MIN_LENGTH_FOR_COMBO and langs[i] != "none"
        specs.append(LineSpec(
            font=axes["font"].bins[f], style=axes["style"].bins[s], size=float(axes["size"].bins[z]),
            length=lengths[i], lang=langs[i], digits=digits, underline=rng.random() < underline_share,
            marks=marks,
            combo=rng.choice(COMBOS) if long_enough and rng.random() < policy.combo_share else None,
            cluster=long_enough and rng.random() < policy.cluster_share,
            caps=langs[i] != "none" and rng.random() < caps_share,
            boost=boosts.get(i),
            roman=long_enough and rng.random() < policy.roman_share,
        ))
    return specs
