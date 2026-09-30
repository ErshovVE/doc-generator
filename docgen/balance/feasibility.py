"""
Какие строки физически помещаются на лист: маска допустимых сочетаний
шрифт × стиль × кегль × длина.

Строка в датасете -- одна визуальная строка без переносов, поэтому её
ширина `длина × средняя ширина символа × кегль` не может превышать полезную
ширину листа. Самый широкий лист -- A3 альбомный.
"""
from __future__ import annotations

import math
from typing import Dict, Mapping, Tuple

import numpy as np

from .targets import Targets

# Средняя ширина символа в долях кегля (em), по начертаниям: максимум из ru и
# en. Замерено на 757 страницах разведки (docs/BALANCER_PLAN.md, этап 0):
# ширина рамки строки из pdfium / (число символов × кегль), рендер -- Docker,
# LibreOffice. У кириллицы символ шире латиницы на 10-20 %.
EM_PER_CHAR: Dict[Tuple[str, str], float] = {
    ("Carlito", "regular"): 0.478, ("Carlito", "italic"): 0.501,
    ("Carlito", "bold"): 0.491, ("Carlito", "bold_italic"): 0.516,
    ("Liberation Mono", "regular"): 0.608, ("Liberation Mono", "italic"): 0.608,
    ("Liberation Mono", "bold"): 0.604, ("Liberation Mono", "bold_italic"): 0.611,
    ("Liberation Sans", "regular"): 0.528, ("Liberation Sans", "italic"): 0.551,
    ("Liberation Sans", "bold"): 0.563, ("Liberation Sans", "bold_italic"): 0.594,
    ("Liberation Serif", "regular"): 0.475, ("Liberation Serif", "italic"): 0.491,
    ("Liberation Serif", "bold"): 0.507, ("Liberation Serif", "bold_italic"): 0.508,
    ("PT Serif", "regular"): 0.526, ("PT Serif", "italic"): 0.519,
    ("PT Serif", "bold"): 0.580, ("PT Serif", "bold_italic"): 0.550,
}
# Для шрифта без замера -- как у моноширинного, чтобы маска не пропустила
# строку, которая не влезет.
DEFAULT_EM_PER_CHAR = 0.61

_LANDSCAPE_WIDTH_MM = {"A4": 297.0, "A3": 420.0}
MIN_MARGIN_MM = 10.0
# Запас на разброс ширины конкретных слов вокруг средней.
FIT_SAFETY = 0.95
_PT_PER_MM = 72 / 25.4


def usable_width_pt(max_page: str) -> float:
    """Полезная ширина самого широкого разрешённого листа (альбомная ориентация)."""
    return (_LANDSCAPE_WIDTH_MM[max_page] - 2 * MIN_MARGIN_MM) * _PT_PER_MM


def max_chars(
    font: str,
    style: str,
    size: float,
    width_pt: float,
    widths: Mapping[Tuple[str, str], float] = EM_PER_CHAR,
) -> int:
    em = widths.get((font, style), DEFAULT_EM_PER_CHAR)
    return math.floor(width_pt * FIT_SAFETY / (em * size))


def _bin_start(label: str) -> int:
    return int(label.split("-", 1)[0])


def feasibility_mask(
    targets: Targets,
    max_page: str,
    widths: Mapping[Tuple[str, str], float] = EM_PER_CHAR,
) -> np.ndarray:
    """bool[font, style, size, length]: True -- в бин длины попадает хотя бы
    одна строка, которая влезает (начало бина <= максимума символов)."""
    axes = targets.axes
    width = usable_width_pt(max_page)
    starts = np.array([_bin_start(label) for label in axes["length"].bins])
    sizes = [float(label) for label in axes["size"].bins]
    mask = np.zeros(tuple(len(axes[a].bins) for a in ("font", "style", "size", "length")), dtype=bool)
    for f, font in enumerate(axes["font"].bins):
        for s, style in enumerate(axes["style"].bins):
            for z, size in enumerate(sizes):
                mask[f, s, z] = starts <= max_chars(font, style, size, width, widths)
    return mask
