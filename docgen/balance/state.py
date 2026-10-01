"""
Счётчики датасета по осям (`balance_state.json`) и проверка «выровнено».

Счётчик оси -- список длиной len(bins) + 1: последний элемент -- значения
вне бинов цели (OUT_OF_RANGE). Доли считаются по строкам, у которых признак
известен: у строк чужого датасета нет шрифта/кегля/стиля, и в эти оси они
не входят.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple

from .targets import OUT_OF_RANGE, Axis, Located, Targets

STATE_VERSION = 1


def write_atomic(path: Path, text: str) -> None:
    """Через временный файл и os.replace: обрыв посреди записи не оставит обрезанный JSON."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class BalanceState:
    counts: Dict[str, List[int]] = field(default_factory=dict)
    n_lines: int = 0
    chars: Dict[str, int] = field(default_factory=dict)  # символ -> вхождений (покрытие алфавита)

    @classmethod
    def empty(cls, targets: Targets) -> "BalanceState":
        return cls(counts={name: [0] * (len(axis.bins) + 1) for name, axis in targets.axes.items()})

    def add(self, located: Located) -> None:
        for axis, indices in located.items():
            for index in indices:
                self.counts[axis][-1 if index == OUT_OF_RANGE else index] += 1
        self.n_lines += 1

    def known(self, axis: str) -> int:
        return sum(self.counts[axis])

    def shares(self, axis: str) -> List[float]:
        """Доли бинов (без «вне цели») от числа известных значений оси."""
        total = self.known(axis)
        return [c / total if total else 0.0 for c in self.counts[axis][:-1]]

    def out_of_range_share(self, axis: str) -> float:
        total = self.known(axis)
        return self.counts[axis][-1] / total if total else 0.0

    def copy(self) -> "BalanceState":
        """Независимая копия -- снимок перед PDF, чтобы откатить его при сбое."""
        return BalanceState(
            counts={name: list(counts) for name, counts in self.counts.items()},
            n_lines=self.n_lines,
            chars=dict(self.chars),
        )

    def combined(self, other: "BalanceState") -> "BalanceState":
        """Новое состояние -- сумма двух (вход + сгенерированное)."""
        chars = dict(self.chars)
        for char, n in other.chars.items():
            chars[char] = chars.get(char, 0) + n
        return BalanceState(
            counts={name: [a + b for a, b in zip(counts, other.counts[name])] for name, counts in self.counts.items()},
            n_lines=self.n_lines + other.n_lines,
            chars=chars,
        )

    def write(self, path: Path, targets: Targets) -> None:
        data = {
            "version": STATE_VERSION,
            "n_lines": self.n_lines,
            "axes": {
                name: {
                    "bins": list(axis.bins),
                    "target": list(axis.shares),
                    "counts": self.counts[name][:-1],
                    "out_of_range": self.counts[name][-1],
                }
                for name, axis in targets.axes.items()
            },
            "chars": dict(sorted(self.chars.items())),
        }
        write_atomic(path, json.dumps(data, ensure_ascii=False, indent=1))

    @classmethod
    def read(cls, path: Path, targets: Targets) -> "BalanceState":
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != STATE_VERSION:
            raise ValueError(f"{path}: unsupported balance state version {data.get('version')!r}")
        counts: Dict[str, List[int]] = {}
        for name, axis in targets.axes.items():
            saved = data["axes"].get(name)
            if saved is None:
                # ось добавлена после того прогона -- её значения у тех строк неизвестны
                counts[name] = [0] * (len(axis.bins) + 1)
                continue
            if tuple(saved["bins"]) != axis.bins:
                raise ValueError(
                    f"{path}: axis '{name}' bins differ from the current config -- "
                    "the state was produced with other targets"
                )
            counts[name] = list(saved["counts"]) + [saved["out_of_range"]]
        return cls(counts=counts, n_lines=data["n_lines"], chars=dict(data.get("chars", {})))


@dataclass(frozen=True)
class AxisReport:
    axis: str
    status: str  # ok | warn | fail | empty
    max_dev_pp: float
    tv: float  # total variation между фактом и целью, 0..1
    rows: Tuple[Tuple[str, float, float], ...]  # (бин, цель, факт)
    note: str = ""


def _grade(max_dev_pp: float, tolerance_pp: float, hard_limit_pp: float) -> str:
    if max_dev_pp <= tolerance_pp:
        return "ok"
    return "warn" if max_dev_pp <= hard_limit_pp else "fail"


def _evaluate_length(axis: Axis, actual: List[float], out_pp: float, tolerance_pp: float,
                     hard_limit_pp: float) -> Tuple[str, float, str]:
    """Плато -- ровное (каждый бин в пределах допуска от среднего плато),
    хвост -- не ниже floor x среднее плато; сверху хвост не ограничен."""
    plateau_mean = sum(actual[i] for i in axis.plateau_bins) / len(axis.plateau_bins)
    max_dev = max([abs(actual[i] - plateau_mean) * 100 for i in axis.plateau_bins] + [out_pp])
    low = [axis.bins[i] for i in axis.tail_bins if actual[i] < axis.floor * plateau_mean]
    if low:
        return "fail", max_dev, f"tail bins below {axis.floor:.0%} of plateau: {', '.join(low)}"
    return _grade(max_dev, tolerance_pp, hard_limit_pp), max_dev, ""


def evaluate(state: BalanceState, targets: Targets, tolerance_pp: float, hard_limit_pp: float) -> List[AxisReport]:
    reports = []
    for name, axis in targets.axes.items():
        actual = state.shares(name)
        rows = tuple(zip(axis.bins, axis.shares, actual))
        if state.known(name) == 0:
            reports.append(AxisReport(name, "empty", 0.0, 0.0, rows))
            continue
        out = state.out_of_range_share(name)
        tv = 0.5 * (sum(abs(a - t) for a, t in zip(actual, axis.shares)) + out)
        if axis.plateau_bins:
            status, max_dev, note = _evaluate_length(axis, actual, out * 100, tolerance_pp, hard_limit_pp)
        else:
            max_dev = max([abs(a - t) * 100 for a, t in zip(actual, axis.shares)] + [out * 100])
            status, note = _grade(max_dev, tolerance_pp, hard_limit_pp), ""
        reports.append(AxisReport(name, status, max_dev, tv, rows, note))
    return reports
