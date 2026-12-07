from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from docgen.balance.timing import (
    Progress,
    Stopwatch,
    append_run,
    fmt_duration,
    timing_report,
)


def test_fmt_duration():
    assert fmt_duration(5) == "5 с"
    assert fmt_duration(125) == "2 мин 05 с"
    assert fmt_duration(3 * 3600 + 7 * 60) == "3 ч 07 мин"


def test_stopwatch_sums_repeated_stages():
    watch = Stopwatch()
    for _ in range(2):
        with watch.stage("harvest"):
            pass

    assert set(watch.seconds) == {"harvest"} and watch.seconds["harvest"] >= 0
    assert "harvest" in watch.summary()


def test_progress_line_has_share_rate_and_eta(monkeypatch):
    clock = iter([100.0, 160.0])  # старт, затем +60 с
    monkeypatch.setattr("docgen.balance.timing.time.monotonic", lambda: next(clock))
    progress = Progress(target=1000, start_lines=100)

    line = progress.line(400)  # +300 строк за минуту

    assert "total 400/1000 (40%)" in line and "300 lines/min" in line and "осталось ~2 мин 00 с" in line


def test_timing_report_sums_generate_runs_and_batch_stages(tmp_path: Path):
    append_run(tmp_path, datetime.now(tz=timezone.utc), 120.0, 0, 3000, "generate")
    append_run(tmp_path, datetime.now(tz=timezone.utc), 5.0, 3000, 3000, "report-only")
    (tmp_path / "batches" / "0000").mkdir(parents=True)
    (tmp_path / "batches" / "0000" / "summary.json").write_text(json.dumps(
        {"phase": 2, "extracted": 10, "accepted": 9, "seconds": {"generate": 1.0, "convert": 3.0, "harvest": 50.0}}))

    report = timing_report(tmp_path, current_seconds=60.0, current_added=1000)

    assert report["runs"] == 2  # report-only не считается
    assert report["seconds"] == 180.0 and report["lines_added"] == 4000
    assert report["lines_per_minute"] == round(4000 / 3, 1)
    assert report["stage_seconds"] == {"generate": 1.0, "convert": 3.0, "harvest": 50.0}
