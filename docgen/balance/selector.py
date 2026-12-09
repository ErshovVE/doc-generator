"""
Отбор извлечённых строк в датасет по квотам.

Квота бина -- сколько строк этого бина ещё нужно, чтобы вход + принятое
пришли к цели: цель × (известно во входе + n_lines), округлённая методом
наибольших остатков (сумма по оси сходится точно), минус есть во входе.
Строка принимается, только если ни по одной оси не переполняет квоту --
поэтому итог сходится к цели сверху вниз, без перелива.

Исключение -- оси «по вхождениям» (number_digits, punct_mark): сколько всего
чисел/знаков будет в датасете, заранее не известно (телефон «325-934-4559»
-- три числа в одной строке), и жёсткая квота кончалась раньше, чем строки.
Там бин ограничен долей от max(запланировано вхождений, есть сейчас) плюс
половина допуска: в начале есть место даже строке с тремя запятыми, а если
вхождений окажется больше плана, потолок растёт вместе с ними.

Кроме осей по отдельности -- совместная квота шрифт × стиль из плана (IPF с
маской). Без неё фаза 1 на шрифтах со всеми начертаниями выбирала обычный
стиль «как обычно», и к концу квоту обычного было нечем отдать шрифтам,
у которых только обычное начертание: остаток квот оказывался в клетках,
которых нет (прогон вставал в фазе 2).
"""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

import numpy as np

from .state import BalanceState
from .targets import Located, Targets

# Без этих признаков строка не годится: их нет у текста без PDF-оформления
# или шрифт не из списка (подмена/символьный шрифт LibreOffice).
# Исключение -- balancer.allow_any_font: harvested-строки из реальных PDF
# проходят без этих осей (шрифт вне balancer.fonts не отбраковывается).
REQUIRED_AXES = ("font", "size", "style")
# Оси, где у каждой строки ровно одно значение: пока хоть у одной квота
# исчерпана целиком, больше ни одной строки принять нельзя.
_ONE_PER_LINE = ("font", "size", "style", "length", "lang", "has_number")


def apportion(shares: Sequence[float], total: int) -> list[int]:
    """Целые количества по долям с суммой ровно total (наибольшие остатки):
    поштучное округление при малом total обнуляло бы все мелкие бины."""
    if total <= 0 or sum(shares) <= 0:
        return [0] * len(shares)  # делить нечего -- а не «по единице каждому»
    exact = [share * total for share in shares]
    counts = [math.floor(x) for x in exact]
    by_remainder = sorted(range(len(exact)), key=lambda i: exact[i] - counts[i], reverse=True)
    for i in by_remainder[: max(0, total - sum(counts))]:
        counts[i] += 1
    return counts


class Selector:
    def __init__(self, targets: Targets, reference: BalanceState, n_lines: int, tolerance_pp: float = 1.0,
                 font_style_plan: np.ndarray | None = None, allow_any_font: bool = False,
                 accept_all: bool = False):
        self.targets = targets
        self.reference = reference
        self.n_lines = n_lines
        self.tolerance_pp = tolerance_pp
        self.allow_any_font = allow_any_font
        # Режим --plain (run.make_run(plain=True)): квоты и границы не проверяются,
        # строки принимаются все до ровно n_lines; счётчики ведутся как обычно.
        self.accept_all = accept_all
        self.generated = BalanceState.empty(targets)
        self.rejections: Counter = Counter()
        self.blocked_by: Counter = Counter()  # ось, чья квота отказала строке
        self.blocked_bins: Counter = Counter()  # (ось, бин), чья квота отказала строке
        self._quota: dict[str, list[int]] = {}
        for name, axis in targets.axes.items():
            extra = n_lines * axis.items_per_line
            total = round(reference.known(name) + extra)
            self._quota[name] = [
                max(0, count - reference.counts[name][i])
                for i, count in enumerate(apportion(axis.shares, total))
            ]
        # совместная квота [font, style] генерируемых строк; None -- не ограничена
        self._pair_quota: np.ndarray | None = None
        self._pair_count = np.zeros((len(targets.axes["font"].bins), len(targets.axes["style"].bins)), dtype=int)
        if font_style_plan is not None:
            flat = np.asarray(font_style_plan, dtype=float).ravel()
            self._pair_quota = np.array(apportion((flat / flat.sum()).tolist(), n_lines)).reshape(self._pair_count.shape)

    def quota(self, axis: str) -> list[int]:
        return list(self._quota[axis])

    def _item_total(self, axis: str, adding: int = 0) -> int:
        """Объём оси «по вхождениям»: max(план, есть сейчас + добавляемое)."""
        now = self.reference.known(axis) + self.generated.known(axis) + adding
        return max(sum(self._quota[axis]) + self.reference.known(axis), now)

    def remaining(self, axis: str) -> list[int]:
        if self.targets.axes[axis].per == "item":
            planned = self._item_total(axis)
            have = [r + g for r, g in zip(self.reference.counts[axis], self.generated.counts[axis])]
            return [max(0, round(t * planned) - h) for t, h in zip(self.targets.axes[axis].shares, have)]
        return [max(0, q - c) for q, c in zip(self._quota[axis], self.generated.counts[axis])]

    def _fits(self, axis: str, indices: list[int]) -> bool:
        need = Counter(indices)
        generated = self.generated.counts[axis]
        if self.targets.axes[axis].per != "item":
            return all(generated[i] + k <= self._quota[axis][i] for i, k in need.items())
        total = self._item_total(axis, len(indices))
        slack = max(1.0, 0.5 * self.tolerance_pp / 100 * total)
        shares = self.targets.axes[axis].shares
        return all(self.reference.counts[axis][i] + generated[i] + k <= shares[i] * total + slack
                   for i, k in need.items())

    def pair_remaining(self) -> np.ndarray | None:
        """Остаток совместной квоты [font, style]; None -- совместной квоты нет."""
        if self._pair_quota is None:
            return None
        return np.clip(self._pair_quota - self._pair_count, 0, None)

    @staticmethod
    def _pair(located: Located) -> tuple[int, int] | None:
        font, style = located.get("font"), located.get("style")
        return (font[0], style[0]) if font and style else None

    def recount_pairs(self, located_lines) -> None:
        """Счётчики совместной квоты заново по всем принятым строкам: снапшот хранит
        только счётчики по осям, и без пересчёта после продолжения прогона квота
        шрифт x стиль начиналась бы с нуля."""
        self._pair_count[:] = 0
        for located in located_lines:
            self._count_pair(located)

    def _count_pair(self, located: Located) -> None:
        pair = self._pair(located)
        if pair is not None:
            self._pair_count[pair] += 1

    @property
    def done(self) -> bool:
        if self.generated.n_lines >= self.n_lines:
            return True
        if self.accept_all:
            return False  # plain-режим идёт до ровно n_lines, игнорируя исчерпание осей поодиночке
        return any(sum(self.remaining(axis)) == 0 for axis in _ONE_PER_LINE)

    def restore(self, located: Located) -> None:
        """Строка, принятая в прошлом запуске: засчитывается без проверки
        квот -- уже собранное не выбрасывается, даже если цель поменялась."""
        self.generated.add(located)
        self._count_pair(located)

    def offer(self, located: Located) -> bool:
        """Принять строку, если она закрывает дефицит; иначе запомнить причину отказа."""
        if self.accept_all:
            # Plain-режим: без out_of_range/quota/совместной квоты; индексы вне бинов
            # (OUT_OF_RANGE) в счётчики не кладём, остальные оси считаются как обычно.
            clean = {axis: [i for i in idx if i >= 0] for axis, idx in located.items()}
            self.generated.add(clean)
            self._count_pair(clean)
            return True
        if any(not located[axis] for axis in REQUIRED_AXES):
            if not self.allow_any_font:
                self.rejections["unknown"] += 1
                return False
            # allow_any_font: harvested-строка с неизвестным шрифтом/оформлением проходит
            # дальше -- пустые оси просто не участвуют в квотах и совместной квоте
            # шрифт x стиль; диапазоны, квоты длины/языка/чисел и out_of_alphabet сохранены.
        if not self.targets.in_range(located):
            self.rejections["out_of_range"] += 1
            return False
        if self.generated.n_lines >= self.n_lines:
            self.rejections["full"] += 1
            return False
        for axis, indices in located.items():
            if not self._fits(axis, indices):
                self.rejections["quota"] += 1
                self.blocked_by[axis] += 1
                for i in set(indices):
                    if not self._fits(axis, [i]):
                        self.blocked_bins[(axis, self.targets.axes[axis].bins[i])] += 1
                return False
        pair = self._pair(located)
        if self._pair_quota is not None and pair is not None and self._pair_count[pair] >= self._pair_quota[pair]:
            self.rejections["quota"] += 1
            self.blocked_by["font_style"] += 1
            font, style = self.targets.axes["font"].bins[pair[0]], self.targets.axes["style"].bins[pair[1]]
            self.blocked_bins[("font_style", f"{font}/{style}")] += 1
            return False
        self.generated.add(located)
        self._count_pair(located)
        return True

