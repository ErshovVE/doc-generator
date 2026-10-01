"""
Снапшот прогона -- чтобы перезапуск не перечитывал весь датасет.

Без снапшота при каждом запуске все принятые строки читаются из meta.jsonl,
для каждой заново считаются признаки и бины (на 20 тыс. строк -- секунды, на
2 млн -- минуты). Снапшот `snapshot.json` пишется после каждого пакета и хранит:
счётчики принятых строк по осям и символам, строки по бинам длины с разбивкой по
фазам (график в отчёте), число строк и размеры dataset.tsv / meta.jsonl на этот
момент. При запуске восстанавливается снапшот, а из meta.jsonl дочитывается
только хвост после сохранённого размера -- то, что дописано после снапшота.

Снапшот не используется (и прогон идёт полным чтением, после чего пишется
заново), если: изменились бины осей (другая цель), файлы короче сохранённого
или их содержимое перед сохранённым размером не совпадает (датасет правили
руками), версия формата другая или `--no-snapshot`.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .state import BalanceState, write_atomic
from .targets import Targets

SNAPSHOT_FILE = "snapshot.json"
SNAPSHOT_VERSION = 1
_TAIL_BYTES = 256  # сколько байт перед сохранённым размером сверять


@dataclass
class Checkpoint:
    lines: int = 0
    dataset_bytes: int = 0
    meta_bytes: int = 0
    dataset_tail: str = ""  # sha1 последних байт dataset.tsv до сохранённого размера
    meta_tail: str = ""
    state: Optional[BalanceState] = None  # принятые строки (без входного датасета)
    length_by_phase: Dict[str, List[int]] = field(default_factory=dict)


def targets_signature(targets: Targets) -> str:
    """Бины осей: снапшот привязан к ним, при другой цели счётчики -- про другие бины."""
    data = {name: list(axis.bins) for name, axis in targets.axes.items()}
    return hashlib.sha1(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def tail_hash(path: Path, size: int) -> str:
    """sha1 последних _TAIL_BYTES байт файла до позиции size."""
    if size <= 0:
        return ""
    with open(path, "rb") as f:
        start = max(0, size - _TAIL_BYTES)
        f.seek(start)
        return hashlib.sha1(f.read(size - start)).hexdigest()


def load_checkpoint(out_dir: Path, targets: Targets) -> Optional[Checkpoint]:
    """Снапшот, если он годится для этих файлов и этой цели; иначе None."""
    path = out_dir / SNAPSHOT_FILE
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != SNAPSHOT_VERSION or data.get("targets") != targets_signature(targets):
            return None
        dataset, meta = out_dir / "dataset.tsv", out_dir / "meta.jsonl"
        for file, size, tail in ((dataset, data["dataset_bytes"], data["dataset_tail"]),
                                 (meta, data["meta_bytes"], data["meta_tail"])):
            if size and (not file.exists() or file.stat().st_size < size or tail_hash(file, size) != tail):
                return None
        state = BalanceState(
            counts={name: list(counts) for name, counts in data["counts"].items()},
            n_lines=data["lines"], chars=dict(data["chars"]),
        )
        if set(state.counts) != set(targets.axes):
            return None
        return Checkpoint(
            lines=data["lines"], dataset_bytes=data["dataset_bytes"], meta_bytes=data["meta_bytes"],
            dataset_tail=data["dataset_tail"], meta_tail=data["meta_tail"], state=state,
            length_by_phase={phase: list(counts) for phase, counts in data["length_by_phase"].items()},
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None  # битый снапшот -- как будто его нет


def save_checkpoint(out_dir: Path, targets: Targets, checkpoint: Checkpoint) -> None:
    state = checkpoint.state
    data = {
        "version": SNAPSHOT_VERSION, "targets": targets_signature(targets),
        "lines": checkpoint.lines, "dataset_bytes": checkpoint.dataset_bytes, "meta_bytes": checkpoint.meta_bytes,
        "dataset_tail": checkpoint.dataset_tail, "meta_tail": checkpoint.meta_tail,
        "counts": state.counts, "chars": state.chars, "length_by_phase": checkpoint.length_by_phase,
    }
    write_atomic(out_dir / SNAPSHOT_FILE, json.dumps(data, ensure_ascii=False))
