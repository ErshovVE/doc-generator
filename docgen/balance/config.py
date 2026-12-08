"""
Секция `balancer:` в config.yaml -> BalancerConfig.

Отдельно от docgen/config.py: load_config там читает только известные ему
секции (generation/modules/style) и `balancer:` не трогает, а у
балансировщика своя валидация -- доли по осям должны складываться в 1,
набор ключей стилей/языков фиксирован.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

import yaml

from .alphabet import PUNCT

STYLE_KEYS = ("regular", "italic", "bold", "bold_italic")
# ka/sr добавлены 2026-12-08; набор ключей -- не строгое равенство: конфиг может
# задавать любое непустое подмножество (ru/en-конфиги остаются валидными как раньше).
LANG_KEYS = ("ru", "en", "ka", "sr", "none")
_SHARE_EPS = 1e-6


@dataclass
class SizeTarget:
    range: tuple[float, float] = (8.0, 24.0)
    step: float = 0.5
    plateau: tuple[float, float] = (8.0, 14.0)
    tail_end_weight: float = 0.2  # вес последнего бина относительно плато


@dataclass
class LengthTarget:
    range: tuple[int, int] = (1, 250)
    bin: int = 10
    plateau: tuple[int, int] = (1, 125)
    tail_floor: float = 0.2  # бин хвоста не ниже этой доли от среднего плато


@dataclass
class NumbersTarget:
    line_share: float = 0.10  # доля строк, где есть хотя бы одно число
    digits_range: tuple[int, int] = (1, 25)  # длина числа, равномерно
    roman_share: float = 0.02  # доля строк фазы 2 с римским числом (глава III, XX век, Part IV)


def _default_marks() -> dict[str, float]:
    """Точка и запятая по 15 %, остальные 34 знака словаря поровну (~2.06 %): редкие
    знаки выровнены, чтобы модель видела каждый из них."""
    rare = [m for m in PUNCT if m not in ".,"]
    marks = {".": 0.15, ",": 0.15}
    each = round(0.70 / len(rare), 6)
    marks.update({m: each for m in rare[:-1]})
    marks[rare[-1]] = round(0.70 - each * (len(rare) - 1), 6)  # остаток округления -- последнему: сумма ровно 1
    return marks


@dataclass
class PunctuationTarget:
    line_share: float = 0.75  # доля строк, где есть хотя бы один знак
    marks: dict[str, float] = field(default_factory=_default_marks)  # доли по вхождениям знаков
    combo_share: float = 0.03  # доля строк с сочетанием знаков (?!, ?.., :—, »!)
    ellipsis_share: float = 0.02  # доля строк с многоточием из трёх точек подряд (отдельного символа … в словаре нет)
    cluster_share: float = 0.01  # доля строк со случайной кучкой из 2-3 знаков
    leader_share: float = 0.02  # доля строк с отточием, как в оглавлении: «Общие положения .......... 12»


@dataclass
class AlphabetTarget:
    file: str | None = None  # полный алфавит модели (все символы файла); None -- ru + en + цифры + знаки
    char_floor: float = 0.05  # символ -- не реже этой доли от средней частоты символа своей группы
    caps_line_share: float = 0.03  # строки КАПСОМ: иначе заглавных Ъ, Ы, Ь не бывает


@dataclass
class DegradeTarget:
    # Доля страниц с дефектами печати и сканирования до нарезки строк; 0 -- выключено.
    # Сам слой -- ocr_markup backend/degrade.py (Augraphy), тот же, что у /run degrade_*.
    page_share: float = 0.0
    # Строка, у которой после порчи контраст текст/фон ниже этого (уровни яркости 0-255), берётся с чистой страницы.
    min_contrast: float = 25.0
    # Эффекты {ink: [...], paper: [...], post: [...]} в формате ocr_markup ({name, p, params} или
    # {one_of: [...], p}); null -- набор по умолчанию ocr_markup (DEFAULT_EFFECTS).
    effects: dict[str, Any] | None = None


@dataclass
class BalancerConfig:
    n_lines: int = 10000
    reference: str | None = None  # dataset.tsv | balance_state.json
    # Уже готовые docx/PDF (файлы или папки): их строки отбираются первыми,
    # новые документы генерируются, только если строк не хватило.
    sources: list[str] = field(default_factory=list)
    ocr_markup_path: str = "../ocr_markup"
    output_dir: str = "out/balance"
    # Дописывать в строку dataset.tsv ширину и высоту кропа в пикселях
    # ("path\ttext\tw\th") -- формат MultiScaleDataSet с ds_width в PaddleOCR,
    # как append_crop_size в ocr_markup /run.
    append_crop_size: bool = False
    pages_per_document: int = 10
    pages_per_batch: int = 50
    phase_switch_yield: float = 0.10
    phase2_min_yield: float = 0.50
    tolerance_pp: float = 1.0
    hard_limit_pp: float = 3.0
    max_page: str = "A3"
    fonts: list[str] = field(default_factory=lambda: [
        "Liberation Sans", "Liberation Serif", "Liberation Mono", "Carlito", "PT Serif",
    ])
    # шрифт, который не может нарисовать большую долю строк (нет цифр, знаков, букв), исключается до старта
    font_max_unrenderable: float = 0.30
    size: SizeTarget = field(default_factory=SizeTarget)
    style: dict[str, float] = field(default_factory=lambda: {
        "regular": 0.40, "italic": 0.25, "bold": 0.25, "bold_italic": 0.10,
    })
    underline: float = 0.02
    length: LengthTarget = field(default_factory=LengthTarget)
    lang: dict[str, float] = field(default_factory=lambda: {"ru": 0.475, "en": 0.475, "none": 0.05})
    numbers: NumbersTarget = field(default_factory=NumbersTarget)
    punctuation: PunctuationTarget = field(default_factory=PunctuationTarget)
    alphabet: AlphabetTarget = field(default_factory=AlphabetTarget)
    degrade: DegradeTarget = field(default_factory=DegradeTarget)


def _overlay(instance: Any, data: dict[str, Any] | None, path: str) -> Any:
    """Накладывает словарь из YAML на dataclass; вложенные dataclass-поля --
    рекурсивно, списки-пары -> кортежи. Неизвестный ключ -- ошибка."""
    if not data:
        return instance
    names = {f.name for f in fields(instance)}
    for key, value in data.items():
        if key not in names:
            raise ValueError(f"unknown config key '{path}.{key}'")
        current = getattr(instance, key)
        if is_dataclass(current):
            if not isinstance(value, dict):
                raise ValueError(f"config section '{path}.{key}' must be a mapping, got {value!r}")
            value = _overlay(current, value, f"{path}.{key}")
        elif isinstance(current, tuple):
            if not isinstance(value, (list, tuple)) or len(value) != len(current):
                raise ValueError(f"config key '{path}.{key}' must be a list of {len(current)} values, got {value!r}")
            value = tuple(value)
        setattr(instance, key, value)
    return instance


def _check_shares(name: str, shares: dict[str, float], keys: tuple[str, ...], errors: list[str]) -> None:
    if set(shares) != set(keys):
        errors.append(f"balancer.{name} must have exactly keys {list(keys)}, got {sorted(shares)}")
    elif any(v < 0 for v in shares.values()) or abs(sum(shares.values()) - 1.0) > _SHARE_EPS:
        errors.append(f"balancer.{name} shares must be non-negative and sum to 1, got {shares}")


def _check_lang(shares: dict[str, float], errors: list[str]) -> None:
    """Языковые доли: любое непустое подмножество LANG_KEYS (обратная совместимость
    с ru/en-конфигами), неотрицательные, сумма ровно 1."""
    if not shares or not set(shares) <= set(LANG_KEYS):
        errors.append(f"balancer.lang must be a non-empty subset of {list(LANG_KEYS)}, got {sorted(shares)}")
    elif any(v < 0 for v in shares.values()) or abs(sum(shares.values()) - 1.0) > _SHARE_EPS:
        errors.append(f"balancer.lang shares must be non-negative and sum to 1, got {shares}")


def _check_range(name: str, outer: tuple[float, float], inner: tuple[float, float], errors: list[str]) -> None:
    lo, hi = outer
    if not lo < hi:
        errors.append(f"balancer.{name}.range must be [min, max] with min < max, got {list(outer)}")
    if not lo <= inner[0] < inner[1] <= hi:
        errors.append(f"balancer.{name}.plateau must lie inside range {list(outer)}, got {list(inner)}")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_degrade(degrade: DegradeTarget, errors: list[str]) -> None:
    """Числа и форма; сами эффекты проверяет ocr_markup при загрузке (check_degrade_effects)."""
    if not _is_number(degrade.page_share) or not 0 <= degrade.page_share <= 1:
        errors.append(f"balancer.degrade.page_share must be a number between 0 and 1, got {degrade.page_share!r}")
    if not _is_number(degrade.min_contrast) or degrade.min_contrast < 0:
        errors.append(f"balancer.degrade.min_contrast must be a number >= 0, got {degrade.min_contrast!r}")
    if degrade.effects is not None and not isinstance(degrade.effects, dict):
        errors.append(f"balancer.degrade.effects must be a mapping {{ink, paper, post}} or null, got {degrade.effects!r}")


def validate_balancer_config(cfg: BalancerConfig) -> None:
    """ValueError со списком всех ошибок сразу."""
    errors: list[str] = []
    if not isinstance(cfg.n_lines, int) or cfg.n_lines < 1:
        errors.append(f"balancer.n_lines must be an integer >= 1, got {cfg.n_lines!r}")
    if not cfg.fonts or len(set(cfg.fonts)) != len(cfg.fonts):
        errors.append(f"balancer.fonts must be a non-empty list of unique families, got {cfg.fonts!r}")
    if not 0 < cfg.tolerance_pp <= cfg.hard_limit_pp:
        errors.append(
            f"balancer.tolerance_pp must be > 0 and <= hard_limit_pp, got {cfg.tolerance_pp} / {cfg.hard_limit_pp}"
        )
    for name in ("pages_per_document", "pages_per_batch"):
        if getattr(cfg, name) < 1:
            errors.append(f"balancer.{name} must be >= 1")
    for name in ("phase_switch_yield", "phase2_min_yield", "underline", "font_max_unrenderable"):
        if not 0.0 <= getattr(cfg, name) <= 1.0:
            errors.append(f"balancer.{name} must be between 0 and 1")
    if cfg.phase_switch_yield <= 0:
        errors.append("balancer.phase_switch_yield must be > 0 (at 0 phase 1 would never end)")
    if not all(isinstance(src, str) and src for src in cfg.sources):
        errors.append(f"balancer.sources must be a list of paths, got {cfg.sources!r}")
    if not isinstance(cfg.append_crop_size, bool):
        errors.append(f"balancer.append_crop_size must be true or false, got {cfg.append_crop_size!r}")
    if cfg.max_page not in ("A4", "A3"):
        errors.append(f"balancer.max_page must be 'A4' or 'A3', got {cfg.max_page!r}")

    _check_shares("style", cfg.style, STYLE_KEYS, errors)
    _check_lang(cfg.lang, errors)
    _check_range("size", cfg.size.range, cfg.size.plateau, errors)
    _check_range("length", cfg.length.range, cfg.length.plateau, errors)
    if cfg.size.step <= 0 or abs(cfg.size.step * 10 - round(cfg.size.step * 10)) > 1e-9:
        # метки бинов -- с одним знаком после запятой: шаг 0.25 дал бы «8.2» для 8.25
        errors.append(f"balancer.size.step must be a positive multiple of 0.1, got {cfg.size.step}")
    if cfg.length.bin < 1 or cfg.length.range[0] < 1:
        errors.append("balancer.length.bin and length.range must start at >= 1")
    if not 0 < cfg.size.tail_end_weight <= 1 or not 0 < cfg.length.tail_floor <= 1:
        errors.append("balancer.size.tail_end_weight and length.tail_floor must be in (0, 1]")
    if not 0 <= cfg.numbers.line_share <= 1 or not 0 <= cfg.numbers.roman_share <= 1:
        errors.append("balancer.numbers.line_share and roman_share must be between 0 and 1")
    lo, hi = cfg.numbers.digits_range
    if not 1 <= lo <= hi:
        errors.append(f"balancer.numbers.digits_range must be [min, max] with 1 <= min <= max, got {[lo, hi]}")

    punct = cfg.punctuation
    bad_marks = any(len(m) != 1 or w < 0 for m, w in punct.marks.items())
    if not punct.marks or bad_marks or abs(sum(punct.marks.values()) - 1.0) > _SHARE_EPS:
        errors.append("balancer.punctuation.marks must map single characters to non-negative shares summing to 1")
    for name in ("line_share", "combo_share", "ellipsis_share", "cluster_share", "leader_share"):
        if not 0 <= getattr(punct, name) <= 1:
            errors.append(f"balancer.punctuation.{name} must be between 0 and 1")
    if not 0 < cfg.alphabet.char_floor <= 1 or not 0 <= cfg.alphabet.caps_line_share <= 1:
        errors.append("balancer.alphabet.char_floor must be in (0, 1], caps_line_share in [0, 1]")
    if cfg.alphabet.file and not Path(cfg.alphabet.file).is_file():
        errors.append(f"balancer.alphabet.file not found: {cfg.alphabet.file}")

    _check_degrade(cfg.degrade, errors)

    if errors:
        raise ValueError("invalid balancer config:\n" + "\n".join(f"  - {e}" for e in errors))


def load_balancer_config(path: Path) -> BalancerConfig:
    raw: dict[str, Any] = {}
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    cfg = _overlay(BalancerConfig(), raw.get("balancer"), "balancer")
    validate_balancer_config(cfg)
    return cfg
