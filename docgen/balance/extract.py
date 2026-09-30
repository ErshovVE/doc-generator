"""
Строки-кандидаты из PDF: текст, признаки и кроп каждой строки текстового
слоя. Извлечение -- `backend/pdf_extract.py` из репозитория ocr_markup,
импортируемый как библиотека (путь -- balancer.ocr_markup_path или
переменная окружения OCR_MARKUP_PATH).
"""
from __future__ import annotations

import importlib
import os
import random
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Iterator, List, Sequence

import numpy as np

from .features import LineFeatures, text_features, with_style

RENDER_DPI = 200  # как PDF_RENDER_DPI в ocr_markup: кропы того же масштаба
# Заполнители оглавления и подчёркивания: "........", "____".
_FILLER = re.compile(r"([^\w\s]|_)\1{3,}")
_CONTROL = re.compile(r"[\t\r\n]")
# Символы, которых на кропе нет или которые ничего не значат: управляющие, «�»
# (pdfium не знает символа), частная область Unicode и суррогаты.
_GARBAGE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd\ue000-\uf8ff\ud800-\udfff]")


def load_pdf_extract(ocr_markup_path: str) -> ModuleType:
    root = Path(os.environ.get("OCR_MARKUP_PATH") or ocr_markup_path).resolve()
    if not (root / "backend" / "pdf_extract.py").is_file():
        raise FileNotFoundError(
            f"ocr_markup not found at {root} (expected backend/pdf_extract.py) -- "
            "set balancer.ocr_markup_path or OCR_MARKUP_PATH"
        )
    if str(root) not in sys.path:
        sys.path.append(str(root))
    module = importlib.import_module("backend.pdf_extract")
    if not hasattr(module, "extract_page_text_lines"):
        raise ImportError(f"{root}: ocr_markup is too old -- pdf_extract.extract_page_text_lines is required")
    return module


def reject_reason(text: str) -> str:
    """Почему текст не годится в датасет `path\\ttext` ("" -- годится)."""
    if _CONTROL.search(text):
        return "control_chars"  # таб/перевод строки ломают формат датасета
    if _GARBAGE.search(text):
        return "garbage_chars"
    if _FILLER.fullmatch(text):
        return "filler"
    return ""


@dataclass(frozen=True)
class Candidate:
    text: str
    features: LineFeatures
    pdf_font: str
    crop: np.ndarray
    page: int


def _crop(image: np.ndarray, box: Sequence[Sequence[float]]) -> np.ndarray:
    (x0, y0), (x1, y1) = box[0], box[2]
    return image[int(y0):int(y1), int(x0):int(x1)]


def page_candidates(
    page, page_index: int, pdf_extract: ModuleType, families: Sequence[str], rng: random.Random,
    rejected: Counter,
) -> List[Candidate]:
    image = pdf_extract.render_page(page, dpi=RENDER_DPI)
    height, width = image.shape[:2]
    candidates = []
    for line in pdf_extract.extract_page_text_lines(page, width, height, rng=rng):
        reason = reject_reason(line.text)
        crop = _crop(image, line.box)
        if not reason and crop.size == 0:
            reason = "empty_crop"
        if reason:
            rejected[reason] += 1
            continue
        style = line.style
        features = with_style(
            text_features(line.text), style.font_name, style.font_size, style.bold, style.italic, families
        )
        candidates.append(Candidate(line.text, features, style.font_name, crop, page_index))
    return candidates


def pdf_candidates(
    pdf_path: Path, pdf_extract: ModuleType, families: Sequence[str], rng: random.Random, rejected: Counter,
) -> Iterator[Candidate]:
    """Кандидаты по страницам, лениво: в памяти одна отрендеренная страница."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        for index in range(len(pdf)):
            page = pdf[index]
            try:
                yield from page_candidates(page, index, pdf_extract, families, rng, rejected)
            finally:
                page.close()
    finally:
        pdf.close()
