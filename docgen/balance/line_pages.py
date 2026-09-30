"""
Фаза 2: docx из однострочных абзацев.

Каждая строка -- отдельный абзац с одним run'ом нужного шрифта, кегля и
стиля, выравнивание влево, без отступов: строка не переносится, поэтому в
PDF она -- ровно один text-объект. Строки раскладываются по документам
по наименьшему листу, на который помещается строка (A4 книжная ... A3
альбомная): лист не шире нужного, но и без переносов.
"""
from __future__ import annotations

import random
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm, Pt, RGBColor

from ..oxml_extras import configure_page
from .feasibility import DEFAULT_EM_PER_CHAR, EM_PER_CHAR, MIN_MARGIN_MM
from .line_plan import LineSpec

# (лист, ориентация, полезная ширина в мм при полях MIN_MARGIN_MM), по возрастанию.
_PAGE_CLASSES = [
    ("A4", "portrait", 210), ("A4", "landscape", 297), ("A3", "portrait", 297), ("A3", "landscape", 420),
]
# Реальная строка бывает шире средней оценки (много широких букв): запас.
_WIDTH_SAFETY = 0.85
_PT_PER_MM = 72 / 25.4
_BLACK = (0, 0, 0)
_COLOR_PROBABILITY = 0.2  # доля строк не чёрным цветом (из палитры генератора)


def estimate_width_pt(text: str, spec: LineSpec) -> float:
    return len(text) * EM_PER_CHAR.get((spec.font, spec.style), DEFAULT_EM_PER_CHAR) * spec.size


def page_class(width_pt: float, max_page: str) -> Optional[Tuple[str, str]]:
    """Наименьший лист, где строка помещается с запасом; None -- нигде."""
    allowed = [c for c in _PAGE_CLASSES if max_page == "A3" or c[0] == "A4"]
    for size, orientation, page_mm in allowed:
        if width_pt <= (page_mm - 2 * MIN_MARGIN_MM) * _PT_PER_MM * _WIDTH_SAFETY:
            return size, orientation
    size, orientation, page_mm = allowed[-1]
    return (size, orientation) if width_pt <= (page_mm - 2 * MIN_MARGIN_MM) * _PT_PER_MM else None


def _add_line(doc, spec: LineSpec, text: str, color: Tuple[int, int, int], rng: random.Random) -> None:
    paragraph = doc.add_paragraph()
    fmt = paragraph.paragraph_format
    fmt.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fmt.left_indent = fmt.first_line_indent = Pt(0)
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(rng.choice([0, 2, 4, 6]))
    fmt.line_spacing = 1.0
    run = paragraph.add_run(text)
    run.font.name = spec.font
    run.font.size = Pt(spec.size)
    run.font.bold = spec.style in ("bold", "bold_italic")
    run.font.italic = spec.style in ("italic", "bold_italic")
    run.font.underline = spec.underline
    run.font.color.rgb = RGBColor(*color)


def build_line_docs(lines: Sequence[Tuple[LineSpec, str]], out_dir: Path, batch: int, max_page: str,
                    palette: Sequence[Tuple[int, int, int]], rng: random.Random) -> Tuple[List[Path], int]:
    """docx по листам; (пути, сколько строк не поместилось ни на один лист)."""
    groups: Dict[Tuple[str, str], List[Tuple[LineSpec, str]]] = {}
    skipped = 0
    for spec, text in lines:
        cls = page_class(estimate_width_pt(text, spec), max_page)
        if cls is None:
            skipped += 1
            continue
        groups.setdefault(cls, []).append((spec, text))

    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for (size, orientation), group in sorted(groups.items()):
        doc = Document()
        section = doc.sections[0]
        configure_page(section, size, orientation)
        section.left_margin = section.right_margin = Mm(MIN_MARGIN_MM)
        section.top_margin = section.bottom_margin = Mm(MIN_MARGIN_MM)
        for spec, text in group:
            color = rng.choice(list(palette)) if palette and rng.random() < _COLOR_PROBABILITY else _BLACK
            _add_line(doc, spec, text, color, rng)
        path = out_dir / f"{batch:04d}_lines_{size}_{orientation}.docx"
        doc.save(str(path))
        paths.append(path)
    return paths, skipped
