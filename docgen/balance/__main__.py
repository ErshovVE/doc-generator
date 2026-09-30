"""
    python -m docgen.balance --config config.yaml
    python -m docgen.balance --config config.yaml --source out/recon --parallel 4 --seed 7
    python -m docgen.balance --config config.yaml --dry-run      # только расчёт до старта

Секция `balancer:` в config.yaml, план -- docs/BALANCER_PLAN.md. Нужен
LibreOffice (конвертация docx -> PDF) и репозиторий ocr_markup рядом
(balancer.ocr_markup_path / OCR_MARKUP_PATH); проще всего -- в Docker:
`docker compose run --rm balancer`.
"""
from __future__ import annotations

import argparse
import dataclasses
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from ..config import load_config
from .config import load_balancer_config
from .extract import load_pdf_extract
from .run import check_plan, generate, ingest_existing, load_start, log, make_run, restore_generated, write_report, write_state
from .targets import build_targets
from .timing import append_run, fmt_duration, timing_report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--source", action="append", default=[],
                        help="already generated docx/PDF (file or folder) to take lines from first; repeatable")
    parser.add_argument("--n-lines", type=int, default=None, help="override balancer.n_lines")
    parser.add_argument("--out", type=Path, default=None, help="override balancer.output_dir")
    parser.add_argument("--parallel", type=int, default=1)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true", help="only the pre-start check, generate nothing")
    parser.add_argument("--report-only", action="store_true",
                        help="recompute balance_state.json / balance_report.yaml for the lines already in output_dir "
                             "under the current targets; generate and harvest nothing")
    args = parser.parse_args(argv)

    cfg = load_balancer_config(args.config)
    overrides = {"sources": cfg.sources + args.source}
    if args.n_lines is not None:
        overrides["n_lines"] = args.n_lines
    if args.out is not None:
        overrides["output_dir"] = str(args.out)
    cfg = dataclasses.replace(cfg, **overrides)
    targets = build_targets(cfg)

    reference = load_start(cfg, targets)
    if not check_plan(cfg, targets, reference):
        return 2
    if args.dry_run:
        return 0

    pdf_extract = None if args.report_only else load_pdf_extract(cfg.ocr_markup_path)
    run = make_run(cfg, load_config(args.config), targets, reference, pdf_extract, args.parallel, args.seed)
    started, clock = datetime.now(), time.monotonic()
    lines_before = 0
    try:
        restore_generated(run)
        lines_before = run.selector.generated.n_lines
        if not args.report_only and not run.selector.done:
            ingest_existing(run)
            generate(run)
    finally:
        total = write_state(run)
        run.writer.close()
    elapsed = time.monotonic() - clock
    added = run.selector.generated.n_lines - lines_before
    log(f"done: {run.selector.generated.n_lines}/{cfg.n_lines} lines in {run.out_dir / 'dataset.tsv'} "
        f"(+{added} in {fmt_duration(elapsed)})")
    timing = timing_report(run.out_dir, None if args.report_only else elapsed, 0 if args.report_only else added)
    balanced = write_report(run, total, timing)
    append_run(run.out_dir, started, elapsed, lines_before, run.selector.generated.n_lines,
               "report-only" if args.report_only else "generate")
    log("BALANCED" if balanced else "not balanced yet -- see balance_report.yaml / balance_report.html")
    return 0 if balanced else 1


if __name__ == "__main__":
    sys.exit(main())
