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
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from .alphabet import CAPS_ONLY_UPPER
from .features import lang_script
from .planner import JOINT_AXES, ipf
from .punctuation import COMBOS, ELLIPSIS
from .selector import Selector, apportion
from .targets import Targets

# Минимум символов вокруг числа в строке с буквами: число + пробел + слово.
_ROOM_AROUND_NUMBER = 2
_NUMBER_MARKS = "№%+"  # ставятся только к числу
MARKS_PER_LINE_WEIGHTS = ((1, 0.5), (2, 0.35), (3, 0.15))
_MAX_MARKS_PER_LINE = 4.0  # потолок среднего числа знаков в длинной строке при адаптации
# Один заказ знака ставит в строку не один символ: скобка/«ёлочки» -- пару («(» и «)»), кавычка -- два символа.
_PAIR_CLOSERS = {"(": ")", "[": "]", "«": "»", "{": "}", "<": ">"}
_CHARS_PER_ORDER = {'"': 2.0, "'": 1.6}
_MIN_LENGTH_FOR_COMBO = 5
_MIN_LENGTH_FOR_LEADER = 12  # слово + не меньше LEADER_MIN точек + номер
_MAX_BOOST_SHARE = 0.8  # не больше 80 % строк с буквами несут «редкое» слово
_BOOST_MARGIN = 2.0  # закрывать дефицит с запасом: часть строк не пройдёт отбор


@dataclass(frozen=True)
class TextPolicy:
    combo_share: float = 0.0
    ellipsis_share: float = 0.0
    cluster_share: float = 0.0
    leader_share: float = 0.0
    caps_share: float = 0.0
    roman_share: float = 0.0
    deficits: dict[str, float] = field(default_factory=dict)  # символ -> сколько не хватает до пола


@dataclass(frozen=True)
class LineSpec:
    font: str
    style: str
    size: float
    length: tuple[int, int]  # бин длины, включительно
    lang: str  # ru | en | ka | sr | none
    digits: int | None  # длина числа в строке с буквами; None -- без числа
    underline: bool
    marks: tuple[str, ...] = ()  # знаки препинания для строки с буквами
    combo: str | None = None  # сочетание знаков (?!, ..., :—)
    cluster: bool = False  # случайная кучка из 2-3 знаков
    leader: bool = False  # отточие перед последним словом или числом (оглавление)
    caps: bool = False  # строка КАПСОМ
    boost: str | None = None  # редкий символ, который должен войти в строку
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
                 rng: random.Random) -> list[tuple[int, ...]]:
    """n клеток систематической выборкой по совместной цели: точки
    (u + k) / n на накопленной сумме в порядке font, style, size, length --
    шрифт и стиль выходят точно (±1), остальные оси -- без смещения."""
    pairs = selector.pair_remaining()
    if pairs is not None:
        mask = mask & (pairs > 0)[:, :, None, None]  # шрифт × стиль с исчерпанной совместной квотой не заказываем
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


def _bin_bounds(label: str) -> tuple[int, int]:
    lo, hi = label.split("-", 1)
    return int(lo), int(hi)


def _pick_digits(shares: Sequence[float], labels: Sequence[str], max_digits: int, rng: random.Random) -> int | None:
    options = [(int(label), w) for label, w in zip(labels, shares) if int(label) <= max_digits and w > 0]
    if not options:
        return None
    values, weights = zip(*options)
    return rng.choices(values, weights=weights)[0]


def _order_weights(remaining: Sequence[float], labels: Sequence[str]) -> list[float]:
    """Вес заказа знака = сколько раз его надо заказать, чтобы закрыть остаток.
    Пара «(» + «)» заказывается одним знаком-открывающим: вес -- среднее остатков
    обоих (иначе обе скобки заказывались бы по отдельности и пар было бы вдвое
    больше цели); кавычка ставится по два символа за заказ."""
    by_mark = dict(zip(labels, remaining))
    weights = []
    for mark, rest in zip(labels, remaining):
        if mark in _PAIR_CLOSERS:
            weights.append((rest + by_mark.get(_PAIR_CLOSERS[mark], rest)) / 2)
        elif mark in _PAIR_CLOSERS.values():
            weights.append(0.0)
        else:
            weights.append(rest / _CHARS_PER_ORDER.get(mark, 1.0))
    return weights


def _marks_per_long_line(orders: float, lines_left: float, punctuated: Sequence[int],
                         lengths: Sequence[tuple[int, int]]) -> float | None:
    """Сколько заказов знаков нести длинной строке (длиннее 10), чтобы остаток
    знаков разошёлся по остатку строк всего прогона (а не пакета: остаток на
    весь прогон, поделённый на строки одного пакета, всегда упирался бы в потолок
    и квота знаков кончалась бы задолго до строк). Короткие строки несут по
    одному. None -- остатка нет, берутся веса по умолчанию."""
    if orders <= 0 or lines_left <= 0 or not punctuated:
        return None
    long_lines = sum(1 for i in punctuated if lengths[i][1] > 10)
    if not long_lines:
        return None
    short_share = (len(punctuated) - long_lines) / len(punctuated)
    per_line = orders / lines_left
    return min(_MAX_MARKS_PER_LINE, max(1.0, (per_line - short_share) / (1.0 - short_share)))


def _draw_k(mean: float | None, rng: random.Random) -> int:
    if mean is None:
        return rng.choices(*zip(*MARKS_PER_LINE_WEIGHTS))[0]
    whole = int(mean)
    return whole + (1 if rng.random() < mean - whole else 0)


def _draw_marks(shares: Sequence[float], labels: Sequence[str], k: int, has_number: bool,
                rng: random.Random) -> tuple[str, ...]:
    """k знаков по долям. В строке с числом первым идёт знак числа (№ % +), если
    остаток по ним есть; остальные -- обычные знаки: строкам без числа знак числа
    не ставится, и его остаток не должен раздувать долю остальных."""
    plain = [(m, w) for m, w in zip(labels, shares) if w > 0 and m not in _NUMBER_MARKS]
    numeric = [(m, w) for m, w in zip(labels, shares) if w > 0 and m in _NUMBER_MARKS]
    first: tuple[str, ...] = ()
    if has_number and numeric:
        values, weights = zip(*numeric)
        first = tuple(rng.choices(values, weights=weights))
        k -= 1
    if not plain or k <= 0:
        return first
    values, weights = zip(*plain)
    return first + tuple(rng.choices(values, weights=weights, k=k))


def _draw_numeric_marks(shares: Sequence[float], labels: Sequence[str], hi: int,
                        rng: random.Random) -> tuple[str, ...]:
    """Строка без букв несёт знаки сама -- любые из плана (знаки чисел, разделители, скобки):
    сколько поместится, зависит от длины бина. Знак берётся по остатку долей, поэтому строки
    без букв остаются источником знаков и когда остаток по № % + кончился."""
    k = 0 if hi < 4 else 1 if hi < 8 else 2 if hi < 16 else 3
    options = [(m, w) for m, w in zip(labels, shares) if w > 0 and m not in _PAIR_CLOSERS.values()]
    if not k or not options:
        return ()
    values, weights = zip(*options)
    return tuple(rng.choices(values, weights=weights, k=k))


def _pick_combo(long_enough: bool, policy: TextPolicy, rng: random.Random, scale: float = 1.0) -> str | None:
    """Многоточие -- отдельной долей строк: на «сочетание из списка» его не хватило бы, а модель обязана его уметь.
    scale -- во сколько раз доли выше, потому что сочетания ставятся только строкам со знаками."""
    if not long_enough:
        return None
    if rng.random() < min(1.0, policy.ellipsis_share * scale):
        return ELLIPSIS
    return rng.choice(COMBOS) if rng.random() < min(1.0, policy.combo_share * scale) else None


def _boosts(letters: list[int], langs: dict[int, str], deficits: dict[str, float],
            rng: random.Random) -> dict[int, str]:
    """Строкам с буквами -- редкий символ своего языка, по весу дефицита."""
    result: dict[int, str] = {}
    budget = min(len(letters) * _MAX_BOOST_SHARE, _BOOST_MARGIN * sum(deficits.values()))
    for i in rng.sample(letters, len(letters)):
        if len(result) >= budget:
            break
        lang = langs[i]
        script = lang_script(lang)  # редкий символ ищется в словах своего языка (для sr -- и specials љ/њ и т.п.)
        pool = [(c, w) for c, w in deficits.items() if script.match(c) and c.isalpha()]
        if pool:
            chars, weights = zip(*pool)
            result[i] = rng.choices(chars, weights=weights)[0]
    return result


def plan_specs(selector: Selector, targets: Targets, mask: np.ndarray, n: int, underline_share: float,
               rng: random.Random, policy: TextPolicy | None = None) -> list[LineSpec]:
    policy = policy or TextPolicy()
    axes = targets.axes
    cells = _joint_cells(selector, targets, mask, n, rng)
    if not cells:
        return []
    rng.shuffle(cells)
    lengths = [_bin_bounds(axes["length"].bins[c[3]]) for c in cells]

    lang_counts = dict(zip(axes["lang"].bins, apportion(_shares(selector, "lang").tolist(), len(cells))))
    by_length = sorted(range(len(cells)), key=lambda i: lengths[i][1])
    langs: dict[int, str] = {i: "none" for i in by_length[: lang_counts.get("none", 0)]}
    letters = [i for i in range(len(cells)) if i not in langs]
    # Языковые строки раздаются по не-«none» бинам оси в порядке оси, пропорционально lang_counts;
    # последнему бину достаётся остаток. ru/en-конфиг ведёт себя как прежде (доля ru -- выборкой,
    # всё остальное -- en); допустим любой набор ключей LANG_KEYS (ka/sr).
    pool = list(letters)
    non_none = [lang for lang in axes["lang"].bins if lang != "none"]
    for lang in non_none[:-1]:
        take = min(lang_counts.get(lang, 0), len(pool))
        if take:
            chosen = rng.sample(pool, take)
            langs.update({i: lang for i in chosen})
            pool = [i for i in pool if i not in set(chosen)]
    if non_none:
        langs.update({i: non_none[-1] for i in pool})

    yes = apportion(_shares(selector, "has_number").tolist(), len(cells))[0]
    with_room = [i for i in letters if lengths[i][1] > _ROOM_AROUND_NUMBER]
    numbered = set(rng.sample(with_room, max(0, min(yes - lang_counts.get("none", 0), len(with_room)))))
    digit_shares = _shares(selector, "number_digits").tolist()

    remaining_marks = selector.remaining("punct_mark")
    labels = axes["punct_mark"].bins
    order_weights = _order_weights(remaining_marks, labels) if sum(remaining_marks) > 0 else None
    mark_shares = (np.array(order_weights) / sum(order_weights) if order_weights
                   else _shares(selector, "punct_mark")).tolist()

    # строки «без букв» несут знаки чисел сами; короткие (1-3 символа) -- голые цифры, без знаков,
    # то есть «без знаков препинания»: знаки раздаются остальным строкам с буквами
    none_marks = {i: _draw_numeric_marks(mark_shares, labels, lengths[i][1], rng)
                  for i in range(len(cells)) if langs[i] == "none"}
    none_punctuated = sum(1 for marks in none_marks.values() if marks)
    punct_yes = apportion(_shares(selector, "has_punct").tolist(), len(cells))[0]
    # со знаками: сначала строки с числом (им достаются № % +), потом случайные строки с буквами
    punct_lines = max(0, min(punct_yes - none_punctuated, len(letters)))
    numbered_first = sorted(numbered)
    rng.shuffle(numbered_first)
    others = [i for i in letters if i not in numbered]
    # строк с буквами и знаками осталось на весь прогон (а не в пакете): знаков должно хватить каждой
    # Конфиги без бина "none" (например ka {ka, en}) не роняют индексацию: остаток тогда 0.
    _lang_bins = axes["lang"].bins
    _none_idx = _lang_bins.index("none") if "none" in _lang_bins else -1
    none_left = selector.remaining("lang")[_none_idx] if _none_idx >= 0 else 0
    lines_left = float(max(selector.remaining("has_punct")[0] - none_left, 1))
    punctuated = set(numbered_first[:punct_lines]) | set(rng.sample(others, min(len(others), max(0, punct_lines - len(numbered_first)))))
    if order_weights:
        # Остаток вхождений мог стать меньше числа строк, которым знак нужен (у каждой не меньше
        # одного): раздавать его по остаточным долям значит переполнять три-четыре бина. Нехватку
        # добираем по целевым долям -- как если бы итоговый объём знаков был больше планового.
        gap = lines_left - sum(order_weights)
        if gap > 0:
            target_orders = _order_weights(list(axes["punct_mark"].shares), labels)
            order_weights = [w + gap * t / sum(target_orders) for w, t in zip(order_weights, target_orders)]
            mark_shares = (np.array(order_weights) / sum(order_weights)).tolist()
    long_mean = None
    if order_weights:
        plain_orders = sum(w for m, w in zip(labels, order_weights) if m not in _NUMBER_MARKS)
        number_orders = sum(w for m, w in zip(labels, order_weights) if m in _NUMBER_MARKS)
        carriers = min(selector.remaining("has_number")[0], lines_left)
        long_mean = _marks_per_long_line(plain_orders + min(number_orders, carriers), lines_left, punctuated,
                                         lengths)
    boosts = _boosts(letters, langs, policy.deficits, rng)
    upper_deficit = any(c in CAPS_ONLY_UPPER for c in policy.deficits)
    caps_share = min(1.0, policy.caps_share * (3 if upper_deficit else 1))

    # сочетания знаков и кучки ставятся только строкам, которым знаки положены по плану: иначе строка,
    # запланированная «без знаков», выходила бы со знаками и упиралась в квоту has_punct
    scale = len(cells) / max(1, len(punctuated) + none_punctuated)
    specs = []
    for i, (f, s, z, _) in enumerate(cells):
        digits = None
        if i in numbered:
            digits = _pick_digits(digit_shares, axes["number_digits"].bins,
                                  lengths[i][1] - _ROOM_AROUND_NUMBER, rng)
        marks: tuple[str, ...] = ()
        if langs[i] == "none":
            marks = none_marks[i]
        elif i in punctuated:
            k = _draw_k(long_mean, rng) if lengths[i][1] > 10 else 1
            marks = _draw_marks(mark_shares, axes["punct_mark"].bins, k, digits is not None, rng)
        long_enough = lengths[i][1] >= _MIN_LENGTH_FOR_COMBO and langs[i] != "none"
        with_marks = long_enough and i in punctuated
        specs.append(LineSpec(
            font=axes["font"].bins[f], style=axes["style"].bins[s], size=float(axes["size"].bins[z]),
            length=lengths[i], lang=langs[i], digits=digits, underline=rng.random() < underline_share,
            marks=marks,
            combo=_pick_combo(with_marks, policy, rng, scale),
            cluster=with_marks and rng.random() < min(1.0, policy.cluster_share * scale),
            # отточие в знаки не входит (features: ряд точек не точка) -- ставится любой строке с буквами
            leader=langs[i] != "none" and lengths[i][1] >= _MIN_LENGTH_FOR_LEADER and rng.random() < policy.leader_share,
            caps=langs[i] != "none" and rng.random() < caps_share,
            boost=boosts.get(i),
            roman=long_enough and rng.random() < policy.roman_share,
        ))
    return specs
