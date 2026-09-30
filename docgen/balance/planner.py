"""
Планирование генерации: минимальный объём до старта, доли для
генерируемых строк (дефицит относительно входного датасета) и совместная
цель шрифт × стиль × кегль × длина с учётом маски достижимости (IPF).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

import numpy as np

from .state import BalanceState
from .targets import Targets

JOINT_AXES = ("font", "style", "size", "length")
# Сколько чисел в среднем в строке с числами -- для перевода долей оси
# number_digits (по числам) в строки.
NUMBERS_PER_LINE = 1.3


@dataclass(frozen=True)
class Requirement:
    n_min: int
    bottleneck: str  # "ось бин", на котором достигается максимум; "" если n_min == 0


def required_lines(reference: BalanceState, targets: Targets, tolerance_pp: float) -> Requirement:
    """Сколько строк минимум нужно сгенерировать, чтобы ни один бин входного
    датасета не остался выше цели больше чем на допуск:
    o_i / (K + N) <= t_i + eps  =>  N >= o_i / (t_i + eps) - K.
    Хвост длины сверху не ограничен -- его бины не учитываются."""
    eps = tolerance_pp / 100
    best, bottleneck = 0.0, ""
    for name, axis in targets.axes.items():
        known = reference.known(name)
        if known == 0:
            continue
        counts = reference.counts[name]
        per_line = NUMBERS_PER_LINE * targets.axes["has_number"].shares[0] if axis.per == "number" else 1.0
        tail = set(axis.tail_bins)
        candidates = [(label, counts[i], axis.shares[i]) for i, label in enumerate(axis.bins) if i not in tail]
        candidates.append(("out-of-range", counts[-1], 0.0))
        for label, observed, share in candidates:
            if observed == 0:
                continue
            needed = (observed / (share + eps) - known) / per_line
            if needed > best:
                best, bottleneck = needed, f"{name} {label}"
    return Requirement(n_min=math.ceil(best), bottleneck=bottleneck)


def generation_shares(reference: BalanceState, targets: Targets, n_lines: int) -> Dict[str, np.ndarray]:
    """Доли по каждой оси для n_lines генерируемых строк: дефицит бинов
    (цель × итоговый объём - уже есть), нормированный. Ось, по которой у
    входа признак неизвестен, получает просто цель."""
    shares = {}
    for name, axis in targets.axes.items():
        target = np.array(axis.shares)
        known = reference.known(name)
        if known == 0:
            shares[name] = target
            continue
        extra = n_lines * (NUMBERS_PER_LINE * targets.axes["has_number"].shares[0] if axis.per == "number" else 1)
        deficit = np.clip(target * (known + extra) - np.array(reference.counts[name][:-1]), 0, None)
        shares[name] = deficit / deficit.sum() if deficit.sum() > 0 else target
    return shares


def ipf(marginals: Sequence[np.ndarray], mask: np.ndarray, max_iter: int = 1000,
        tol: float = 1e-10) -> Tuple[np.ndarray, float]:
    """Iterative proportional fitting: совместное распределение с нулями вне
    mask, маргиналы которого сходятся к заданным. Возвращает (joint, max
    абсолютное отклонение маргинала). Если маска делает цель недостижимой,
    отклонение остаётся большим -- вызывающий решает, что с этим делать."""
    joint = mask.astype(float)
    joint /= joint.sum()
    ndim = len(marginals)
    error = math.inf
    for _ in range(max_iter):
        for d, target in enumerate(marginals):
            other = tuple(i for i in range(ndim) if i != d)
            current = joint.sum(axis=other)
            ratio = np.divide(target, current, out=np.zeros_like(current), where=current > 0)
            shape = [1] * ndim
            shape[d] = -1
            joint *= ratio.reshape(shape)
        error = max(
            float(np.abs(joint.sum(axis=tuple(i for i in range(ndim) if i != d)) - target).max())
            for d, target in enumerate(marginals)
        )
        if error < tol:
            break
    return joint, error


@dataclass(frozen=True)
class JointPlan:
    joint: np.ndarray  # доли, [font, style, size, length]
    max_error_pp: float
    unreachable: List[str]  # "ось бин" с ненулевой целью, где маска закрыла все клетки


def plan_joint(shares: Dict[str, np.ndarray], targets: Targets, mask: np.ndarray) -> JointPlan:
    unreachable = []
    for d, name in enumerate(JOINT_AXES):
        other = tuple(i for i in range(len(JOINT_AXES)) if i != d)
        open_cells = mask.any(axis=other)
        for i, label in enumerate(targets.axes[name].bins):
            if shares[name][i] > 0 and not open_cells[i]:
                unreachable.append(f"{name} {label}")
    joint, error = ipf([np.asarray(shares[name], dtype=float) for name in JOINT_AXES], mask)
    return JointPlan(joint=joint, max_error_pp=error * 100, unreachable=unreachable)
