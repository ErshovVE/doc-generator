"""
Фаза 2: спецификации строк под оставшийся дефицит.

Совместная цель шрифт × стиль × кегль × длина -- IPF по оставшимся квотам
с маской достижимости, клетки -- систематической выборкой (несмещённой;
наибольшие остатки на тысячах клеток с долей < 1 строки систематически
перекашивали шрифты с меньшим числом допустимых клеток).
Язык, числа и подчёркивание раздаются поверх: строки «без букв» -- самым
коротким спецификациям (длинная строка из одних цифр съела бы квоты
number_digits), число -- тем, где под него хватает места.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .planner import JOINT_AXES, ipf
from .selector import Selector, apportion
from .targets import Targets

# Минимум символов вокруг числа в строке с буквами: число + пробел + слово.
_ROOM_AROUND_NUMBER = 2


@dataclass(frozen=True)
class LineSpec:
    font: str
    style: str
    size: float
    length: Tuple[int, int]  # бин длины, включительно
    lang: str  # ru | en | none
    digits: Optional[int]  # длина числа в строке с буквами; None -- без числа
    underline: bool


def _shares(selector: Selector, axis: str) -> np.ndarray:
    remaining = np.array(selector.remaining(axis), dtype=float)
    return remaining / remaining.sum() if remaining.sum() > 0 else remaining


def _joint_cells(selector: Selector, targets: Targets, mask: np.ndarray, n: int,
                 rng: random.Random) -> List[Tuple[int, ...]]:
    """n клеток систематической выборкой по совместной цели: точки
    (u + k) / n на накопленной сумме в порядке font, style, size, length --
    шрифт и стиль выходят точно (±1), остальные оси -- без смещения."""
    joint, _ = ipf([_shares(selector, axis) for axis in JOINT_AXES], mask)
    cumulative = np.cumsum(joint.ravel() / joint.sum())
    points = (rng.random() + np.arange(n)) / n
    flat = np.minimum(np.searchsorted(cumulative, points, side="right"), cumulative.size - 1)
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


def plan_specs(selector: Selector, targets: Targets, mask: np.ndarray, n: int, underline_share: float,
               rng: random.Random) -> List[LineSpec]:
    axes = targets.axes
    cells = _joint_cells(selector, targets, mask, n, rng)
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

    specs = []
    for i, (f, s, z, _) in enumerate(cells):
        digits = None
        if i in numbered:
            digits = _pick_digits(digit_shares, axes["number_digits"].bins,
                                  lengths[i][1] - _ROOM_AROUND_NUMBER, rng)
        specs.append(LineSpec(
            font=axes["font"].bins[f], style=axes["style"].bins[s], size=float(axes["size"].bins[z]),
            length=lengths[i], lang=langs[i], digits=digits, underline=rng.random() < underline_share,
        ))
    return specs
