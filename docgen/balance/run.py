"""
Цикл балансировщика: расчёт до старта -> отбор строк из уже готовых
документов -> пакеты фазы 1 (обычные документы) -> итоговый отчёт.

Всё, что уже есть в output_dir (принятые строки, docx/PDF прошлых пакетов),
и всё из balancer.sources -- стартовая точка, а не мусор: счётчики
восстанавливаются, неотобранные PDF отбираются, docx без PDF конвертируются,
и только потом генерируется новое.
"""
from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import List, Optional, Tuple

import yaml

from ..config import AppConfig
from ..convert import find_soffice
from .config import BalancerConfig
from .extract import pdf_candidates
from .feasibility import feasibility_mask
from .output import DatasetWriter, meta_features
from .planner import NUMBERS_PER_LINE, generation_shares, plan_joint, required_lines
from .reference import load_reference
from .selector import Selector
from .sources import batch_dir, discover, ensure_pdfs, generate_batch, next_batch, phase1_app_config
from .state import BalanceState, evaluate
from .targets import Targets

INGEST_BATCH = -1  # строки из уже готовых документов


@dataclass
class Run:
    cfg: BalancerConfig
    app: AppConfig
    targets: Targets
    reference: BalanceState
    selector: Selector
    writer: DatasetWriter
    pdf_extract: ModuleType
    soffice: Optional[str]
    parallel: int
    seed: Optional[int]
    rng: random.Random
    rejected: Counter = field(default_factory=Counter)

    @property
    def out_dir(self) -> Path:
        return Path(self.cfg.output_dir)


def log(message: str) -> None:
    print(f"balancer: {message}", flush=True)


def source_id(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


def check_plan(cfg: BalancerConfig, targets: Targets, reference: BalanceState) -> bool:
    """Пишет в лог расчёт до старта; False -- генерировать нельзя."""
    requirement = required_lines(reference, targets, cfg.tolerance_pp)
    mask = feasibility_mask(targets, cfg.max_page)
    plan = plan_joint(generation_shares(reference, targets, cfg.n_lines), targets, mask)
    log(f"target tolerance {cfg.tolerance_pp} pp (hard limit {cfg.hard_limit_pp} pp), page up to {cfg.max_page} landscape")
    log(f"feasibility: masked {int((~mask).sum())} of {mask.size} font x style x size x length cells, "
        f"joint plan error {plan.max_error_pp:.3f} pp")
    if plan.unreachable or plan.max_error_pp > cfg.tolerance_pp:
        log(f"ABORT - target unreachable on {cfg.max_page}: {', '.join(plan.unreachable) or 'IPF did not converge'}")
        return False
    where = f" (bottleneck: {requirement.bottleneck})" if requirement.bottleneck else ""
    log(f"requested n_lines={cfg.n_lines}, required >= {requirement.n_min}{where}")
    if cfg.n_lines < requirement.n_min:
        log("ABORT - requested n_lines below required")
        return False
    return True


def harvest(run: Run, pdfs: List[Path], phase: int, batch: int) -> Tuple[int, int]:
    """Отбор строк из PDF, ещё не прошедших отбор. (извлечено, принято)."""
    extracted = accepted = 0
    for pdf in pdfs:
        source = source_id(pdf)
        if source in run.writer.harvested:
            continue
        for candidate in pdf_candidates(pdf, run.pdf_extract, run.cfg.fonts, run.rng, run.rejected):
            extracted += 1
            if run.selector.offer(run.targets.locate(candidate.features)):
                run.writer.add(candidate, phase, batch, source)
                accepted += 1
        run.writer.mark_harvested(source)
        if run.selector.done:
            break
    return extracted, accepted


def write_state(run: Run) -> BalanceState:
    total = run.reference.combined(run.selector.generated)
    total.write(run.out_dir / "balance_state.json", run.targets)
    return total


def write_report(run: Run, total: BalanceState) -> bool:
    reports = evaluate(total, run.targets, run.cfg.tolerance_pp, run.cfg.hard_limit_pp)
    data = {
        "n_lines_generated": run.selector.generated.n_lines,
        "n_lines_total": total.n_lines,
        "rejections": dict(run.selector.rejections + run.rejected),
        "axes": {
            r.axis: {
                "status": r.status, "max_dev_pp": round(r.max_dev_pp, 3), "tv": round(r.tv, 4), "note": r.note,
                "bins": {label: {"target": round(t, 4), "actual": round(a, 4)} for label, t, a in r.rows},
            }
            for r in reports
        },
    }
    with open(run.out_dir / "balance_report.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    for r in reports:
        note = f" -- {r.note}" if r.note else ""
        log(f"  {r.axis:14s} {r.status:5s} max dev {r.max_dev_pp:5.2f} pp, TV {r.tv:.3f}{note}")
    return all(r.status in ("ok", "empty") for r in reports if r.axis != "underline")


def ingest_existing(run: Run) -> None:
    """Уже готовые документы: balancer.sources и прошлые пакеты."""
    paths = [Path(p) for p in run.cfg.sources] + [run.out_dir / "batches"]
    docs = discover(paths)
    if not docs:
        return
    pdfs, errors = ensure_pdfs(docs, run.out_dir / "sources_pdf", run.soffice, run.parallel)
    for error in errors:
        log(f"WARNING: {error}")
    extracted, accepted = harvest(run, pdfs, phase=1, batch=INGEST_BATCH)
    log(f"existing documents: {len(docs)} ({len(pdfs)} PDF), extracted {extracted} new lines, accepted {accepted}; "
        f"total accepted {run.selector.generated.n_lines}/{run.cfg.n_lines}")


def phase1_loop(run: Run) -> None:
    while not run.selector.done:
        if not run.soffice:
            log("STOP - LibreOffice (soffice) not found: run inside the Docker image (docs/BALANCER_PLAN.md)")
            return
        batch = next_batch(run.out_dir)
        folder = batch_dir(run.out_dir, batch)
        seed = None if run.seed is None else run.seed + batch * 1000
        docx = generate_batch(phase1_app_config(run.app, run.cfg, seed), folder / "docx", batch, run.parallel)
        pdfs, errors = ensure_pdfs(discover(docx), folder / "pdf", run.soffice, run.parallel)
        for error in errors:
            log(f"WARNING: {error}")
        extracted, accepted = harvest(run, pdfs, phase=1, batch=batch)
        write_state(run)
        rate = accepted / extracted if extracted else 0.0
        log(f"batch {batch:04d}: {len(docx)} docs, extracted {extracted}, accepted {accepted} "
            f"(yield {rate:.1%}); total {run.selector.generated.n_lines}/{run.cfg.n_lines}")
        if rate < run.cfg.phase_switch_yield and not run.selector.done:
            log(f"yield below {run.cfg.phase_switch_yield:.0%} -> phase 2 (targeted line pages) is next; "
                "it is not implemented yet -- stopping, a rerun continues from here")
            return


def restore_generated(run: Run) -> None:
    for record in run.writer.meta_records():
        run.selector.restore(run.targets.locate(meta_features(record)))
    if run.selector.generated.n_lines:
        log(f"continuing: {run.selector.generated.n_lines} lines already accepted in {run.out_dir}")


def load_start(cfg: BalancerConfig, targets: Targets) -> BalanceState:
    if not cfg.reference:
        return BalanceState.empty(targets)
    reference = load_reference(Path(cfg.reference), targets)
    known = [name for name in targets.axes if reference.known(name)]
    log(f"reference={cfg.reference} (N0={reference.n_lines} lines; known axes: {', '.join(known)})")
    return reference


def make_run(cfg: BalancerConfig, app: AppConfig, targets: Targets, reference: BalanceState,
             pdf_extract: ModuleType, parallel: int, seed: Optional[int]) -> Run:
    writer = DatasetWriter(Path(cfg.output_dir))
    selector = Selector(targets, reference, cfg.n_lines, NUMBERS_PER_LINE)
    return Run(cfg, app, targets, reference, selector, writer, pdf_extract, find_soffice(), parallel, seed,
               random.Random(seed))
