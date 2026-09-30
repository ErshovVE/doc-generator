"""
Выход балансировщика: `dataset.tsv` (`path\\ttext`, как good.txt в
ocr_markup), кропы `crops/N/image_XXXXX.webp` (та же схема путей),
`meta.jsonl` -- признаки каждой принятой строки, `harvested.txt` -- PDF,
которые уже прошли отбор.

Повторный запуск продолжает с того, что уже есть: счётчики принятых строк
восстанавливаются по meta.jsonl, уже отобранные PDF повторно не читаются.
Ничего из накопленного не удаляется.

Кропы сжимаются в пуле потоков (сжатие WebP отпускает GIL): add() только
ставит кроп в очередь, flush() дожидается записи файлов и лишь потом
дописывает строки в dataset.tsv/meta.jsonl -- строки без кропа не бывает.
"""
from __future__ import annotations

import dataclasses
import json
import os
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Iterator, List, Set, Tuple

import numpy as np
from PIL import Image

from .extract import Candidate
from .features import LineFeatures, text_features

CROPS_PER_FOLDER = 10000  # как в ocr_markup/backend/config.py
CROP_FILENAME_DIGITS = len(str(CROPS_PER_FOLDER))
# WebP без потерь: пиксели одинаковы при любом quality, это лишь усилие
# сжатия. 50 -- вдвое быстрее 100 (как в ocr_markup) при том же размере файла.
WEBP_EFFORT = 50


def save_crop(crop: np.ndarray, path: Path, effort: int = WEBP_EFFORT) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # lossy по умолчанию мылит мелкие буквы -- только lossless
    Image.fromarray(np.ascontiguousarray(crop)).save(path, "WEBP", lossless=True, quality=effort)


def crop_path(index: int) -> str:
    return f"crops/{index // CROPS_PER_FOLDER}/image_{index:0{CROP_FILENAME_DIGITS}d}.webp"


def _read_lines(path: Path) -> List[str]:
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [line.rstrip("\n") for line in f if line.strip()]


def meta_features(record: Dict) -> LineFeatures:
    """Признаки строки прошлого запуска: текстовые пересчитываются из самого
    текста (так у старых строк появляются и оси, добавленные позже, --
    например знаки препинания), оформление -- из записи."""
    return dataclasses.replace(
        text_features(record["text"]), font=record.get("font"), size=record.get("size"), style=record.get("style"),
    )


def _text_only_record(path: str, text: str) -> Dict:
    f = text_features(text)
    return {
        "path": path, "text": text, "font": None, "pdf_font": None, "size": None, "style": None,
        "length": f.length, "lang": f.lang, "number_digits": list(f.number_digits),
        "phase": None, "batch": None, "source": None, "page": None, "restored": True,
    }


class DatasetWriter:
    """Дописывает строки в датасет; повторное открытие продолжает нумерацию."""

    def __init__(self, out_dir: Path, workers: int = 0):
        self.out_dir = out_dir
        self._pool = ThreadPoolExecutor(max_workers=workers or os.cpu_count() or 4)
        self._pending: List[Tuple[Future, str, str]] = []  # (сохранение кропа, строка tsv, строка meta)
        self.dataset_path = out_dir / "dataset.tsv"
        self.meta_path = out_dir / "meta.jsonl"
        self.harvested_path = out_dir / "harvested.txt"
        out_dir.mkdir(parents=True, exist_ok=True)
        self._reconcile()
        self.count = len(_read_lines(self.dataset_path))
        self.harvested: Set[str] = set(_read_lines(self.harvested_path))
        self._dataset = open(self.dataset_path, "a", encoding="utf-8", newline="\n")
        self._meta = open(self.meta_path, "a", encoding="utf-8", newline="\n")

    def _reconcile(self) -> None:
        """Прерванная запись могла оставить строку только в одном из двух
        файлов -- дописываем недостающую сторону, ничего не выбрасывая. Для
        строки без meta признаки PDF неизвестны -- берутся только из текста."""
        dataset, meta = _read_lines(self.dataset_path), _read_lines(self.meta_path)
        if len(dataset) > len(meta):
            with open(self.meta_path, "a", encoding="utf-8", newline="\n") as f:
                for line in dataset[len(meta):]:
                    path, text = line.split("\t", 1)
                    f.write(json.dumps(_text_only_record(path, text), ensure_ascii=False) + "\n")
        elif len(meta) > len(dataset):
            with open(self.dataset_path, "a", encoding="utf-8", newline="\n") as f:
                for line in meta[len(dataset):]:
                    record = json.loads(line)
                    f.write(f"{record['path']}\t{record['text']}\n")

    def meta_records(self) -> Iterator[Dict]:
        if not self._meta.closed:  # отчёт читает meta.jsonl и после close()
            self.flush()
        for line in _read_lines(self.meta_path):
            yield json.loads(line)

    def add(self, candidate: Candidate, phase: int, batch: int, source: str) -> str:
        """Ставит кроп в очередь на сжатие; строка попадёт в датасет при flush()."""
        relative = crop_path(self.count)
        future = self._pool.submit(save_crop, candidate.crop, self.out_dir / relative)
        f = candidate.features
        record = {
            "path": relative, "text": candidate.text, "font": f.font, "pdf_font": candidate.pdf_font,
            "size": f.size, "style": f.style, "length": f.length, "lang": f.lang,
            "number_digits": list(f.number_digits), "phase": phase, "batch": batch,
            "source": source, "page": candidate.page,
        }
        self._pending.append((future, f"{relative}\t{candidate.text}\n", json.dumps(record, ensure_ascii=False) + "\n"))
        self.count += 1
        return relative

    def flush(self) -> None:
        """Дождаться сохранения поставленных кропов и дописать их строки (в порядке номеров)."""
        pending, self._pending = self._pending, []
        for future, dataset_line, meta_line in pending:
            future.result()  # ошибка записи кропа -- исключение, а не строка без картинки
            self._meta.write(meta_line)
            self._dataset.write(dataset_line)
        self._meta.flush()
        self._dataset.flush()

    def mark_harvested(self, source: str) -> None:
        self.flush()  # PDF «отобран» только когда все его строки уже на диске
        with open(self.harvested_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(source + "\n")
        self.harvested.add(source)

    def close(self) -> None:
        if self._dataset.closed:
            return
        self.flush()
        self._pool.shutdown()
        self._dataset.close()
        self._meta.close()

    def __enter__(self) -> "DatasetWriter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
