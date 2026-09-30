"""
Выход балансировщика: `dataset.tsv` (`path\\ttext`, как good.txt в
ocr_markup), кропы `crops/N/image_XXXXX.webp` (та же схема путей),
`meta.jsonl` -- признаки каждой принятой строки, `harvested.txt` -- PDF,
которые уже прошли отбор.

Повторный запуск продолжает с того, что уже есть: счётчики принятых строк
восстанавливаются по meta.jsonl, уже отобранные PDF повторно не читаются.
Ничего из накопленного не удаляется.

Запись -- транзакцией на PDF. add() сразу ставит кроп на сжатие в пул потоков
(сжатие WebP отпускает GIL), но строки в dataset.tsv/meta.jsonl попадают
только в commit(), когда PDF прочитан целиком и все его кропы на диске.
rollback() (ошибка или обрыв посреди PDF) удаляет кропы недочитанного PDF и
возвращает нумерацию: при повторном запуске PDF читается заново, без дублей.
"""
from __future__ import annotations

import dataclasses
import json
import os
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Dict, Iterator, List, Set, Tuple

import numpy as np
from PIL import Image

from .extract import Candidate
from .features import LineFeatures, text_features

CROPS_PER_FOLDER = 10000  # как в ocr_markup/backend/config.py
MAX_PENDING_CROPS = 256  # кропов в очереди на сжатие: дальше add() ждёт, память не растёт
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


def _heal_tail(path: Path) -> None:
    """Жёсткий обрыв мог оставить последнюю строку без перевода строки --
    следующая запись приклеилась бы к ней. Обрывок не удаляется, только
    завершается переводом строки."""
    if path.exists() and path.stat().st_size:
        with open(path, "rb") as f:
            f.seek(-1, 2)
            torn = f.read(1) != b"\n"
        if torn:
            with open(path, "ab") as f:
                f.write(b"\n")


def _split_dataset_line(line: str) -> Tuple[str, str]:
    """(путь, текст); оборванная строка без таба -- путь без текста."""
    path, _, text = line.partition("\t")
    return path, text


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
        self.dataset_path = out_dir / "dataset.tsv"
        self.meta_path = out_dir / "meta.jsonl"
        self.harvested_path = out_dir / "harvested.txt"
        self.failed_path = out_dir / "failed_pdfs.txt"
        out_dir.mkdir(parents=True, exist_ok=True)
        for path in (self.dataset_path, self.meta_path, self.harvested_path, self.failed_path):
            _heal_tail(path)
        self._reconcile()
        self.count = len(_read_lines(self.dataset_path))
        # сбойные PDF (битые, не читаются) тоже не перечитываются -- см. failed_pdfs.txt
        self.harvested: Set[str] = set(_read_lines(self.harvested_path)) | set(_read_lines(self.failed_path))
        self._pending: List[Tuple[Future, Path, str, str]] = []  # (кроп, файл, строка tsv, строка meta)
        self._dataset = open(self.dataset_path, "a", encoding="utf-8", newline="\n")
        self._meta = open(self.meta_path, "a", encoding="utf-8", newline="\n")
        self._pool = ThreadPoolExecutor(max_workers=workers or os.cpu_count() or 4)

    def _reconcile(self) -> None:
        """Прерванная запись могла оставить строку только в одном из двух
        файлов -- дописываем недостающую сторону, ничего не выбрасывая. Для
        строки без meta признаки PDF неизвестны -- берутся только из текста."""
        dataset, meta = _read_lines(self.dataset_path), _read_lines(self.meta_path)
        if len(dataset) > len(meta):
            with open(self.meta_path, "a", encoding="utf-8", newline="\n") as f:
                for line in dataset[len(meta):]:
                    f.write(json.dumps(_text_only_record(*_split_dataset_line(line)), ensure_ascii=False) + "\n")
        elif len(meta) > len(dataset):
            with open(self.dataset_path, "a", encoding="utf-8", newline="\n") as f:
                for line in meta[len(dataset):]:
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue  # оборванная запись meta без пары в dataset -- ей нечего дописать
                    f.write(f"{record['path']}\t{record['text']}\n")

    def meta_records(self) -> Iterator[Dict]:
        """Записи meta.jsonl; оборванная (не JSON) -- по строке dataset.tsv с тем же номером."""
        dataset = _read_lines(self.dataset_path)
        for i, line in enumerate(_read_lines(self.meta_path)):
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                if i < len(dataset):
                    yield _text_only_record(*_split_dataset_line(dataset[i]))

    def add(self, candidate: Candidate, phase: int, batch: int, source: str) -> str:
        """Ставит кроп на сжатие; строка попадёт в датасет при commit()."""
        self._backpressure()
        relative = crop_path(self.count)
        absolute = self.out_dir / relative
        # копия: срез держал бы в памяти всю отрисованную страницу, пока кроп ждёт сжатия
        future = self._pool.submit(save_crop, np.array(candidate.crop, copy=True), absolute)
        f = candidate.features
        record = {
            "path": relative, "text": candidate.text, "font": f.font, "pdf_font": candidate.pdf_font,
            "size": f.size, "style": f.style, "length": f.length, "lang": f.lang,
            "number_digits": list(f.number_digits), "phase": phase, "batch": batch,
            "source": source, "page": candidate.page,
        }
        self._pending.append((future, absolute, f"{relative}\t{candidate.text}\n",
                              json.dumps(record, ensure_ascii=False) + "\n"))
        self.count += 1
        return relative

    def _backpressure(self) -> None:
        running = [future for future, *_ in self._pending if not future.done()]
        if len(running) >= MAX_PENDING_CROPS:
            wait(running[: len(running) - MAX_PENDING_CROPS // 2])

    @property
    def pending(self) -> int:
        return len(self._pending)

    def commit(self, source: str) -> None:
        """PDF прочитан целиком: дождаться его кропов, дописать строки и отметить PDF
        отобранным. Если хоть один кроп не записался -- откат всего PDF и исключение."""
        wait([future for future, *_ in self._pending])
        failed = next((future.exception() for future, *_ in self._pending if future.exception()), None)
        if failed is not None:
            self.rollback()
            raise failed
        for _, _, dataset_line, meta_line in self._pending:
            self._meta.write(meta_line)
            self._dataset.write(dataset_line)
        self._pending = []
        self._meta.flush()
        self._dataset.flush()
        self._append(self.harvested_path, source)

    def rollback(self) -> None:
        """Отменить недочитанный PDF: удалить его кропы, вернуть нумерацию."""
        wait([future for future, *_ in self._pending])
        for _, absolute, _, _ in self._pending:
            absolute.unlink(missing_ok=True)
        self.count -= len(self._pending)
        self._pending = []

    def mark_failed(self, source: str) -> None:
        """PDF, который не читается: в failed_pdfs.txt, повторно не открывается."""
        self._append(self.failed_path, source)

    def _append(self, path: Path, source: str) -> None:
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(source + "\n")
        self.harvested.add(source)

    def close(self) -> None:
        """Закрыть; незавершённый PDF (обрыв посреди него) откатывается, а не дописывается."""
        if self._dataset.closed:
            return
        try:
            self.rollback()
        finally:
            self._pool.shutdown()
            self._dataset.close()
            self._meta.close()

    def __enter__(self) -> "DatasetWriter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
