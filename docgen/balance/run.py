"""
Цикл балансировщика: расчёт до старта -> отбор строк из уже готовых
документов -> пакеты фазы 1 (обычные документы) -> итоговый отчёт.

Всё, что уже есть в output_dir (принятые строки, docx/PDF прошлых пакетов),
и всё из balancer.sources -- стартовая точка, а не мусор: счётчики
восстанавливаются, неотобранные PDF отбираются, docx без PDF конвертируются,
и только потом генерируется новое.
"""
from __future__ import annotations

import json
import math
import random
import sys
from collections import Counter
from concurrent.futures import Executor
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

import numpy as np
import yaml

from ..config import AppConfig
from ..convert import find_soffice
from .alphabet import Alphabet, CharStats, load_alphabet
from .checkpoint import Checkpoint, load_checkpoint, save_checkpoint
from .config import BalancerConfig
from .extract import make_pool, ocr_markup_root, pdf_candidates, pdf_candidates_parallel
from .feasibility import feasibility_mask
from .features import base_languages
from .fonts import FontInfo, phase1_fonts, styles_of
from .html_report import write_html
from .line_pages import build_line_docs
from .line_plan import TextPolicy, plan_specs
from .line_text import FAKER_LANGUAGES, TextSource, make_text, no_word_source_error
from .output import DatasetWriter, meta_features
from .planner import JOINT_AXES, generation_shares, plan_joint, required_lines
from .reference import load_reference
from .selector import Selector
from .sources import (
    batch_dir,
    batch_sources,
    discover,
    ensure_pdfs,
    generate_batch,
    next_batch,
    phase1_app_config,
)
from .state import BalanceState, evaluate, write_atomic
from .targets import Targets
from .timing import Progress, Stopwatch, fmt_duration

INGEST_BATCH = -1  # строки из уже готовых документов
INGEST_PHASE = 0
# Сдвиг сида пакетов: иначе пакет 0 с --seed 42 повторял бы тексты документов,
# сгенерированных обычным docgen.generate с тем же сидом (например, разведки).
BATCH_SEED_OFFSET = 1_000_000
LINES_PER_PAGE = 32  # фаза 2: строк на лист A3 альбомный (297 мм по высоте) при среднем кегле цели
PHASE2_OVERSAMPLE = 1.15  # часть строк теряется (не собрался текст, подмена шрифта)
UNPLACEABLE_TAIL_SHARE = 0.001  # доля строк, которой разрешено остаться в клетках вне маски достижимости
CHAR_FLOOR_MARGIN = 1.25  # фаза 2 закрывает дефицит символов до пола с запасом: часть строк не пройдёт отбор
# В самом конце квоты почти заполнены и выход падает сам по себе -- поэтому
# стоп не по одному слабому пакету, а по нескольким подряд (или по пустому).
PHASE2_LOW_YIELD_BATCHES = 3
FONT_TEXT_ATTEMPTS = 5  # фаза 2: попыток собрать текст без символов, которых нет в шрифте строки


@dataclass
class Run:
    cfg: BalancerConfig
    app: AppConfig
    targets: Targets
    reference: BalanceState
    selector: Selector
    writer: DatasetWriter
    pdf_extract: ModuleType
    soffice: str | None
    parallel: int
    seed: int | None
    rng: random.Random
    rejected: Counter = field(default_factory=Counter)
    alphabet: Alphabet = field(default_factory=lambda: load_alphabet(None))
    progress: Progress | None = None
    # принятые строки по бинам длины с разбивкой по фазам ("0" готовые документы, "1", "2",
    # "restored" -- строки без признаков PDF) -- график длины в отчёте
    length_phase: dict[str, list[int]] = field(default_factory=dict)
    pool: Executor | None = None  # процессы разбора страниц PDF (--parallel > 1), создаются при первом PDF
    # начертания и символы шрифтов (fonts.probe_fonts); пусто -- все начертания и символы доступны
    fonts: dict[str, FontInfo] = field(default_factory=dict)
    # режим --plain: без маски достижимости и квот (Selector.accept_all), тот же код генерации
    plain: bool = False

    @property
    def phase1_fonts(self) -> list[str]:
        return phase1_fonts(self.fonts, self.alphabet.chars) if self.fonts else list(self.cfg.fonts)

    def mask(self):
        if self.plain:
            # plain-режим: все клетки достижимы -- шрифт x стиль x кегль x длина не гейтятся
            shape = tuple(len(self.targets.axes[axis].bins) for axis in JOINT_AXES)
            return np.ones(shape, dtype=bool)
        return feasibility_mask(self.targets, self.cfg.max_page, styles=styles_of(self.fonts) if self.fonts else None)

    @property
    def out_dir(self) -> Path:
        return Path(self.cfg.output_dir)


def log(message: str) -> None:
    """Печать в консоль; на консолях с не-UTF-8 кодовой страницей (cp1251, cp866)
    печатаемые символы заменяются вместо падения прогона -- тот же подход, что в
    style.summarize: не-ASCII не должна убивать прогон."""
    line = f"balancer: {message}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        print(line.encode(encoding, "replace").decode(encoding, "replace"), flush=True)


def source_id(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


def check_plan(cfg: BalancerConfig, targets: Targets, reference: BalanceState,
               fonts: dict[str, FontInfo] | None = None) -> bool:
    """Пишет в лог расчёт до старта; False -- генерировать нельзя."""
    requirement = required_lines(reference, targets, cfg.tolerance_pp)
    mask = feasibility_mask(targets, cfg.max_page, styles=styles_of(fonts) if fonts else None)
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


DEGRADE_PREFIX = "degrade_"  # счётчики порчи страниц (balancer.degrade) лежат в run.rejected, но это не отказы


def rejections(run: Run) -> dict:
    """Причины отказов: отбор по квотам и фильтры кандидатов, без счётчиков порчи страниц."""
    return {k: v for k, v in (run.selector.rejections + run.rejected).items() if not k.startswith(DEGRADE_PREFIX)}


def _candidates(run: Run, pdf: Path):
    """Кандидаты PDF по страницам: в процессах пула (--parallel > 1) или здесь же.
    Порядок и состав те же; отличаются только случайные поля кропа."""
    allowed = base_languages(run.cfg.lang)  # языки прогона для контекстной детекции языка строк
    if run.parallel > 1 and run.pdf_extract is not None:
        if run.pool is None:
            run.pool = make_pool(run.parallel, ocr_markup_root())
        yield from pdf_candidates_parallel(pdf, run.pool, run.cfg.fonts, run.rng.getrandbits(32), run.rejected,
                                           window=2 * run.parallel, degrade=run.cfg.degrade, allowed=allowed)
    else:
        yield from pdf_candidates(pdf, run.pdf_extract, run.cfg.fonts, run.rng, run.rejected, run.cfg.degrade,
                                  allowed=allowed)


def _harvest_pdf(run: Run, pdf: Path, phase: int, batch: int, source: str) -> tuple[int, int]:
    extracted = accepted = 0
    length_bins = len(run.targets.axes["length"].bins)
    allowed = set(run.alphabet.chars)
    for candidate in _candidates(run, pdf):
        extracted += 1
        if any(char not in allowed and not char.isspace() for char in candidate.text):
            run.rejected["out_of_alphabet"] += 1  # символ вне словаря модели: такую строку модель прочесть не должна
            continue
        info = run.fonts.get(candidate.features.font)
        if info is not None and info.missing(candidate.text):
            run.rejected["font_lacks_chars"] += 1  # символ нарисован подменным шрифтом, а не шрифтом строки
            continue
        located = run.targets.locate(candidate.features)
        if run.selector.offer(located):
            run.writer.add(candidate, phase, batch, source)
            count_chars(run.selector.generated, candidate.text)
            add_length(run.length_phase, str(phase), located["length"], length_bins)
            accepted += 1
    return extracted, accepted


def add_length(by_phase: dict[str, list[int]], phase: str, indices: list[int], n_bins: int) -> None:
    if indices and indices[0] >= 0:
        by_phase.setdefault(phase, [0] * n_bins)[indices[0]] += 1


def _undo_pdf(run: Run, snapshot: BalanceState, length_phase: dict[str, list[int]]) -> None:
    """Откат недочитанного PDF: кропы удаляются, счётчики отбора -- как до него."""
    run.writer.rollback()
    run.selector.generated = snapshot
    run.length_phase = length_phase


def harvest(run: Run, pdfs: list[Path], phase: int, batch: int) -> tuple[int, int]:
    """Отбор строк из PDF, ещё не прошедших отбор. (извлечено, принято).
    После каждого PDF -- строка прогресса: сколько принято, скорость, сколько осталось."""
    todo = [pdf for pdf in pdfs if source_id(pdf) not in run.writer.harvested]
    extracted = accepted = 0
    for k, pdf in enumerate(todo, start=1):
        source = source_id(pdf)
        snapshot = run.selector.generated.copy()
        length_snapshot = {phase: list(counts) for phase, counts in run.length_phase.items()}
        try:
            pdf_extracted, pdf_accepted = _harvest_pdf(run, pdf, phase, batch, source)
            run.writer.commit(source)
        except Exception as exc:  # noqa: BLE001 -- битый PDF / ошибка извлечения, пропускаем его, прогон идёт дальше
            _undo_pdf(run, snapshot, length_snapshot)
            run.writer.mark_failed(source)
            run.rejected["bad_pdf"] += 1
            log(f"WARNING: {pdf.name} skipped ({type(exc).__name__}: {exc}); listed in failed_pdfs.txt")
            continue
        except BaseException:  # Ctrl-C / остановка контейнера: PDF не засчитан, при перезапуске -- заново
            _undo_pdf(run, snapshot, length_snapshot)
            raise
        extracted += pdf_extracted
        accepted += pdf_accepted
        if run.progress:
            log(f"  pdf {k}/{len(todo)} {pdf.name}: +{pdf_accepted} of {pdf_extracted} | "
                + run.progress.line(run.selector.generated.n_lines))
        if run.selector.done:
            break
    reasons = rejections(run)
    if reasons:
        top = sorted(reasons.items(), key=lambda kv: -kv[1])[:5]
        log("harvest rejections so far: " + ", ".join(f"{reason} x{n}" for reason, n in top))
    return extracted, accepted


def write_state(run: Run) -> BalanceState:
    total = run.reference.combined(run.selector.generated)
    total.write(run.out_dir / "balance_state.json", run.targets)
    lines, dataset_bytes, meta_bytes, dataset_tail, meta_tail = run.writer.position()
    if lines == run.selector.generated.n_lines:  # иначе файлы и счётчики разошлись -- снапшот не пишем
        save_checkpoint(run.out_dir, run.targets, Checkpoint(
            lines, dataset_bytes, meta_bytes, dataset_tail, meta_tail, run.selector.generated.copy(),
            {phase: list(counts) for phase, counts in run.length_phase.items()},
        ))
    return total


def count_chars(state: BalanceState, text: str) -> None:
    for char in text:
        if not char.isspace():
            state.chars[char] = state.chars.get(char, 0) + 1


def char_report(run: Run, total: BalanceState) -> tuple[dict, bool]:
    coverage = CharStats(total.chars).coverage(run.alphabet, run.cfg.alphabet.char_floor)
    for cov in coverage:
        low = " ".join(f"{c}:{n}" for c, n in cov.below)
        status = "ok" if cov.ok else "fail"
        log(f"  chars {cov.group:9s} {status:5s} floor {cov.floor:.0f}"
            + (f"; missing: {cov.missing}" if cov.missing else "") + (f"; below floor: {low}" if low else ""))
    data = {
        cov.group: {"status": "ok" if cov.ok else "fail", "floor": round(cov.floor, 1), "total": cov.total,
                    "missing": cov.missing, "below_floor": dict(cov.below),
                    "counts": {c: total.chars.get(c, 0) for c in run.alphabet.groups[cov.group]}}
        for cov in coverage
    }
    return data, all(cov.ok for cov in coverage)


def write_report(run: Run, total: BalanceState, timing: dict | None = None) -> bool:
    reports = evaluate(total, run.targets, run.cfg.tolerance_pp, run.cfg.hard_limit_pp)
    data = {
        "n_lines_generated": run.selector.generated.n_lines,
        "n_lines_total": total.n_lines,
        "rejections": rejections(run),
        "degrade": {k: v for k, v in run.rejected.items() if k.startswith(DEGRADE_PREFIX)},
        "axes": {
            r.axis: {
                "status": r.status, "max_dev_pp": round(r.max_dev_pp, 3), "tv": round(r.tv, 4), "note": r.note,
                "bins": {label: {"target": round(t, 4), "actual": round(a, 4)} for label, t, a in r.rows},
            }
            for r in reports
        },
    }
    for r in reports:
        note = f" -- {r.note}" if r.note else ""
        log(f"  {r.axis:14s} {r.status:5s} max dev {r.max_dev_pp:5.2f} pp, TV {r.tv:.3f}{note}")
    chars, chars_ok = char_report(run, total)
    data["chars"] = chars
    data["unique"] = run.writer.unique.summary()
    # многоточие из трёх точек модель обязана уметь: не меньше половины запланированной доли строк
    ellipsis_min = math.ceil(0.5 * run.cfg.punctuation.ellipsis_share * total.n_lines)
    ellipsis_ok = data["unique"]["ellipsis_lines"] >= ellipsis_min
    data["ellipsis"] = {"status": "ok" if ellipsis_ok else "fail", "lines": data["unique"]["ellipsis_lines"],
                        "min_lines": ellipsis_min}
    log(f"  ellipsis '...' {data['ellipsis']['status']:5s} lines {data['unique']['ellipsis_lines']}, "
        f"min {ellipsis_min}")
    log(f"  unique texts {data['unique']['unique']}/{data['unique']['lines']} ({data['unique']['share']:.1%}); "
        f"lowest by length: " + ", ".join(
            f"{r['bin']} {r['share']:.0%}" for r in sorted(data["unique"]["by_length"], key=lambda r: r["share"])[:3]))
    if timing:
        data["timing"] = timing
        stages = ", ".join(f"{k} {fmt_duration(v)}" for k, v in timing["stage_seconds"].items())
        log(f"  time: {timing['duration']} over {timing['runs']} run(s), {timing['lines_added']} lines added, "
            f"{timing['lines_per_minute'] or 0:.0f} lines/min; batch stages: {stages}")
    data["balanced"] = chars_ok and ellipsis_ok and all(r.status in ("ok", "empty") for r in reports if r.axis != "underline")
    with open(run.out_dir / "balance_report.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    write_html(run.out_dir / "balance_report.html", data, length_by_phase(run), run.cfg.length.tail_floor)
    log(f"report: {run.out_dir / 'balance_report.html'}")
    return data["balanced"]


def length_by_phase(run: Run) -> dict[str, list[int]]:
    """Строки по бинам длины с разбивкой по источнику: входной датасет,
    готовые документы (фаза 0), фаза 1, фаза 2 -- для графика длины."""
    n_bins = len(run.targets.axes["length"].bins)
    result: dict[str, list[int]] = dict(run.length_phase)
    if run.reference.known("length"):
        result["input"] = list(run.reference.counts["length"][:n_bins])
    return {phase: result[phase] for phase in ("input", "0", "1", "2", "restored") if phase in result}


def ingest_existing(run: Run) -> None:
    """Уже готовые документы: balancer.sources и прошлые пакеты."""
    for source in run.cfg.sources:
        if not Path(source).exists():
            log(f"WARNING: source {source} does not exist -- skipped")
    paths = [Path(p) for p in run.cfg.sources] + batch_sources(run.out_dir)
    docs = discover(paths)
    if not docs:
        return
    watch = Stopwatch()
    with watch.stage("convert"):
        pdfs, errors = ensure_pdfs(docs, run.out_dir / "sources_pdf", run.soffice, run.parallel)
    for error in errors:
        log(f"WARNING: {error}")
    with watch.stage("harvest"):
        extracted, accepted = harvest(run, pdfs, phase=INGEST_PHASE, batch=INGEST_BATCH)
    log(f"existing documents: {len(docs)} ({len(pdfs)} PDF), extracted {extracted} new lines, accepted {accepted} "
        f"[{watch.summary()}]; total accepted {run.selector.generated.n_lines}/{run.cfg.n_lines}")


def write_summary(folder: Path, phase: int, extracted: int, accepted: int, watch: Stopwatch) -> None:
    seconds = {name: round(sec, 1) for name, sec in watch.seconds.items()}
    data = {"phase": phase, "extracted": extracted, "accepted": accepted, "seconds": seconds}
    write_atomic(folder / "summary.json", json.dumps(data))


def starting_phase(run: Run) -> int:
    """Фаза по последнему завершённому пакету: после пакета фазы 2 или пакета
    фазы 1 с выходом ниже порога -- сразу фаза 2, без лишнего пакета фазы 1."""
    last = None
    for path in sorted((run.out_dir / "batches").glob("*/summary.json"), reverse=True):
        try:
            last = json.loads(path.read_text(encoding="utf-8"))
            last["phase"], last["extracted"], last["accepted"]
            break
        except (ValueError, KeyError, TypeError):
            log(f"WARNING: {path} is unreadable -- ignored")
            last = None
    if last is None:
        return 1
    rate = last["accepted"] / last["extracted"] if last["extracted"] else 0.0
    return 2 if last["phase"] == 2 or rate < run.cfg.phase_switch_yield else 1


def run_batch(run: Run, phase: int, batch: int, docx: list[Path], note: str, watch: Stopwatch) -> float:
    # причины отказов -- за последний пакет: накопленные за весь прогон тонут в фазе 1, где отказов тысячи
    run.selector.blocked_by.clear()
    run.selector.blocked_bins.clear()
    folder = batch_dir(run.out_dir, batch)
    with watch.stage("convert"):
        pdfs, errors = ensure_pdfs(discover(docx), folder / "pdf", run.soffice, run.parallel)
    for error in errors:
        log(f"WARNING: {error}")
    with watch.stage("harvest"):
        extracted, accepted = harvest(run, pdfs, phase=phase, batch=batch)
    write_summary(folder, phase, extracted, accepted, watch)
    write_state(run)
    rate = accepted / extracted if extracted else 0.0
    log(f"phase {phase} batch {batch:04d}: {len(docx)} docs{note}, extracted {extracted}, accepted {accepted} "
        f"(yield {rate:.1%}) [{watch.summary()}]; " + run.progress.line(run.selector.generated.n_lines))
    return rate


def phase1_loop(run: Run) -> bool:
    """True -- пора в фазу 2."""
    while not run.selector.done:
        batch = next_batch(run.out_dir)
        seed = None if run.seed is None else run.seed + BATCH_SEED_OFFSET + batch * 1000
        watch = Stopwatch()
        with watch.stage("generate"):
            docx = generate_batch(phase1_app_config(run.app, run.cfg, seed, run.phase1_fonts),
                                  batch_dir(run.out_dir, batch) / "docx", batch, run.parallel)
        before = run.selector.generated.n_lines
        rate = run_batch(run, 1, batch, docx, "", watch)
        if rate < run.cfg.phase_switch_yield or run.selector.generated.n_lines == before:
            log(f"yield {rate:.1%} (threshold {run.cfg.phase_switch_yield:.0%}) -> phase 2 (targeted line pages)")
            return True
    return False


def phase2_texts(run: Run, n: int, rng: random.Random, source: TextSource) -> list[tuple]:
    total = run.reference.combined(run.selector.generated)
    punct, alphabet = run.cfg.punctuation, run.cfg.alphabet
    policy = TextPolicy(
        combo_share=punct.combo_share, ellipsis_share=punct.ellipsis_share, cluster_share=punct.cluster_share,
        leader_share=punct.leader_share, caps_share=alphabet.caps_line_share,
        roman_share=run.cfg.numbers.roman_share,
        deficits=CharStats(total.chars).deficits(run.alphabet, alphabet.char_floor * CHAR_FLOOR_MARGIN),
    )
    specs = plan_specs(run.selector, run.targets, run.mask(), n, run.cfg.underline, rng, policy)
    missing = {spec.lang for spec in specs if spec.lang != "none" and spec.lang not in source}
    if missing:
        skipped = sum(1 for spec in specs if spec.lang in missing)
        log("WARNING: " + "; ".join(str(no_word_source_error(lang)) for lang in sorted(missing))
            + f" -- skipping {skipped} specs")
        specs = [spec for spec in specs if spec.lang not in missing]
    remaining = run.selector.remaining("number_digits")
    digit_shares = [r / sum(remaining) if sum(remaining) else 1.0 for r in remaining]
    lines = []
    for spec in specs:
        text = _text_in_font(run, spec, source, digit_shares, rng)
        if text is not None:
            lines.append((spec, text))
    return lines


def _text_in_font(run: Run, spec, source: TextSource, digit_shares: list[float], rng: random.Random) -> str | None:
    """Текст под спецификацию из символов, которые есть в шрифте строки: у шрифта
    с неполным алфавитом -- несколько попыток, потом строка пропускается."""
    info = run.fonts.get(spec.font)
    for _ in range(FONT_TEXT_ATTEMPTS):
        text = make_text(spec, source, digit_shares, rng)
        if text is None:
            run.rejected["no_text_for_spec"] += 1
            return None
        if info is None or not info.missing(text):
            return text
    run.rejected["font_lacks_chars"] += 1
    return None


def stop_diagnostics(run: Run) -> str:
    """Почему фаза 2 перестала принимать строки: сколько осталось, какие бины
    отказывают чаще всего и не разошлись ли остатки осей между собой."""
    selector = run.selector
    parts = [f"{sum(selector.remaining('length'))} lines left"]
    for axis in ("font", "style"):
        left = [(label, n) for label, n in zip(selector.targets.axes[axis].bins, selector.remaining(axis)) if n]
        if left:
            parts.append(f"{axis} left: " + ", ".join(f"{label} {n}" for label, n in sorted(left, key=lambda x: -x[1])[:6]))
    top = ", ".join(f"{axis}={label} x{n}" for (axis, label), n in selector.blocked_bins.most_common(5))
    if top:
        parts.append(f"bins that rejected most in the last batch: {top}")
    marks_left = sum(selector.remaining("punct_mark"))
    lines_with_marks = selector.remaining("has_punct")[0]
    if lines_with_marks > marks_left:
        parts.append(f"{lines_with_marks} lines still need a punctuation mark but the punct_mark quota "
                     f"has {marks_left} left")
    return "; ".join(parts)


def phase2_loop(run: Run) -> None:
    per_batch = run.cfg.pages_per_batch * LINES_PER_PAGE
    low_in_a_row = 0
    while not run.selector.done:
        batch = next_batch(run.out_dir)
        seed = None if run.seed is None else run.seed + BATCH_SEED_OFFSET + batch * 1000
        rng = random.Random(seed)
        n = math.ceil(min(sum(run.selector.remaining("length")), per_batch) * PHASE2_OVERSAMPLE)
        watch = Stopwatch()
        with watch.stage("generate"):
            lines = phase2_texts(run, n, rng, TextSource(seed, run.cfg.words_file, run.cfg.words_source, warn=log))
            docx, skipped, deferred = build_line_docs(
                lines, batch_dir(run.out_dir, batch) / "docx", batch, run.cfg.max_page,
                run.app.style.paragraph.color_palette, rng, run.cfg.pages_per_batch)
        run.rejected["does_not_fit_page"] += skipped
        if not docx:
            left = sum(run.selector.remaining("length"))
            if left <= UNPLACEABLE_TAIL_SHARE * run.cfg.n_lines:
                # для остатка квот нет открытой клетки (лист, начертания шрифта, исчерпанная квота
                # шрифт x стиль) или текста, который шрифт может нарисовать: доля меньше допуска --
                # прогон закончен, а не «остановлен»
                log(f"{left} of {run.cfg.n_lines} lines left that phase 2 cannot plan: below "
                    f"{UNPLACEABLE_TAIL_SHARE:.1%}, finishing ({stop_diagnostics(run)})")
                return
            remaining = {axis: sum(run.selector.remaining(axis)) for axis in ("font", "style", "size", "length")}
            log(f"STOP - phase 2 cannot plan the remaining lines {remaining}: no open font x style x size x length "
                f"cell (fits on {run.cfg.max_page}, real font style, font x style quota left) and text the font "
                f"can draw; rejections: {rejections(run)}; {stop_diagnostics(run)}")
            return
        before = run.selector.generated.n_lines
        note = f", {len(lines) - skipped - deferred} lines" + (f" ({deferred} over the page limit -> next batch)"
                                                               if deferred else "")
        rate = run_batch(run, 2, batch, docx, note, watch)
        low_in_a_row = low_in_a_row + 1 if rate < run.cfg.phase2_min_yield else 0
        left = sum(run.selector.remaining("length"))
        if (run.selector.generated.n_lines == before or low_in_a_row >= PHASE2_LOW_YIELD_BATCHES) \
                and 0 < left <= UNPLACEABLE_TAIL_SHARE * run.cfg.n_lines:
            # конец прогона: выход упал, потому что осталась горстка строк в почти закрытых бинах
            log(f"{left} of {run.cfg.n_lines} lines left in almost full bins: below {UNPLACEABLE_TAIL_SHARE:.1%}, "
                f"finishing ({stop_diagnostics(run)})")
            return
        if run.selector.generated.n_lines == before or low_in_a_row >= PHASE2_LOW_YIELD_BATCHES:
            blocked = ", ".join(f"{axis} {n}" for axis, n in run.selector.blocked_by.most_common(4))
            log(f"STOP - phase 2 yield below {run.cfg.phase2_min_yield:.0%} {low_in_a_row} batch(es) in a row "
                f"or nothing accepted; quota blocked by: {blocked or '-'}; "
                f"rejections: {rejections(run)}; {stop_diagnostics(run)}")
            return


def generate(run: Run) -> None:
    if run.selector.done:
        return
    if not run.soffice:
        log("STOP - LibreOffice (soffice) not found: run inside the Docker image (docs/BALANCER.md)")
        return
    # Фаза 1 генерирует fake-контент через Faker: языка без локали Faker в ней
    # участвовать не может (ka_GE.words() отдаёт латинский filler -- все строки
    # ушли бы в out_of_alphabet; sr_RS не существует -- LocaleError при конструкторе).
    # Для чисто ka/sr-конфигов фаза 1 пропускается: строки берутся из balancer.sources,
    # фаза 2 синтезирует их из words_file.
    if not any(lang in FAKER_LANGUAGES for lang in run.cfg.lang):
        log(f"phase 1 skipped: balancer.lang has no language with a Faker word source "
            f"({', '.join(sorted(run.cfg.lang))}); going to phase 2")
    elif not run.phase1_fonts:
        log("phase 1 skipped: no font has all 4 styles and full alphabet; going to phase 2")
    elif starting_phase(run) == 1 and not phase1_loop(run):
        return
    phase2_loop(run)


def restore_generated(run: Run) -> None:
    """Принятые строки прошлых запусков -- в счётчики: из снапшота плюс хвост
    meta.jsonl после него, а без снапшота -- чтением всего meta.jsonl."""
    n_bins = len(run.targets.axes["length"].bins)
    allowed = base_languages(run.cfg.lang)
    checkpoint = run.writer.checkpoint
    if checkpoint:
        run.selector.generated = checkpoint.state.copy()
        run.length_phase = {phase: list(counts) for phase, counts in checkpoint.length_by_phase.items()}
    for record in run.writer.meta_records(tail_only=bool(checkpoint)):
        located = run.targets.locate(meta_features(record, allowed))
        run.selector.restore(located)
        count_chars(run.selector.generated, record["text"])
        add_length(run.length_phase, "restored" if record.get("phase") is None else str(record["phase"]),
                   located["length"], n_bins)
    if checkpoint:  # шрифт x стиль в снапшоте нет -- по всему meta.jsonl
        run.selector.recount_pairs(run.targets.locate(meta_features(record, allowed))
                                   for record in run.writer.meta_records())
    run.progress = Progress(run.cfg.n_lines, run.selector.generated.n_lines)
    if run.selector.generated.n_lines:
        how = "from snapshot" if checkpoint else "read from meta.jsonl"
        log(f"continuing: {run.selector.generated.n_lines} lines already accepted in {run.out_dir} ({how})")


def load_start(cfg: BalancerConfig, targets: Targets) -> BalanceState:
    if not cfg.reference:
        return BalanceState.empty(targets)
    reference = load_reference(Path(cfg.reference), targets, allowed=base_languages(cfg.lang))
    known = [name for name in targets.axes if reference.known(name)]
    log(f"reference={cfg.reference} (N0={reference.n_lines} lines; known axes: {', '.join(known)})")
    return reference


def make_run(cfg: BalancerConfig, app: AppConfig, targets: Targets, reference: BalanceState,
             pdf_extract: ModuleType, parallel: int, seed: int | None, use_snapshot: bool = True,
             fonts: dict[str, FontInfo] | None = None, plain: bool = False,
             harvest_only: bool = False) -> Run:
    out_dir = Path(cfg.output_dir)
    writer = DatasetWriter(out_dir, checkpoint=load_checkpoint(out_dir, targets) if use_snapshot else None,
                           length_bin=cfg.length.bin, append_crop_size=cfg.append_crop_size,
                           allowed=base_languages(cfg.lang))
    if plain or harvest_only:
        # plain и harvest-only пропускают check_plan: совместный план шрифт x стиль не строим
        mask = plan = None
    else:
        mask = feasibility_mask(targets, cfg.max_page, styles=styles_of(fonts) if fonts else None)
        plan = plan_joint(generation_shares(reference, targets, cfg.n_lines), targets, mask)
    selector = Selector(targets, reference, cfg.n_lines, cfg.tolerance_pp,
                        font_style_plan=None if plan is None else plan.joint.sum(axis=(2, 3)),
                        allow_any_font=cfg.allow_any_font, accept_all=plain)
    return Run(cfg, app, targets, reference, selector, writer, pdf_extract, find_soffice(), parallel, seed,
               random.Random(seed), alphabet=load_alphabet(cfg.alphabet.file), fonts=dict(fonts or {}), plain=plain)
