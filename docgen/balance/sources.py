"""
Документы-источники строк: уже готовые docx/PDF (balancer.sources, прошлые
пакеты в output_dir/batches) и новые пакеты фазы 1.

Уже сгенерированное не генерируется заново: docx без PDF конвертируется,
PDF, которые ещё не прошли отбор, отбираются -- и только потом, если строк
не хватило, генерируется новый пакет.
"""
from __future__ import annotations

import copy
import math
import subprocess
import time
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from ..config import AppConfig
from ..convert import convert_docx_to_pdf
from ..generate import _generate_one_document
from .config import BalancerConfig

BATCHES_DIR = "batches"
# Жирный и курсив независимо по 35 %: обычный ~42 %, курсив ~23 %,
# жирный ~23 %, жирный курсив ~12 % -- близко к цели 40/25/25/10.
PHASE1_BOLD_ITALIC_PROBABILITY = 0.35


@dataclass(frozen=True)
class SourceDoc:
    stem: str
    docx: Path | None
    pdf: Path | None
    subdir: str = ""  # подпапка источника («a/b» -> «a__b»): куда класть PDF, сконвертированный из docx


_KIND_DIRS = {"docx", "pdf"}  # docx/x.docx и pdf/x.pdf одного источника -- один документ


def _doc_key(file: Path, root: Path) -> tuple[str, ...]:
    """Документ = путь относительно источника без расширения; папки docx/ и pdf/
    не различаются (docx/x.docx + pdf/x.pdf -- пара), остальные подпапки -- да."""
    parts = file.relative_to(root).with_suffix("").parts if root.is_dir() else (file.stem,)
    return tuple(part for part in parts[:-1] if part not in _KIND_DIRS) + (parts[-1],)


def discover(paths: Iterable[Path]) -> list[SourceDoc]:
    """docx и PDF по указанным файлам/папкам (рекурсивно). Пара x.docx + x.pdf
    ищется только внутри одного указанного пути и одной его подпапки:
    одноимённые документы из разных источников или подпапок -- разные."""
    docs: list[SourceDoc] = []
    for path in paths:
        files = [path] if path.is_file() else sorted(path.rglob("*")) if path.is_dir() else []
        found: dict[tuple[str, ...], tuple[Path | None, Path | None]] = {}
        for file in files:
            suffix = file.suffix.lower()
            if suffix not in (".docx", ".pdf") or file.name.startswith("~$"):
                continue
            key = _doc_key(file, path)
            docx, pdf = found.get(key, (None, None))
            found[key] = (file, pdf) if suffix == ".docx" else (docx, file)
        docs.extend(SourceDoc(key[-1], docx, pdf, "__".join(key[:-1])) for key, (docx, pdf) in sorted(found.items()))
    return docs


def batch_sources(out_dir: Path) -> list[Path]:
    """Папки пакетов по отдельности -- чтобы пары docx/PDF не смешивались между пакетами."""
    root = out_dir / BATCHES_DIR
    return sorted(p for p in root.iterdir() if p.is_dir()) if root.exists() else []


def ensure_pdfs(docs: list[SourceDoc], pdf_dir: Path, soffice: str | None,
                parallel: int) -> tuple[list[Path], list[str]]:
    """PDF каждого документа; docx без PDF конвертируется в pdf_dir.
    Возвращает (pdf, ошибки) -- упавший документ не роняет весь прогон."""
    ready = [d.pdf for d in docs if d.pdf is not None]
    todo = [d for d in docs if d.pdf is None and d.docx is not None]
    if todo and not soffice:
        return ready, [f"{len(todo)} docx without PDF, but LibreOffice (soffice) is not available"]
    errors: list[str] = []

    def convert(doc: SourceDoc) -> Path | None:
        out = pdf_dir / doc.subdir if doc.subdir else pdf_dir
        # soffice под нагрузкой (два контейнера балансировщика одновременно) может умереть
        # посреди конверсии, оставив лок и пустой tmp: один повтор через паузу. Битый docx
        # упадёт дважды и честно уйдёт в errors.
        last: Exception | None = None
        for attempt in range(2):
            try:
                return convert_docx_to_pdf(doc.docx, out, soffice)
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                last = exc
                if attempt == 0:
                    time.sleep(2)
        errors.append(f"{doc.docx.name}: {(str(last).splitlines() or [repr(last)])[0]}")
        return None

    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        converted = [p for p in pool.map(convert, todo) if p is not None]
    return sorted(ready + converted), errors


def phase1_app_config(base: AppConfig, cfg: BalancerConfig, seed: int | None,
                      fonts: Sequence[str] | None = None) -> AppConfig:
    """Настройки обычной генерации на время фазы 1 (общий config.yaml не
    меняется): 10-страничные документы, fake-контент, шрифты и кегли цели,
    частый жирный/курсив, короткие абзацы, A3 в весах листа. fonts -- шрифты
    фазы 1 (по умолчанию все balancer.fonts)."""
    app = copy.deepcopy(base)
    gen = app.generation
    gen.n_documents = math.ceil(cfg.pages_per_batch / cfg.pages_per_document)
    gen.pages_range = (cfg.pages_per_document, cfg.pages_per_document)
    gen.content_source = "fake"
    gen.paragraph_sentences_range = (1, 3)
    gen.seed = seed
    paragraph = app.style.paragraph
    paragraph.font_choices = list(cfg.fonts if fonts is None else fonts)
    paragraph.heading_font_choices = None
    paragraph.body_font_size_pt_range = tuple(cfg.size.range)
    paragraph.heading_font_size_pt_range = (cfg.size.plateau[1], cfg.size.range[1])
    paragraph.font_size_step_pt = cfg.size.step
    paragraph.bold_probability = PHASE1_BOLD_ITALIC_PROBABILITY
    paragraph.italic_probability = PHASE1_BOLD_ITALIC_PROBABILITY
    paragraph.underline_probability = cfg.underline
    app.style.page.page_size_weights = (
        {"A4": 0.6, "Letter": 0.2, "A3": 0.2} if cfg.max_page == "A3" else {"A4": 0.75, "Letter": 0.25}
    )
    return app


def batch_dir(out_dir: Path, batch: int) -> Path:
    return out_dir / BATCHES_DIR / f"{batch:04d}"


def next_batch(out_dir: Path) -> int:
    root = out_dir / BATCHES_DIR
    existing = [int(p.name) for p in root.iterdir() if p.is_dir() and p.name.isdigit()] if root.exists() else []
    return max(existing, default=-1) + 1


def generate_batch(app: AppConfig, docx_dir: Path, batch: int, parallel: int) -> list[Path]:
    """Один пакет документов фазы 1 тем же кодом, что docgen.generate."""
    docx_dir.mkdir(parents=True, exist_ok=True)
    gen = app.generation
    first = batch * gen.n_documents  # сквозная нумерация: имена пакетов не пересекаются
    tasks = [
        (app, first + i, None if gen.seed is None else gen.seed + first + i, gen.n_documents, docx_dir)
        for i in range(gen.n_documents)
    ]
    if parallel > 1:
        import multiprocessing

        with multiprocessing.Pool(parallel) as pool:
            list(pool.imap(_generate_one_document, tasks))
    else:
        for task in tasks:
            _generate_one_document(task)
    return sorted(docx_dir.glob("*.docx"))
