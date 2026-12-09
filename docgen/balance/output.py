"""
Выход балансировщика: `dataset.tsv` (`path\\ttext`, как good.txt в
ocr_markup; с append_crop_size -- `path\\ttext\\tw\\th`, ширина и высота кропа
в пикселях), кропы `crops/N/image_XXXXX.webp` (та же схема путей),
`meta.jsonl` -- признаки каждой принятой строки, `harvested.txt` -- PDF,
которые уже прошли отбор.

Повторный запуск продолжает с того, что уже есть: счётчики принятых строк
восстанавливаются по meta.jsonl, уже отобранные PDF повторно не читаются.
Ничего из накопленного не удаляется.

Быстрый перезапуск: с снапшотом (checkpoint.py) writer читает только хвост
файлов после сохранённых размеров, а не весь датасет; без него -- полностью.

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
import re
from collections.abc import Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Self

import numpy as np
from PIL import Image

from .checkpoint import Checkpoint, tail_hash
from .extract import Candidate
from .features import LineFeatures, text_features
from .unique import UniqueTexts

CROPS_PER_FOLDER = 10000  # как в ocr_markup/backend/config.py
MAX_PENDING_CROPS = 256  # кропов в очереди на сжатие: дальше add() ждёт, память не растёт
CROP_FILENAME_DIGITS = len(str(CROPS_PER_FOLDER))
# WebP без потерь: пиксели одинаковы при любом quality, это лишь усилие
# сжатия. 20 -- в 1.7 раза быстрее 50 при файле на 7 % больше (замер на 300 кропах:
# 5.1 против 8.8 мс, 11.5 против 10.7 КБ); дальше (усилие 0, method=0) файл растёт на
# 45 % -- на хранение датасета такой цены не берём.
WEBP_EFFORT = 20


def save_crop(crop: np.ndarray, path: Path, effort: int = WEBP_EFFORT) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # lossy по умолчанию мылит мелкие буквы -- только lossless
    Image.fromarray(np.ascontiguousarray(crop)).save(path, "WEBP", lossless=True, quality=effort)


def crop_path(index: int) -> str:
    return f"crops/{index // CROPS_PER_FOLDER}/image_{index:0{CROP_FILENAME_DIGITS}d}.webp"


def _iter_lines(path: Path, offset: int = 0) -> Iterator[str]:
    """Непустые строки файла начиная с байта offset (граница строки), потоком:
    meta.jsonl на миллионы строк в память целиком не читается."""
    if not path.exists():
        return
    with open(path, "rb") as f:
        f.seek(offset)
        for raw in f:  # делится только по \n: текст строки может содержать другие разделители Юникода
            # \r -- конец строки Windows (файл дописан не нами): в метках его не бывает (extract._CONTROL)
            line = raw.decode("utf-8").rstrip("\r\n")
            if line.strip():
                yield line


def _read_lines(path: Path, offset: int = 0) -> list[str]:
    return list(_iter_lines(path, offset))


def _count_lines(path: Path, offset: int = 0) -> int:
    return sum(1 for _ in _iter_lines(path, offset))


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


# Необязательный хвост строки датасета "\t{w}\t{h}" -- размер кропа в пикселях
# (append_crop_size; тот же формат, что у ocr_markup).
_CROP_SIZE_SUFFIX = re.compile(r"^(.*)\t(\d+)\t(\d+)$", re.DOTALL)


def split_crop_size(rest: str) -> tuple[str, tuple[int, int] | None]:
    """Текст строки датасета без хвоста "\\t{w}\\t{h}" и сам размер (или None)."""
    match = _CROP_SIZE_SUFFIX.match(rest)
    if not match:
        return rest, None
    return match.group(1), (int(match.group(2)), int(match.group(3)))


def dataset_line(path: str, text: str, size: tuple[int, int] | None) -> str:
    """Строка dataset.tsv с переводом строки; size=(w, h) -- с размером кропа."""
    if size is None:
        return f"{path}\t{text}\n"
    return f"{path}\t{text}\t{size[0]}\t{size[1]}\n"


def _split_dataset_line(line: str) -> tuple[str, str]:
    """(путь, текст); оборванная строка без таба -- путь без текста; хвост с размером кропа отбрасывается."""
    path, _, rest = line.partition("\t")
    return path, split_crop_size(rest)[0]


def meta_features(record: dict, allowed: Iterable[str] | None = None) -> LineFeatures:
    """Признаки строки прошлого запуска: текстовые пересчитываются из самого
    текста (так у старых строк появляются и оси, добавленные позже, --
    например знаки препинания), оформление -- из записи. allowed -- языки прогона
    для контекстной детекции языка (base_languages по ключам balancer.lang)."""
    return dataclasses.replace(
        text_features(record["text"], allowed), font=record.get("font"), size=record.get("size"),
        style=record.get("style"),
    )


def _text_only_record(path: str, text: str, allowed: Iterable[str] | None = None) -> dict:
    f = text_features(text, allowed)
    return {
        "path": path, "text": text, "font": None, "pdf_font": None, "size": None, "style": None,
        "length": f.length, "lang": f.lang, "number_digits": list(f.number_digits),
        "phase": None, "batch": None, "source": None, "page": None, "restored": True,
    }


class DatasetWriter:
    """Дописывает строки в датасет; повторное открытие продолжает нумерацию."""

    def __init__(self, out_dir: Path, workers: int = 0, checkpoint: Checkpoint | None = None,
                 length_bin: int = 10, append_crop_size: bool = False,
                 allowed: Iterable[str] | None = None):
        self.out_dir = out_dir
        self.append_crop_size = append_crop_size
        # Языки прогона для восстановленных из датасета строк без meta (_reconcile,
        # meta_records): контекстная детекция языка тем же правилам, что у прогона.
        self.allowed = allowed
        self.dataset_path = out_dir / "dataset.tsv"
        self.meta_path = out_dir / "meta.jsonl"
        self.harvested_path = out_dir / "harvested.txt"
        self.failed_path = out_dir / "failed_pdfs.txt"
        out_dir.mkdir(parents=True, exist_ok=True)
        for path in (self.dataset_path, self.meta_path, self.harvested_path, self.failed_path):
            _heal_tail(path)
        self._check_format()
        # с годным снапшотом всё до сохранённых размеров уже учтено и сверено
        self.checkpoint = checkpoint
        self._base_dataset = checkpoint.dataset_bytes if checkpoint else 0
        self._base_meta = checkpoint.meta_bytes if checkpoint else 0
        self._reconcile()
        self.unique = UniqueTexts(length_bin)
        self.count = 0
        for line in _iter_lines(self.dataset_path):  # один проход: число строк и уникальные тексты
            self.unique.add(_split_dataset_line(line)[1])
            self.count += 1
        # сбойные PDF (битые, не читаются) тоже не перечитываются -- см. failed_pdfs.txt
        self.harvested: set[str] = set(_read_lines(self.harvested_path)) | set(_read_lines(self.failed_path))
        self._pending: list[tuple[Future, Path, str, str]] = []  # (кроп, файл, строка tsv, строка meta)
        self._dataset = open(self.dataset_path, "a", encoding="utf-8", newline="\n")  # noqa: SIM115
        self._meta = open(self.meta_path, "a", encoding="utf-8", newline="\n")  # noqa: SIM115
        self._pool = ThreadPoolExecutor(max_workers=workers or os.cpu_count() or 4)

    def _check_format(self) -> None:
        """Один датасет -- один формат строк: дописывать строки с размером кропа к
        датасету без него (и наоборот) нельзя -- загрузчик PaddleOCR ждёт одинаковые колонки."""
        first = next(_iter_lines(self.dataset_path), None)
        if first is None:
            return
        has_size = split_crop_size(first.partition("\t")[2])[1] is not None
        if has_size != self.append_crop_size:
            raise ValueError(
                f"{self.dataset_path} was written {'with' if has_size else 'without'} crop sizes, "
                f"but balancer.append_crop_size is {str(self.append_crop_size).lower()}: "
                "use the same setting or another output_dir"
            )

    def _meta_size(self, record: dict) -> tuple[int, int] | None:
        """Размер кропа строки для dataset.tsv: из meta, а у старых записей -- из файла кропа."""
        if not self.append_crop_size:
            return None
        if record.get("width") and record.get("height"):
            return int(record["width"]), int(record["height"])
        with Image.open(self.out_dir / record["path"]) as image:
            return image.size

    def _reconcile(self) -> None:
        """Прерванная запись могла оставить строку только в одном из двух
        файлов -- дописываем недостающую сторону, ничего не выбрасывая. Для
        строки без meta признаки PDF неизвестны -- берутся только из текста."""
        n_dataset = _count_lines(self.dataset_path, self._base_dataset)
        n_meta = _count_lines(self.meta_path, self._base_meta)
        if n_dataset > n_meta:
            with open(self.meta_path, "a", encoding="utf-8", newline="\n") as f:
                f.writelines(json.dumps(_text_only_record(*_split_dataset_line(line), self.allowed), ensure_ascii=False)
                             + "\n" for line in _read_lines(self.dataset_path, self._base_dataset)[n_meta:])
        elif n_meta > n_dataset:
            with open(self.dataset_path, "a", encoding="utf-8", newline="\n") as f:
                for line in _read_lines(self.meta_path, self._base_meta)[n_dataset:]:
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue  # оборванная запись meta без пары в dataset -- ей нечего дописать
                    f.write(dataset_line(record["path"], record["text"], self._meta_size(record)))

    def meta_records(self, tail_only: bool = False) -> Iterator[dict]:
        """Записи meta.jsonl; оборванная (не JSON) -- по строке dataset.tsv с тем же номером.
        tail_only -- только записи после снапшота (остальное уже в его счётчиках)."""
        dataset = _iter_lines(self.dataset_path, self._base_dataset if tail_only else 0)
        for line in _iter_lines(self.meta_path, self._base_meta if tail_only else 0):
            paired = next(dataset, None)
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                if paired is not None:
                    yield _text_only_record(*_split_dataset_line(paired), self.allowed)

    def position(self) -> tuple[int, int, int, str, str]:
        """(строк, байт dataset.tsv, байт meta.jsonl, хвосты) по записанному и сброшенному:
        строки PDF, который ещё читается, сюда не входят."""
        if not self._dataset.closed:  # в конце прогона writer уже закрыт: всё сброшено при закрытии
            self._dataset.flush()
            self._meta.flush()
        dataset_size, meta_size = self.dataset_path.stat().st_size, self.meta_path.stat().st_size
        return (self.count - len(self._pending), dataset_size, meta_size,
                tail_hash(self.dataset_path, dataset_size), tail_hash(self.meta_path, meta_size))

    def add(self, candidate: Candidate, phase: int, batch: int, source: str) -> str:
        """Ставит кроп на сжатие; строка попадёт в датасет при commit()."""
        self._backpressure()
        relative = crop_path(self.count)
        absolute = self.out_dir / relative
        # копия: срез держал бы в памяти всю отрисованную страницу, пока кроп ждёт сжатия
        future = self._pool.submit(save_crop, np.array(candidate.crop, copy=True), absolute)
        f = candidate.features
        height, width = candidate.crop.shape[:2]
        record = {
            "path": relative, "text": candidate.text, "font": f.font, "pdf_font": candidate.pdf_font,
            "size": f.size, "style": f.style, "length": f.length, "lang": f.lang,
            "number_digits": list(f.number_digits), "phase": phase, "batch": batch,
            "source": source, "page": candidate.page, "width": width, "height": height,
            "degraded": candidate.degraded,
        }
        size = (width, height) if self.append_crop_size else None
        self._pending.append((future, absolute, dataset_line(relative, candidate.text, size),
                              json.dumps(record, ensure_ascii=False) + "\n"))
        self.count += 1
        return relative

    def _backpressure(self) -> None:
        running = [future for future, *_ in self._pending if not future.done()]
        if len(running) >= MAX_PENDING_CROPS:
            wait(running[: len(running) - MAX_PENDING_CROPS // 2])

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
            self.unique.add(_split_dataset_line(dataset_line.rstrip("\n"))[1])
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

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
