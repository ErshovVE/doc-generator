"""
Время и прогресс балансировщика.

- Stopwatch -- замер этапов пакета (генерация, PDF, отбор);
- progress_line -- «всего X/N, скорость, осталось ~»: по скорости этого запуска;
- runs.jsonl -- журнал запусков (начало, конец, длительность, строк было/стало),
  по нему и по batches/*/summary.json отчёт считает суммарное время.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

RUNS_LOG = "runs.jsonl"
STAGES = ("generate", "convert", "harvest")


def fmt_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} ч {minutes:02d} мин"
    return f"{minutes} мин {secs:02d} с" if minutes else f"{secs} с"


@dataclass
class Stopwatch:
    """Секунды по этапам: with watch.stage("harvest"): ..."""

    seconds: Dict[str, float] = field(default_factory=dict)

    def stage(self, name: str) -> "_Stage":
        return _Stage(self, name)

    def summary(self) -> str:
        return ", ".join(f"{name} {fmt_duration(sec)}" for name, sec in self.seconds.items())


class _Stage:
    def __init__(self, watch: Stopwatch, name: str):
        self.watch, self.name = watch, name

    def __enter__(self) -> None:
        self.start = time.monotonic()

    def __exit__(self, *exc) -> None:
        self.watch.seconds[self.name] = self.watch.seconds.get(self.name, 0.0) + time.monotonic() - self.start


@dataclass
class Progress:
    """Скорость и оставшееся время по строкам, принятым в этом запуске."""

    target: int
    start_lines: int
    started: float = field(default_factory=lambda: time.monotonic())

    def line(self, total: int) -> str:
        elapsed = time.monotonic() - self.started
        done = total - self.start_lines
        rate = done / elapsed * 60 if elapsed > 0 else 0.0
        eta = f", осталось ~{fmt_duration((self.target - total) / rate * 60)}" if rate > 0 and total < self.target else ""
        return (f"total {total}/{self.target} ({total / self.target:.0%}), {rate:.0f} lines/min, "
                f"elapsed {fmt_duration(elapsed)}{eta}")


def append_run(out_dir: Path, started: datetime, seconds: float, lines_before: int, lines_after: int,
               mode: str) -> None:
    record = {
        "started": started.isoformat(timespec="seconds"), "finished": datetime.now().isoformat(timespec="seconds"),
        "seconds": round(seconds, 1), "lines_before": lines_before, "lines_after": lines_after, "mode": mode,
    }
    with open(out_dir / RUNS_LOG, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(record) + "\n")


def _read_jsonl(path: Path) -> List[dict]:
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            continue  # оборванная последняя запись журнала
    return records


def timing_report(out_dir: Path, current_seconds: Optional[float] = None, current_added: int = 0) -> dict:
    """Суммарное время генерирующих запусков (включая текущий) и этапов пакетов."""
    runs = [r for r in _read_jsonl(out_dir / RUNS_LOG) if r.get("mode") == "generate"]
    seconds = sum(r["seconds"] for r in runs) + (current_seconds or 0.0)
    added = sum(r["lines_after"] - r["lines_before"] for r in runs) + current_added
    stages = {name: 0.0 for name in STAGES}
    for summary in sorted((out_dir / "batches").glob("*/summary.json")):
        try:
            seconds_by_stage = json.loads(summary.read_text(encoding="utf-8")).get("seconds", {})
        except ValueError:
            continue  # битая сводка не должна ронять отчёт
        for name, sec in seconds_by_stage.items():
            stages[name] = stages.get(name, 0.0) + sec
    return {
        "runs": len(runs) + (1 if current_seconds is not None else 0),
        "seconds": round(seconds, 1),
        "duration": fmt_duration(seconds),
        "lines_added": added,
        "lines_per_minute": round(added / seconds * 60, 1) if seconds else None,
        "stage_seconds": {k: round(v, 1) for k, v in stages.items()},
    }
