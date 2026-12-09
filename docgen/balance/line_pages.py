"""
Фаза 2: docx из однострочных абзацев.

Каждая строка -- отдельный абзац с одним run'ом нужного шрифта, кегля и
стиля, выравнивание влево, без отступов: строка не переносится, поэтому в
PDF она -- ровно один text-объект. Весь пакет -- один документ на самом
широком разрешённом листе (A3 альбомный): туда помещается любая строка, а
размер листа на кропе строки не виден. Одна конвертация на пакет вместо
трёх-четырёх -- в хвосте фазы 2, где пакеты по десятку строк, запуск
LibreOffice и был основным временем. Строк в пакете -- сколько влезает в
balancer.pages_per_batch страниц (по высоте строк); остальные -- в следующий.
"""
from __future__ import annotations

import random
from collections.abc import Sequence
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm, Pt, RGBColor

from ..oxml_extras import configure_page
from .feasibility import DEFAULT_EM_PER_CHAR, EM_PER_CHAR, MIN_MARGIN_MM
from .feasibility import PT_PER_MM as _PT_PER_MM
from .line_plan import LineSpec

# (лист, ориентация, полезная ширина в мм при полях MIN_MARGIN_MM), по возрастанию.
_PAGE_CLASSES = [
    ("A4", "portrait", 210), ("A4", "landscape", 297), ("A3", "portrait", 297), ("A3", "landscape", 420),
]
# Реальная строка бывает шире средней оценки (много широких букв): запас.
_WIDTH_SAFETY = 0.85
_BLACK = (0, 0, 0)
# Потолок строк в одном docx: LibreOffice 26.8.x детерминированно абортит (SIGABRT,
#rc=134) PDF-экспорт line-документов примерно от ~1300 абзацев; берём запас.
_MAX_LINES_PER_DOC = 1000
_COLOR_PROBABILITY = 0.2  # доля строк не чёрным цветом (из палитры генератора)
_SPACE_AFTER_PT = (0, 2, 4, 6)
# Высота строки ~ кегль x 1.25 (межстрочный «одинарный» у шрифтов 1.15-1.2) + отбивка после.
_LINE_HEIGHT = 1.25
_PAGE_HEIGHT_MM = {("A4", "portrait"): 297, ("A4", "landscape"): 210, ("A3", "portrait"): 420,
                   ("A3", "landscape"): 297}


def estimate_width_pt(text: str, spec: LineSpec) -> float:
    return len(text) * EM_PER_CHAR.get((spec.font, spec.style), DEFAULT_EM_PER_CHAR) * spec.size


def page_class(width_pt: float, max_page: str) -> tuple[str, str] | None:
    """Наименьший лист, где строка помещается с запасом; None -- нигде."""
    allowed = [c for c in _PAGE_CLASSES if max_page == "A3" or c[0] == "A4"]
    for size, orientation, page_mm in allowed:
        if width_pt <= (page_mm - 2 * MIN_MARGIN_MM) * _PT_PER_MM * _WIDTH_SAFETY:
            return size, orientation
    size, orientation, page_mm = allowed[-1]
    return (size, orientation) if width_pt <= (page_mm - 2 * MIN_MARGIN_MM) * _PT_PER_MM else None


def _add_line(doc, spec: LineSpec, text: str, color: tuple[int, int, int], rng: random.Random) -> None:
    paragraph = doc.add_paragraph()
    fmt = paragraph.paragraph_format
    fmt.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fmt.left_indent = fmt.first_line_indent = Pt(0)
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(rng.choice(_SPACE_AFTER_PT))
    fmt.line_spacing = 1.0
    run = paragraph.add_run(text)
    run.font.name = spec.font
    run.font.size = Pt(spec.size)
    run.font.bold = spec.style in ("bold", "bold_italic")
    run.font.italic = spec.style in ("italic", "bold_italic")
    run.font.underline = spec.underline
    run.font.color.rgb = RGBColor(*color)


def _line_height_pt(spec: LineSpec) -> float:
    return spec.size * _LINE_HEIGHT + max(_SPACE_AFTER_PT)


def fit_pages(lines: Sequence[tuple[LineSpec, str]], sheet: tuple[str, str], max_pages: int) -> int:
    """Сколько первых строк влезает в max_pages листов sheet (с запасом по высоте)."""
    page_pt = (_PAGE_HEIGHT_MM[sheet] - 2 * MIN_MARGIN_MM) * _PT_PER_MM
    used, pages = 0.0, 1
    for k, (spec, _) in enumerate(lines):
        height = _line_height_pt(spec)
        if used + height > page_pt:
            pages, used = pages + 1, 0.0
            if pages > max_pages:
                return k
        used += height
    return len(lines)


def build_line_docs(lines: Sequence[tuple[LineSpec, str]], out_dir: Path, batch: int, max_page: str,
                    palette: Sequence[tuple[int, int, int]], rng: random.Random,
                    max_pages: int) -> tuple[list[Path], int, int]:
    """Docx-и пакета (не больше _MAX_LINES_PER_DOC строк в каждом -- иначе
    LibreOffice абортит PDF-экспорт большого документа). (пути, строк не влезло
    по ширине, строк не влезло в max_pages)."""
    sheet = ("A3", "landscape") if max_page == "A3" else ("A4", "landscape")
    fitting = [(spec, text) for spec, text in lines if page_class(estimate_width_pt(text, spec), max_page)]
    too_wide = len(lines) - len(fitting)
    keep = fit_pages(fitting, sheet, max_pages)
    if not keep:
        return [], too_wide, len(fitting)

    out_dir.mkdir(parents=True, exist_ok=True)
    kept = fitting[:keep]
    chunks = [kept[i:i + _MAX_LINES_PER_DOC] for i in range(0, len(kept), _MAX_LINES_PER_DOC)]
    paths = []
    for ci, chunk in enumerate(chunks):
        doc = Document()
        section = doc.sections[0]
        configure_page(section, *sheet)
        section.left_margin = section.right_margin = Mm(MIN_MARGIN_MM)
        section.top_margin = section.bottom_margin = Mm(MIN_MARGIN_MM)
        for spec, text in chunk:
            color = rng.choice(list(palette)) if palette and rng.random() < _COLOR_PROBABILITY else _BLACK
            _add_line(doc, spec, text, color, rng)
        if len(chunks) == 1:
            name = f"{batch:04d}_lines_{sheet[0]}_{sheet[1]}.docx"
        else:
            name = f"{batch:04d}_{ci}_lines_{sheet[0]}_{sheet[1]}.docx"
        path = out_dir / name
        doc.save(str(path))
        paths.append(path)
    return paths, too_wide, len(fitting) - keep
