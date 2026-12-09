"""
Какие строки физически помещаются на лист: маска допустимых сочетаний
шрифт × стиль × кегль × длина.

Строка в датасете -- одна визуальная строка без переносов, поэтому её
ширина `длина × средняя ширина символа × кегль` не может превышать полезную
ширину листа. Самый широкий лист -- A3 альбомный.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from collections.abc import Set as AbstractSet

import numpy as np

from .targets import Targets

# Средняя ширина символа в долях кегля (em), по начертаниям: максимум из ru и
# en. Замерено на 757 страницах разведки (docs/BALANCER.md, этап 0):
# ширина рамки строки из pdfium / (число символов × кегль), рендер -- Docker,
# LibreOffice. У кириллицы символ шире латиницы на 10-20 %.
EM_PER_CHAR: dict[tuple[str, str], float] = {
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
    # Шрифты, добавленные 2026-10-02: замер на русской и английской фразе в том же Docker
    # (максимум из двух) x 1.077 -- наибольшее отношение замера разведки к такому замеру у пяти
    # шрифтов выше (у моноширинных x 1.01: ширина символа у них постоянная).
    ("PT Sans", "regular"): 0.509, ("PT Sans", "italic"): 0.501,
    ("PT Sans", "bold"): 0.517, ("PT Sans", "bold_italic"): 0.505,
    ("DejaVu Sans", "regular"): 0.626, ("DejaVu Sans", "italic"): 0.626,
    ("DejaVu Sans", "bold"): 0.688, ("DejaVu Sans", "bold_italic"): 0.687,
    ("DejaVu Serif", "regular"): 0.621, ("DejaVu Serif", "italic"): 0.639,
    ("DejaVu Serif", "bold"): 0.694, ("DejaVu Serif", "bold_italic"): 0.711,
    ("DejaVu Sans Mono", "regular"): 0.611, ("DejaVu Sans Mono", "italic"): 0.611,
    ("DejaVu Sans Mono", "bold"): 0.612, ("DejaVu Sans Mono", "bold_italic"): 0.611,
    ("FreeSerif", "regular"): 0.49, ("FreeSerif", "italic"): 0.492,
    ("FreeSerif", "bold"): 0.542, ("FreeSerif", "bold_italic"): 0.523,
    ("FreeSans", "regular"): 0.523, ("FreeSans", "italic"): 0.54,
    ("FreeSans", "bold"): 0.589, ("FreeSans", "bold_italic"): 0.587,
    ("FreeMono", "regular"): 0.609, ("FreeMono", "italic"): 0.61,
    ("FreeMono", "bold"): 0.61, ("FreeMono", "bold_italic"): 0.609,
    ("Noto Sans", "regular"): 0.575, ("Noto Sans", "italic"): 0.556,
    ("Noto Sans", "bold"): 0.619, ("Noto Sans", "bold_italic"): 0.591,
    ("Noto Serif", "regular"): 0.593, ("Noto Serif", "italic"): 0.586,
    ("Noto Serif", "bold"): 0.627, ("Noto Serif", "bold_italic"): 0.634,
    ("IBM Plex Sans", "regular"): 0.547, ("IBM Plex Sans", "italic"): 0.535,
    ("IBM Plex Sans", "bold"): 0.577, ("IBM Plex Sans", "bold_italic"): 0.557,
    ("IBM Plex Serif", "regular"): 0.576, ("IBM Plex Serif", "italic"): 0.531,
    ("IBM Plex Serif", "bold"): 0.604, ("IBM Plex Serif", "bold_italic"): 0.573,
    ("IBM Plex Mono", "regular"): 0.608, ("IBM Plex Mono", "italic"): 0.609,
    ("IBM Plex Mono", "bold"): 0.609, ("IBM Plex Mono", "bold_italic"): 0.61,
    ("Open Sans", "regular"): 0.569, ("Open Sans", "italic"): 0.551,
    ("Open Sans", "bold"): 0.618, ("Open Sans", "bold_italic"): 0.592,
    ("Roboto", "regular"): 0.548, ("Roboto", "italic"): 0.532,
    ("Roboto", "bold"): 0.558, ("Roboto", "bold_italic"): 0.543,
    ("Roboto Condensed", "regular"): 0.486, ("Roboto Condensed", "italic"): 0.472,
    ("Roboto Condensed", "bold"): 0.494, ("Roboto Condensed", "bold_italic"): 0.482,
    ("CMU Serif", "regular"): 0.545, ("CMU Serif", "italic"): 0.554,
    ("CMU Serif", "bold"): 0.626, ("CMU Serif", "bold_italic"): 0.64,
    ("CMU Sans Serif", "regular"): 0.521, ("CMU Sans Serif", "italic"): 0.521,
    ("CMU Sans Serif", "bold"): 0.574, ("CMU Sans Serif", "bold_italic"): 0.574,
    ("Amstelvar", "regular"): 0.589, ("Amstelvar", "italic"): 0.564,
    ("Amstelvar", "bold"): 0.674, ("Amstelvar", "bold_italic"): 0.68,
    ("Tenada", "regular"): 0.596, ("Tenada", "italic"): 0.601,
    ("Tenada", "bold"): 0.597, ("Tenada", "bold_italic"): 0.6,
    ("Jun", "regular"): 0.479, ("Jun", "italic"): 0.495,
    ("Jun", "bold"): 0.48, ("Jun", "bold_italic"): 0.494,
    ("Pastry Chef Cyrillic", "regular"): 0.453, ("Pastry Chef Cyrillic", "italic"): 0.458,
    ("Pastry Chef Cyrillic", "bold"): 0.453, ("Pastry Chef Cyrillic", "bold_italic"): 0.458,
    ("TUPIK", "regular"): 0.474, ("TUPIK", "italic"): 0.48,
    ("TUPIK", "bold"): 0.474, ("TUPIK", "bold_italic"): 0.48,
    ("Glanz", "regular"): 0.473, ("Glanz", "italic"): 0.49,
    ("Glanz", "bold"): 0.473, ("Glanz", "bold_italic"): 0.489,
    ("KS Bistra", "regular"): 0.517, ("KS Bistra", "italic"): 0.521,
    ("KS Bistra", "bold"): 0.516, ("KS Bistra", "bold_italic"): 0.52,
    ("MM2", "regular"): 0.601, ("MM2", "italic"): 0.605,
    ("MM2", "bold"): 0.601, ("MM2", "bold_italic"): 0.605,
    ("Renaissance", "regular"): 0.439, ("Renaissance", "italic"): 0.446,
    ("Renaissance", "bold"): 0.438, ("Renaissance", "bold_italic"): 0.445,
    ("Seenonim", "regular"): 0.741, ("Seenonim", "italic"): 0.745,
    ("Seenonim", "bold"): 0.742, ("Seenonim", "bold_italic"): 0.746,
    ("Structura", "regular"): 0.654, ("Structura", "italic"): 0.659,
    ("Structura", "bold"): 0.654, ("Structura", "bold_italic"): 0.658,
    ("Tristan", "regular"): 0.542, ("Tristan", "italic"): 0.546,
    ("Tristan", "bold"): 0.542, ("Tristan", "bold_italic"): 0.547,
    ("Bim", "regular"): 0.556, ("Bim", "italic"): 0.56,
    ("Bim", "bold"): 0.556, ("Bim", "bold_italic"): 0.558,
    ("Buira", "regular"): 0.468, ("Buira", "italic"): 0.472,
    ("Buira", "bold"): 0.465, ("Buira", "bold_italic"): 0.472,
    ("GNF", "regular"): 0.567, ("GNF", "italic"): 0.572,
    ("GNF", "bold"): 0.565, ("GNF", "bold_italic"): 0.572,
    ("Singfried-01", "regular"): 0.391, ("Singfried-01", "italic"): 0.397,
    ("Singfried-01", "bold"): 0.39, ("Singfried-01", "bold_italic"): 0.397,
    ("Special Elite", "regular"): 0.556, ("Special Elite", "italic"): 0.563,
    ("Special Elite", "bold"): 0.556, ("Special Elite", "bold_italic"): 0.562,
    ("Tsap_tsarap", "regular"): 0.41, ("Tsap_tsarap", "italic"): 0.414,
    ("Tsap_tsarap", "bold"): 0.411, ("Tsap_tsarap", "bold_italic"): 0.414,
    # Грузинские семейства (добавлены 2026-12-09): замер hmtx advance по ka-слову
    # ../PaddleOCR/ka/wiki_words.txt + английскому тексту, x1.077 -- scripts/measure_ka_fonts.py.
    # У всех только regular; у двух Noto есть настоящие bold-начертания (SemiBold/Bold/Black),
    # italic нет ни у одного. Bold-запись = максимум по начертаниям стиля (Black).
    ("BPG Typewriter A", "regular"): 0.554,
    ("BPG Ucnobi GPL&GNU", "regular"): 0.462,
    ("BPG Venuri Caps 2020", "regular"): 0.649,
    ("BPG WEB 001", "regular"): 0.645,
    ("BPG WEB 001 Caps", "regular"): 0.712,
    ("BPG Web 002", "regular"): 0.615,
    ("BPG Web 002 Caps", "regular"): 0.749,
    ("Cybergeo", "regular"): 0.471,
    ("Droid Sans Georgian", "regular"): 0.569,
    ("Noto Sans Georgian", "regular"): 0.662, ("Noto Sans Georgian", "bold"): 0.712,
    ("Noto Serif Georgian", "regular"): 0.653, ("Noto Serif Georgian", "bold"): 0.724,
}
# Для шрифта без замера -- как у моноширинного, чтобы маска не пропустила
# строку, которая не влезет.
DEFAULT_EM_PER_CHAR = 0.61

_LANDSCAPE_WIDTH_MM = {"A4": 297.0, "A3": 420.0}
MIN_MARGIN_MM = 10.0
# Запас на разброс ширины конкретных слов вокруг средней.
FIT_SAFETY = 0.95
PT_PER_MM = 72 / 25.4



def usable_width_pt(max_page: str) -> float:
    """Полезная ширина самого широкого разрешённого листа (альбомная ориентация)."""
    return (_LANDSCAPE_WIDTH_MM[max_page] - 2 * MIN_MARGIN_MM) * PT_PER_MM


def max_chars(
    font: str,
    style: str,
    size: float,
    width_pt: float,
    widths: Mapping[tuple[str, str], float] = EM_PER_CHAR,
) -> int:
    em = widths.get((font, style), DEFAULT_EM_PER_CHAR)
    return math.floor(width_pt * FIT_SAFETY / (em * size))


def _bin_start(label: str) -> int:
    return int(label.split("-", 1)[0])


def feasibility_mask(
    targets: Targets,
    max_page: str,
    widths: Mapping[tuple[str, str], float] = EM_PER_CHAR,
    styles: Mapping[str, AbstractSet[str]] | None = None,
) -> np.ndarray:
    """bool[font, style, size, length]: True -- в бин длины попадает хотя бы
    одна строка, которая влезает (начало бина <= максимума символов).
    styles -- настоящие начертания семейства (fonts.probe_fonts): остальных
    у шрифта нет, их клетки недостижимы."""
    axes = targets.axes
    width = usable_width_pt(max_page)
    starts = np.array([_bin_start(label) for label in axes["length"].bins])
    sizes = [float(label) for label in axes["size"].bins]
    mask = np.zeros(tuple(len(axes[a].bins) for a in ("font", "style", "size", "length")), dtype=bool)
    for f, font in enumerate(axes["font"].bins):
        for s, style in enumerate(axes["style"].bins):
            if styles is not None and style not in styles.get(font, ()):
                continue
            for z, size in enumerate(sizes):
                mask[f, s, z] = starts <= max_chars(font, style, size, width, widths)
    return mask
