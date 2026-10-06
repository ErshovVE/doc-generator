"""
Дефекты печати и сканирования на отрисованной странице (Augraphy) до нарезки строк.

Страница портится целиком, поэтому пятна, тени, неравномерное освещение и
просвечивание согласованы по всей странице, как на настоящем скане. Эффекты
только «чернильные», «бумажные» и «постпечатные»: геометрию они не меняют,
боксы строк текстового слоя остаются точными.

Метка должна совпадать с нарисованным, поэтому каждая строка проверяется:
если на испорченном кропе текст почти слился с фоном или его закрыли пятна,
строка берётся с чистой страницы (см. legible()).

Эффекты описываются в YAML как данные: {name, p, params} -- класс Augraphy с
параметрами, {one_of: [...], p} -- один из списка. Augraphy импортируется только
при включённой деградации: без неё зависимость не нужна.
"""
from __future__ import annotations

import random
from typing import Any, Dict, List, Sequence

import numpy as np

# Пороги legible(). По всей строке: доля пикселей текста, оставшихся текстом, и доля фона, ставшего похожим на
# текст (пятна, полосы поверх букв). То же по окнам шириной в полвысоты строки (~буква): стёртое или залитое
# одно слово длинной строки по всей строке почти не видно.
MIN_INK_KEPT = 0.7
MAX_DARK_BACKGROUND = 0.08
MIN_WINDOW_INK_KEPT = 0.25
MAX_WINDOW_DARK_BACKGROUND = 0.35
# Ниже этой доли контраста чистой строки порог не опускается (бледный текст сам по себе).
MIN_CONTRAST_SHARE = 0.5
# Кроп, где текста или фона меньше стольких пикселей (точка, тире): сравнивается попиксельно.
_MIN_INK_PIXELS = 10
MAX_TINY_MEAN_DIFF = 40.0
_EFFECT_KEYS = {"name", "p", "params", "one_of"}
PHASES = ("ink", "paper", "post")


class GeometryChangedError(ValueError):
    """Эффект изменил размер или каналы страницы: боксы строк больше не совпадают с пикселями."""

# Набор по умолчанию: всё, что заметно на строке и укладывается в ~2 с на страницу A4 200 dpi.
# Не взяты: InkShifter и Hollow (4-6 с на страницу), Markup и BadPhotoCopy (падают внутри Augraphy/numba),
# геометрические эффекты.
DEFAULT_INK: List[Dict[str, Any]] = [
    {"one_of": [
        {"name": "InkBleed", "params": {"intensity_range": [0.3, 0.6], "kernel_size": [3, 3], "severity": [0.2, 0.4]}},
        {"name": "LowInkRandomLines", "params": {"count_range": [5, 30], "use_consistent_lines": False}},
        {"name": "LowInkPeriodicLines", "params": {"count_range": [2, 5], "period_range": [16, 48]}},
        {"name": "InkMottling"},
    ], "p": 0.5},
    {"name": "Letterpress", "p": 0.15},
]
DEFAULT_PAPER: List[Dict[str, Any]] = [
    {"one_of": [
        {"name": "NoiseTexturize", "params": {"sigma_range": [3, 10], "turbulence_range": [2, 5]}},
        {"name": "BrightnessTexturize", "params": {"texturize_range": [0.9, 0.99], "deviation": 0.03}},
    ], "p": 0.5},
    {"name": "Stains", "p": 0.1},
]
DEFAULT_POST: List[Dict[str, Any]] = [
    {"one_of": [
        {"name": "DirtyRollers", "params": {"line_width_range": [2, 32]}},
        {"name": "DirtyDrum", "params": {"line_width_range": [1, 3], "noise_intensity": 0.2}},
    ], "p": 0.2},
    {"one_of": [
        {"name": "LightingGradient", "params": {"max_brightness": 255, "min_brightness": 120,
                                                "mode": "gaussian", "transparency": 0.3}},
        {"name": "ShadowCast", "params": {"shadow_opacity_range": [0.2, 0.5]}},
    ], "p": 0.2},
    {"name": "BleedThrough", "p": 0.15, "params": {"intensity_range": [0.1, 0.2], "alpha": 0.1}},
    {"name": "SubtleNoise", "p": 0.3, "params": {"subtle_range": 8}},
    {"name": "Faxify", "p": 0.1, "params": {"scale_range": [0.8, 1.0], "monochrome": 0}},
    {"name": "Gamma", "p": 0.2},
    {"name": "Jpeg", "p": 0.3, "params": {"quality_range": [40, 85]}},
]


def _params(raw: Dict[str, Any]) -> Dict[str, Any]:
    # YAML даёт списки, а Augraphy ждёт кортежи-диапазоны
    return {k: tuple(v) if isinstance(v, list) else v for k, v in raw.items()}


def spec_errors(spec: Any, where: str) -> List[str]:
    """Ошибки формы описания эффекта (без импорта Augraphy)."""
    if not isinstance(spec, dict):
        return [f"{where}: effect must be a mapping, got {spec!r}"]
    errors = []
    if set(spec) - _EFFECT_KEYS or ("name" in spec) == ("one_of" in spec):
        errors.append(f"{where}: effect must have either 'name' or 'one_of' (plus 'p', 'params'), got {spec!r}")
    p = spec.get("p", 1.0)
    if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 <= p <= 1:
        errors.append(f"{where}: 'p' must be a number between 0 and 1, got {p!r}")
    if not isinstance(spec.get("params", {}), dict):
        errors.append(f"{where}: 'params' must be a mapping, got {spec['params']!r}")
    if "one_of" in spec:
        children = spec["one_of"]
        if not isinstance(children, list) or not children:
            errors.append(f"{where}: 'one_of' must be a non-empty list, got {children!r}")
        else:
            for i, child in enumerate(children):
                errors += spec_errors(child, f"{where}.one_of[{i}]")
                if isinstance(child, dict) and "p" in child:
                    errors.append(f"{where}.one_of[{i}]: 'p' of a one_of child is ignored -- set it on the one_of")
    return errors


def build_effect(spec: Dict[str, Any]):
    import augraphy

    errors = spec_errors(spec, "effect")
    if errors:
        raise ValueError("; ".join(errors))
    p = float(spec.get("p", 1.0))
    if "one_of" in spec:
        return augraphy.OneOf([build_effect({**child, "p": 1.0}) for child in spec["one_of"]], p=p)
    cls = getattr(augraphy, spec["name"], None)
    if cls is None:
        raise ValueError(f"unknown Augraphy effect {spec['name']!r}")
    return cls(p=p, **_params(spec.get("params") or {}))


def build_pipeline(ink: Sequence[Dict], paper: Sequence[Dict], post: Sequence[Dict]):
    import augraphy

    return augraphy.AugraphyPipeline(ink_phase=[build_effect(s) for s in ink],
                                     paper_phase=[build_effect(s) for s in paper],
                                     post_phase=[build_effect(s) for s in post])


def degrade_page(image: np.ndarray, ink: Sequence[Dict], paper: Sequence[Dict], post: Sequence[Dict],
                 seed: int) -> np.ndarray:
    """Испорченная копия страницы того же размера и с тем же числом каналов."""
    import cv2

    # Augraphy берёт случайные числа из глобальных random/np.random/cv2: засеваем их сидом страницы и
    # возвращаем random/np.random остальной генерации. Повтор побайтный не всегда: у jit-функций numba свой
    # генератор, а BleedThrough берёт «оборот» из общего augraphy_cache.
    py_state, np_state = random.getstate(), np.random.get_state()
    try:
        random.seed(seed)
        np.random.seed(seed)
        cv2.setRNGSeed(seed % 2**31)
        out = build_pipeline(ink, paper, post)(image)  # конструкторы эффектов тоже тянут случайные числа
    finally:
        random.setstate(py_state)
        np.random.set_state(np_state)
    if out.ndim == 2 and image.ndim == 3:
        out = np.repeat(out[:, :, None], image.shape[2], axis=2)
    if out.shape != image.shape:
        raise GeometryChangedError(f"degradation changed the page geometry {image.shape} -> {out.shape}: "
                         "only non-geometric Augraphy effects are allowed")
    return np.ascontiguousarray(out, dtype=np.uint8)


def _gray(image: np.ndarray) -> np.ndarray:
    return image.mean(axis=2) if image.ndim == 3 else image.astype(np.float64)


def _ink_mask(gray: np.ndarray) -> np.ndarray:
    """Пиксели текста чистого кропа: меньшинство по одну сторону середины яркости
    (тёмный текст на светлом и светлый на тёмной плашке)."""
    dark = gray < (gray.min() + gray.max()) / 2
    return dark if dark.mean() <= 0.5 else ~dark


def _windows_ok(ink: np.ndarray, like_ink: np.ndarray) -> bool:
    height, width = ink.shape
    step = max(4, height // 2)
    for x in range(0, width, step):
        ink_w, like_w = ink[:, x:x + step], like_ink[:, x:x + step]
        n_ink = ink_w.sum()
        if n_ink >= _MIN_INK_PIXELS and like_w[ink_w].mean() < MIN_WINDOW_INK_KEPT:
            return False  # слово стёрто или выцвело
        if (~ink_w).sum() >= _MIN_INK_PIXELS and like_w[~ink_w].mean() > MAX_WINDOW_DARK_BACKGROUND:
            return False  # пятно или полоса поверх букв
    return True


def legible(clean: np.ndarray, noisy: np.ndarray, min_contrast: float) -> bool:
    """Читается ли строка после порчи так же, как до неё.

    Пиксели текста берутся с чистого кропа. На испорченном: контраст текст/фон не меньше
    min_contrast (для бледного текста -- не меньше половины его собственного); почти весь
    текст остался текстом, а фон почти нигде не стал похож на текст -- по всей строке и в
    каждом окне шириной около буквы. Кроп почти без текста или без фона (точка, тире)
    должен остаться близким к чистому попиксельно."""
    g_clean, g_noisy = _gray(clean), _gray(noisy)
    ink = _ink_mask(g_clean)
    if ink.sum() < _MIN_INK_PIXELS or (~ink).sum() < _MIN_INK_PIXELS:
        return bool(np.abs(g_noisy - g_clean).mean() <= MAX_TINY_MEAN_DIFF)
    sign = 1.0 if np.median(g_clean[~ink]) >= np.median(g_clean[ink]) else -1.0  # тёмный текст: +1
    clean_contrast = sign * (np.median(g_clean[~ink]) - np.median(g_clean[ink]))
    bg, fg = np.median(g_noisy[~ink]), np.median(g_noisy[ink])
    if sign * (bg - fg) < min(min_contrast, MIN_CONTRAST_SHARE * clean_contrast):
        return False
    like_ink = sign * (g_noisy - (bg + fg) / 2) < 0  # по ту же сторону порога, что текст
    if like_ink[ink].mean() < MIN_INK_KEPT or like_ink[~ink].mean() > MAX_DARK_BACKGROUND:
        return False
    return _windows_ok(ink, like_ink)
