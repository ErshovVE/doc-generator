"""
    python -m docgen.balance --config config.yaml
    python -m docgen.balance --config config.yaml --source out/recon --parallel 4 --seed 7
    python -m docgen.balance --config config.yaml --dry-run      # только расчёт до старта
    python -m docgen.balance --config config.yaml --source <папка PDF> --harvest-only  # ноль генерации

Секция `balancer:` в config.yaml, план -- docs/BALANCER.md. Нужен
LibreOffice (конвертация docx -> PDF) и репозиторий ocr_markup рядом
(balancer.ocr_markup_path / OCR_MARKUP_PATH); проще всего -- в Docker:
`docker compose run --rm balancer`.
"""
from __future__ import annotations

import argparse
import dataclasses
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from ..config import load_config
from .alphabet import load_alphabet
from .config import load_balancer_config, validate_balancer_config
from .extract import check_degrade_effects, load_pdf_extract
from .fonts import font_summary, probe_fonts, skip_sparse
from .run import (
    check_plan,
    generate,
    ingest_existing,
    load_start,
    log,
    make_run,
    restore_generated,
    write_report,
    write_state,
)
from .targets import build_targets
from .timing import append_run, fmt_duration, timing_report


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {value}")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--source", action="append", default=[],
                        help="already generated docx/PDF (file or folder) to take lines from first; repeatable")
    parser.add_argument("--n-lines", type=int, default=None, help="override balancer.n_lines")
    parser.add_argument("--out", type=Path, default=None, help="override balancer.output_dir")
    parser.add_argument("--parallel", type=_positive_int, default=1)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--append-crop-size", action="store_true",
                        help="override balancer.append_crop_size: write 'path<TAB>text<TAB>w<TAB>h' to dataset.tsv")
    parser.add_argument("--no-snapshot", action="store_true",
                        help="ignore snapshot.json: read all of meta.jsonl on start (it is rewritten after each batch)")
    parser.add_argument("--dry-run", action="store_true", help="only the pre-start check, generate nothing")
    parser.add_argument("--report-only", action="store_true",
                        help="recompute balance_state.json / balance_report.yaml for the lines already in output_dir "
                             "under the current targets; generate and harvest nothing")
    parser.add_argument("--plain", type=_positive_int, default=None, metavar="N",
                        help="простой режим: сгенерировать ровно N строк «как получится» -- без гейта "
                             "достижимости и квот (переопределяет balancer.n_lines); тот же код генерации")
    parser.add_argument("--harvest-only", action="store_true",
                        help="режим HARVEST: принять строки из существующих источников (--source), НОЛЬ генерации; "
                             "пропускает проверку плана и generate(), итог пишется в balance_report как обычно")
    args = parser.parse_args(argv)

    cfg = load_balancer_config(args.config)
    overrides = {"sources": cfg.sources + args.source}
    if args.n_lines is not None:
        overrides["n_lines"] = args.n_lines
    if args.plain is not None:
        overrides["n_lines"] = args.plain
    if args.out is not None:
        overrides["output_dir"] = str(args.out)
    if args.append_crop_size:
        overrides["append_crop_size"] = True
    cfg = dataclasses.replace(cfg, **overrides)
    validate_balancer_config(cfg)  # --n-lines 0 и т.п. -- та же проверка, что у config.yaml
    alphabet = load_alphabet(cfg.alphabet.file).chars
    fonts = skip_sparse(probe_fonts(cfg.fonts, alphabet), cfg)
    for info in fonts.values():
        log("font " + font_summary(info, alphabet))
    usable = [family for family, info in fonts.items() if info.usable]
    if not usable:
        log("ABORT - none of balancer.fonts is usable")
        return 2
    fonts = {family: fonts[family] for family in usable}
    cfg = dataclasses.replace(cfg, fonts=usable)
    targets = build_targets(cfg)

    reference = load_start(cfg, targets)
    if args.plain is not None:
        log(f"plain mode: ровно {args.plain} строк, без гейта достижимости и квот")
    elif args.harvest_only:
        log("harvest-only: строки существующих источников, проверка плана и генерация пропускаются")
    elif not check_plan(cfg, targets, reference, fonts):
        return 2
    if args.dry_run:
        return 0

    pdf_extract = None if args.report_only else load_pdf_extract(cfg.ocr_markup_path)
    degrade_errors = [] if args.report_only else check_degrade_effects(cfg.degrade)
    if degrade_errors:
        log("ABORT - " + "; ".join(degrade_errors))
        return 2
    run = make_run(cfg, load_config(args.config), targets, reference, pdf_extract, args.parallel, args.seed,
                   use_snapshot=not args.no_snapshot, fonts=fonts, plain=args.plain is not None,
                   harvest_only=args.harvest_only)
    started, clock = datetime.now(tz=UTC), time.monotonic()
    lines_before = 0
    try:
        restore_generated(run)
        lines_before = run.selector.generated.n_lines
        if not args.report_only and not run.selector.done:
            ingest_existing(run)
            if not args.harvest_only:
                generate(run)
    finally:
        try:
            run.writer.close()  # незавершённый PDF откатывается до записи состояния
        finally:
            if run.pool is not None:
                run.pool.shutdown(wait=False, cancel_futures=True)
            total = write_state(run)
    elapsed = time.monotonic() - clock
    added = run.selector.generated.n_lines - lines_before
    log(f"done: {run.selector.generated.n_lines}/{cfg.n_lines} lines in {run.out_dir / 'dataset.tsv'} "
        f"(+{added} in {fmt_duration(elapsed)}); unique texts {run.writer.unique.unique}/{run.writer.unique.lines} "
        f"({run.writer.unique.share:.1%})")
    timing = timing_report(run.out_dir, None if args.report_only else elapsed, 0 if args.report_only else added)
    balanced = write_report(run, total, timing)
    append_run(run.out_dir, started, elapsed, lines_before, run.selector.generated.n_lines,
               "report-only" if args.report_only else ("harvest-only" if args.harvest_only else "generate"))
    if args.harvest_only and not args.report_only:
        log(f"harvest-only: готово, {run.selector.generated.n_lines} строк из источников "
            f"(гейт баланса не проверялся) -- см. {run.out_dir / 'balance_report.yaml'}")
        return 0
    log("BALANCED" if balanced else "not balanced yet -- see balance_report.yaml / balance_report.html")
    return 0 if balanced else 1


if __name__ == "__main__":
    sys.exit(main())
