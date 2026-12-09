"""
Целевые распределения по осям и раскладка признаков строки по бинам.

Ось -- набор бинов-меток (строки, чтобы без потерь лечь в JSON) и целевая
доля каждого. Доли считаются по строкам, у `number_digits` -- по числам.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .config import LANG_KEYS, STYLE_KEYS, BalancerConfig, LengthTarget, SizeTarget
from .features import LineFeatures

OUT_OF_RANGE = -1  # признак известен, но вне бинов цели (кегль 30, длина 300)
AXIS_ORDER = (
    "font", "size", "style", "underline", "length", "lang", "has_number", "number_digits", "has_punct", "punct_mark",
)
# Сколько в среднем чисел в строке с числами / знаков в строке со знаками:
# переводит доли осей «по вхождениям» в строки (минимальный объём, квоты).
NUMBERS_PER_LINE = 1.3
MARKS_PER_LINE = 2.0  # знаков на строку со знаками в среднем по датасету: строки фазы 1 несут по одному-двум
YES_NO = ("yes", "no")
# Цель хвоста длины для планирования кончается не ровно на tail_floor, а с
# запасом: проверка «не ниже пола» строгая, и цель ровно на полу валилась бы
# от одного округления счётчиков.
TAIL_PLAN_MARGIN = 1.25

Located = dict[str, list[int]]


@dataclass(frozen=True)
class Axis:
    name: str
    bins: tuple[str, ...]
    shares: tuple[float, ...]
    per: str = "line"  # line | item (вхождения: числа в строке, знаки в строке)
    items_per_line: float = 1.0  # у per="item": среднее вхождений на строку генерации
    # Только у length: плато проверяется на ровность, хвост -- на нижнюю
    # границу floor x среднее плато (форма хвоста не важна).
    plateau_bins: tuple[int, ...] = ()
    tail_bins: tuple[int, ...] = ()
    floor: float = 0.0

    def index(self, label: str) -> int:
        return self.bins.index(label) if label in self.bins else OUT_OF_RANGE


def _normalized(weights: list[float]) -> tuple[float, ...]:
    total = sum(weights)
    return tuple(w / total for w in weights)


def size_label(size: float, step: float = 0.5) -> str:
    """Кегль -> метка бина: ближайшее кратное step (половина -- вверх)."""
    return f"{math.floor(size / step + 0.5) * step:.1f}"


def length_label(length: int, bin_width: int, lo: int = 1, hi: int | None = None) -> str:
    start = lo + ((length - lo) // bin_width) * bin_width
    end = start + bin_width - 1
    return f"{start}-{end if hi is None else min(end, hi)}"


def _size_axis(cfg: SizeTarget) -> Axis:
    lo, hi = cfg.range
    n = round((hi - lo) / cfg.step) + 1
    values = [lo + i * cfg.step for i in range(n)]
    plateau_hi = cfg.plateau[1]
    # плато до конца диапазона -- хвоста нет, все веса 1
    decay = math.log(cfg.tail_end_weight) / (hi - plateau_hi) if hi > plateau_hi else 0.0
    weights = [1.0 if v <= plateau_hi else math.exp(decay * (v - plateau_hi)) for v in values]
    return Axis("size", tuple(size_label(v, cfg.step) for v in values), _normalized(weights))


def _length_axis(cfg: LengthTarget) -> Axis:
    lo, hi = cfg.range
    plateau_hi = cfg.plateau[1]
    starts = list(range(lo, hi + 1, cfg.bin))
    labels, weights, plateau, tail = [], [], [], []
    # Спад по центрам бинов: последний бин -- tail_floor x TAIL_PLAN_MARGIN.
    last_center = (starts[-1] + hi) / 2
    decay = math.log(min(1.0, cfg.tail_floor * TAIL_PLAN_MARGIN)) / max(last_center - plateau_hi, 1e-9)
    for i, start in enumerate(starts):
        end = min(start + cfg.bin - 1, hi)
        labels.append(f"{start}-{end}")
        if start <= plateau_hi:
            plateau.append(i)
            weights.append(1.0)
        else:
            # Цель для планирования -- экспонента до floor; проверка хвоста
            # (state.evaluate) -- только нижняя граница.
            tail.append(i)
            weights.append(math.exp(decay * ((start + end) / 2 - plateau_hi)))
    return Axis(
        "length", tuple(labels), _normalized(weights),
        plateau_bins=tuple(plateau), tail_bins=tuple(tail), floor=cfg.tail_floor,
    )


@dataclass(frozen=True)
class Targets:
    axes: dict[str, Axis]
    size_step: float
    length_bin: int
    length_range: tuple[int, int]
    # База псевдоключей balancer.lang ("<язык>:<скрипт>") -> её псевдобины оси lang.
    # locate() раскладывает строки по этим бинам по письменности (LineFeatures.script);
    # у конфигов без псевдоключей словарь пуст и поведение не меняется.
    lang_aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def locate(self, features: LineFeatures) -> Located:
        """Признаки -> индексы бинов по каждой оси: [] -- признак неизвестен
        (шрифт у строки чужого датасета), OUT_OF_RANGE -- вне цели."""
        axes = self.axes
        lo, hi = self.length_range

        def one(axis: str, label: str | None) -> list[int]:
            return [] if label is None else [axes[axis].index(label)]

        length = (
            [OUT_OF_RANGE] if not lo <= features.length <= hi
            else one("length", length_label(features.length, self.length_bin, lo, hi))
        )
        underline = None if features.underline is None else YES_NO[0 if features.underline else 1]
        lang_label = features.lang
        if lang_label not in axes["lang"].bins and lang_label in self.lang_aliases:
            # Ось с псевдоключами "<язык>:<скрипт>": detect_lang даёт базовый язык ("sr"),
            # а бин -- скрипт. Решающие символы текста (features.script) выбирают бин;
            # строка без решающих символов уходит в первый псевдобин языка: общие буквы
            # не доказывают конкретную письменность. Для sr-only конфигов туда попадает и
            # чистая кириллица без specials -- detect_lang с allowed разрешает её как sr
            # (контекстный кириллический фолбэк), и выбор первого псевдобина остаётся
            # честной разметкой неразличимого текста.
            scripted = f"{lang_label}:{features.script}" if features.script else None
            lang_label = scripted if scripted in axes["lang"].bins else self.lang_aliases[lang_label][0]
        return {
            "font": one("font", features.font),
            "size": [] if features.size is None else one("size", size_label(features.size, self.size_step)),
            "style": one("style", features.style),
            "underline": one("underline", underline),
            "length": length,
            "lang": one("lang", lang_label),
            "has_number": one("has_number", YES_NO[0 if features.has_number else 1]),
            "number_digits": [axes["number_digits"].index(str(d)) for d in features.number_digits],
            "has_punct": one("has_punct", YES_NO[0 if features.has_punct else 1]),
            # знак не из списка цели (×, =, @) не считается и строку не бракует
            "punct_mark": [i for i in (axes["punct_mark"].index(m) for m in features.punct_marks) if i != OUT_OF_RANGE],
        }

    @staticmethod
    def in_range(located: Located) -> bool:
        return all(i != OUT_OF_RANGE for indices in located.values() for i in indices)


def build_targets(cfg: BalancerConfig) -> Targets:
    digits_lo, digits_hi = cfg.numbers.digits_range
    digits = [str(d) for d in range(digits_lo, digits_hi + 1)]
    # Ось lang: обычные ключи в порядке LANG_KEYS, затем псевдоключи "<язык>:<скрипт>"
    # (подмножество LANG_KEYS; ru/en-конфиги дают те же бины, что и раньше).
    lang_bins = tuple(k for k in LANG_KEYS if k in cfg.lang) + tuple(sorted(k for k in cfg.lang if ":" in k))
    lang_alias_lists: dict[str, list[str]] = {}
    for key in lang_bins:
        if ":" in key:
            base, _, _ = key.partition(":")
            lang_alias_lists.setdefault(base, []).append(key)
    axes = {
        "font": Axis("font", tuple(cfg.fonts), _normalized([1.0] * len(cfg.fonts))),
        "size": _size_axis(cfg.size),
        "style": Axis("style", STYLE_KEYS, tuple(cfg.style[k] for k in STYLE_KEYS)),
        "underline": Axis("underline", YES_NO, (cfg.underline, 1.0 - cfg.underline)),
        "length": _length_axis(cfg.length),
        "lang": Axis("lang", lang_bins, tuple(cfg.lang[k] for k in lang_bins)),
        "has_number": Axis("has_number", YES_NO, (cfg.numbers.line_share, 1.0 - cfg.numbers.line_share)),
        "number_digits": Axis(
            "number_digits", tuple(digits), _normalized([1.0] * len(digits)),
            per="item", items_per_line=NUMBERS_PER_LINE * cfg.numbers.line_share,
        ),
        "has_punct": Axis("has_punct", YES_NO, (cfg.punctuation.line_share, 1.0 - cfg.punctuation.line_share)),
        "punct_mark": Axis(
            "punct_mark", tuple(cfg.punctuation.marks), _normalized(list(cfg.punctuation.marks.values())),
            per="item", items_per_line=MARKS_PER_LINE * cfg.punctuation.line_share,
        ),
    }
    return Targets(
        axes={name: axes[name] for name in AXIS_ORDER},
        size_step=cfg.size.step,
        length_bin=cfg.length.bin,
        length_range=tuple(cfg.length.range),
        lang_aliases={base: tuple(labels) for base, labels in lang_alias_lists.items()},
    )
