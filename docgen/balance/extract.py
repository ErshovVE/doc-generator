"""
Строки-кандидаты из PDF: текст, признаки и кроп каждой строки текстового
слоя. Извлечение -- `backend/pdf_extract.py` из репозитория ocr_markup,
импортируемый как библиотека (путь -- balancer.ocr_markup_path или
переменная окружения OCR_MARKUP_PATH).
"""
from __future__ import annotations

import importlib
import multiprocessing
import os
import random
import re
import sys
import traceback
import unicodedata
from collections import Counter, deque
from collections.abc import Iterable, Iterator, Sequence
from concurrent.futures import Executor, ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import numpy as np

from .config import DegradeTarget
from .features import LineFeatures, text_features, with_style

RENDER_DPI = 200  # как PDF_RENDER_DPI в ocr_markup: кропы того же масштаба
# Заполнители оглавления и подчёркивания: "........", "____".
_FILLER = re.compile(r"([^\w\s]|_)\1{3,}")
_CONTROL = re.compile(r"[\t\r\n]")
# Символы, которых на кропе нет или которые ничего не значат: управляющие, «�»
# (pdfium не знает символа), частная область Unicode и суррогаты.
_GARBAGE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd\ue000-\uf8ff\ud800-\udfff]")


_degrade_failure_reported = False  # первый сбой Augraphy в процессе печатается целиком, дальше -- только счётчик
_LOADED_ROOT: str | None = None  # откуда импортирован pdf_extract: процессы пула импортируют его оттуда же
_degrade_layer: ModuleType | None = None  # ocr_markup backend/degrade.py (порча страниц), если есть


def ocr_markup_root() -> str:
    if _LOADED_ROOT is None:
        raise RuntimeError("load_pdf_extract() has not been called")
    return _LOADED_ROOT


def load_pdf_extract(ocr_markup_path: str) -> ModuleType:
    global _LOADED_ROOT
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
    _use_ocr_markup_normalization(root)
    _load_degrade_layer()
    _LOADED_ROOT = str(root)
    return module


def _load_degrade_layer() -> None:
    """Порча страниц -- слой ocr_markup (backend/degrade.py); в старом ocr_markup его нет,
    тогда balancer.degrade включить нельзя (check_degrade_effects)."""
    global _degrade_layer
    try:
        _degrade_layer = importlib.import_module("backend.degrade")
    except ModuleNotFoundError as error:
        if error.name != "backend.degrade":
            raise
        _degrade_layer = None


def _degrade_options(degrade: DegradeTarget):
    options = _degrade_layer.DegradeOptions(page_share=degrade.page_share, min_contrast=degrade.min_contrast)
    if degrade.effects is not None:
        options.effects = degrade.effects
    return options


def check_degrade_effects(degrade: DegradeTarget) -> list[str]:
    """Ошибки balancer.degrade, которые видны только после загрузки ocr_markup (вызывать после
    load_pdf_extract): слой есть, Augraphy стоит, эффекты собираются."""
    if degrade.page_share <= 0:
        return []
    if _degrade_layer is None:
        return [f"balancer.degrade.page_share > 0 needs ocr_markup with backend/degrade.py ({_LOADED_ROOT})"]
    return [f"balancer.degrade.effects: {e}" for e in _degrade_layer.effects_errors(_degrade_options(degrade).effects)]


def _use_ocr_markup_normalization(root: Path) -> None:
    """Таблица нормализации меток -- одна на оба генератора датасета: берётся из
    ocr_markup (backend/labels.py, его флаг normalize_labels)."""
    global _normalize
    try:
        labels = importlib.import_module("backend.labels")
    except ModuleNotFoundError as error:
        raise ImportError(
            f"{root}: ocr_markup is too old -- backend/labels.py (label normalization) is required"
        ) from error
    _normalize = labels.LABEL_NORMALIZATION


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
    degraded: bool = False  # кроп со страницы с дефектами печати/скана (balancer.degrade)


# Символы, которые на картинке остаются как есть, а в метке заменяются на символ словаря:
# среднее тире (в русском Word пробел-дефис-пробел автозаменяется именно на него) -> длинное;
# все двойные типографские кавычки -> «"»; одинарные и апостроф ’ -> «'» (иначе «don’t» стало бы «don"t»).
# Ёлочки «» -- в словаре, остаются.
# Источник правил -- ocr_markup/backend/labels.py: load_pdf_extract() подменяет таблицу на его
# LABEL_NORMALIZATION (у прогона и у кропов ocr_markup с normalize_labels метки одинаковые). Эта копия --
# только пока ocr_markup не загружен (юнит-тесты); тест сверяет её с таблицей ocr_markup.
_MTAVRULI_TO_MKHEDRULI = {0x1C90 + i: 0x10D0 + i for i in range(33)}

_FALLBACK_NORMALIZE = str.maketrans({
    "\u2013": "\u2014",
    "\u2212": "-", "\u2011": "-",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u00a0": " ",
    "\u00d0": "\u0110",
    "\u01c4": "DŽ", "\u01c5": "Dž", "\u01c6": "dž",
    "\u01c7": "LJ", "\u01c8": "Lj", "\u01c9": "lj",
    "\u01ca": "NJ", "\u01cb": "Nj", "\u01cc": "nj",
    **_MTAVRULI_TO_MKHEDRULI,
})


_normalize = _FALLBACK_NORMALIZE


def normalize_text(text: str) -> str:
    return unicodedata.normalize("NFC", text).translate(_normalize)


def _crop(image: np.ndarray, box: Sequence[Sequence[float]]) -> np.ndarray:
    (x0, y0), (x1, y1) = box[0], box[2]
    return image[int(y0):int(y1), int(x0):int(x1)]


def _degraded(image: np.ndarray, degrade: DegradeTarget | None, rng: random.Random,
              rejected: Counter) -> np.ndarray | None:
    """Испорченная копия страницы или None (порча выключена, страница не выпала или Augraphy упала).
    rng тратится только при включённой порче: прогоны без неё не меняются."""
    global _degrade_failure_reported
    if degrade is None or degrade.page_share <= 0:
        return None
    try:
        return _degrade_layer.maybe_degrade_page(image, _degrade_options(degrade), rng)
    except _degrade_layer.GeometryChangedError:
        raise  # эффект сдвинул геометрию -- ошибка набора эффектов, а не одной страницы
    except Exception:  # noqa: BLE001 -- внутренние сбои Augraphy/numba: страница остаётся чистой, сбой виден в отчёте
        rejected["degrade_failed_pages"] += 1
        if not _degrade_failure_reported:
            _degrade_failure_reported = True
            print("balancer: page degradation failed (page stays clean, counted as degrade_failed_pages):\n"
                  f"{traceback.format_exc()}", file=sys.stderr, flush=True)
        return None


def page_candidates(
    page, page_index: int, pdf_extract: ModuleType, families: Sequence[str], rng: random.Random,
    rejected: Counter, degrade: DegradeTarget | None = None, allowed: Iterable[str] | None = None,
) -> list[Candidate]:
    """allowed -- языки прогона (base_languages по ключам balancer.lang) для
    контекстной детекции языка строк; None -- слепое прежнее поведение."""
    image = pdf_extract.render_page(page, dpi=RENDER_DPI)
    height, width = image.shape[:2]
    noisy = _degraded(image, degrade, rng, rejected)
    candidates = []
    for line in pdf_extract.extract_page_text_lines(page, width, height, rng=rng):
        text = normalize_text(line.text)
        reason = reject_reason(text)
        crop = _crop(image, line.box)
        if not reason and crop.size == 0:
            reason = "empty_crop"
        if reason:
            rejected[reason] += 1
            continue
        degraded = False
        if noisy is not None:
            noisy_crop = _crop(noisy, line.box)
            choice = _degrade_layer.choose_crop(crop, noisy_crop, degrade.min_contrast)  # None -- строку не задело
            if choice:
                crop, degraded = noisy_crop, True
            elif choice is False:
                rejected["degrade_illegible_kept_clean"] += 1  # строка не отброшена: берётся чистый кроп
        style = line.style
        features = with_style(
            text_features(text, allowed), style.font_name, style.font_size, style.bold, style.italic, families
        )
        candidates.append(Candidate(text, features, style.font_name, crop, page_index, degraded))
    return candidates


def pdf_candidates(
    pdf_path: Path, pdf_extract: ModuleType, families: Sequence[str], rng: random.Random, rejected: Counter,
    degrade: DegradeTarget | None = None, allowed: Iterable[str] | None = None,
) -> Iterator[Candidate]:
    """Кандидаты по страницам, лениво: в памяти одна отрендеренная страница."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        for index in range(len(pdf)):
            page = pdf[index]
            try:
                yield from page_candidates(page, index, pdf_extract, families, rng, rejected, degrade, allowed)
            finally:
                page.close()
    finally:
        pdf.close()


# --- разбор страниц в процессах ------------------------------------------------
# Отрисовка страницы и извлечение строк с кропами -- основное время этапа отбора
# (на 20 тыс. строк около 1 мин 50 с из 3 мин 10 с). Отбор по квотам остаётся
# последовательным и в том же порядке, а страницы одного PDF разбираются
# параллельно: в фазе 2 пакет -- один PDF, так что параллелить по PDF нечего.

_worker_module: ModuleType | None = None
_worker_pdf: tuple[str, object] | None = None  # открытый PDF процесса: следующие страницы того же файла не открывают его заново


def _worker_init(root: str) -> None:
    global _worker_module
    _worker_module = load_pdf_extract(root)


def _page_job(pdf_path: str, index: int, families: Sequence[str], seed: int,
              degrade: DegradeTarget | None = None,
              allowed: Iterable[str] | None = None) -> tuple[list[Candidate], Counter]:
    global _worker_pdf
    import pypdfium2 as pdfium

    if _worker_pdf is None or _worker_pdf[0] != pdf_path:
        if _worker_pdf is not None:
            _worker_pdf[1].close()
        _worker_pdf = (pdf_path, pdfium.PdfDocument(pdf_path))
    rejected: Counter = Counter()
    page = _worker_pdf[1][index]
    try:
        return (page_candidates(page, index, _worker_module, families, random.Random(seed), rejected, degrade, allowed),
                rejected)
    finally:
        page.close()


def make_pool(workers: int, root: str) -> Executor:
    # spawn: переносится на Windows и не наследует потоки/состояние pdfium родителя
    return ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
                               initializer=_worker_init, initargs=(root,))


def pdf_candidates_parallel(
    pdf_path: Path, pool: Executor, families: Sequence[str], base_seed: int, rejected: Counter, window: int = 4,
    degrade: DegradeTarget | None = None, allowed: Iterable[str] | None = None,
) -> Iterator[Candidate]:
    """Те же кандидаты, что pdf_candidates, в том же порядке; страницы разбирают процессы пула.
    Вперёд отправляется не больше `window` страниц -- в памяти кропы только этих страниц."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        n_pages = len(doc)
    finally:
        doc.close()
    queue: deque = deque()
    next_page = 0
    try:
        while next_page < n_pages or queue:
            while next_page < n_pages and len(queue) < max(1, window):
                queue.append(pool.submit(_page_job, str(pdf_path), next_page, list(families), base_seed + next_page,
                                         degrade, allowed))
                next_page += 1
            candidates, page_rejected = queue.popleft().result()
            rejected.update(page_rejected)
            yield from candidates
    finally:
        for future in queue:  # отбор закончился раньше PDF или ошибка -- лишнее не дожидаемся
            future.cancel()
