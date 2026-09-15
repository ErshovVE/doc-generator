"""CLI entry point: read config.yaml, generate a batch of documents.

    python -m docgen.generate --config config.yaml
    python -m docgen.generate --config config.yaml --seed 7 --n-documents 4 --parallel 4

Each document's content is assembled batch-by-batch from the configured
content source (Wikipedia or Faker/Mimesis) until the estimated page count
(docgen/estimate.py -- a heuristic, not a real render) reaches a target
sampled from `generation.pages_range`. While assembling, at every estimated
page boundary the table module may splice in a synthetic table
(docgen/content/synthetic_table.py, sized from `modules.tables.rows_range`/
`cols_range`), and any image block the content source produced is kept or
dropped according to `modules.images`.
"""
from __future__ import annotations

import argparse
import random
from pathlib import Path
from typing import List, Optional, Tuple

import requests

from .builder import build_docx
from .config import AppConfig, load_config
from .content import get_content_source
from .content.base import ContentBlock
from .content.fake import generate_fake_article
from .content.local_images import list_local_images, pick_local_image
from .content.synthetic_table import generate_synthetic_table
from .estimate import estimate_pages
from .stats import CorpusStats, DocumentStats, compute_document_stats
from .style import StyleSampler

_MIN_CONTENT_BATCHES = 12
_ABSOLUTE_MAX_CONTENT_BATCHES = 300

# Printed at most once per process (so a whole multiprocessing.Pool run
# doesn't spam one line per failed batch) the first time the wikipedia
# source falls back to fake content.
_wikipedia_fallback_warned = False


def _max_batches_for_target(target_pages: float) -> int:
    """The old fixed 12-batch cap silently truncated any document whose
    target page count needed more content than ~12 batches could supply --
    confirmed: a `pages_range: [30, 30]` config produced a 13.6-page
    document (see stats_report.yaml from that run), capped well short of
    target with no warning. Scale the cap with the target instead: keep 12
    as a floor for small targets (so a short Wikipedia article still gives
    up quickly rather than hammering /random forever), and cap the top end
    so a pathological config (e.g. pages_range: [10000, 10000]) can't loop
    indefinitely either."""
    return min(_ABSOLUTE_MAX_CONTENT_BATCHES, max(_MIN_CONTENT_BATCHES, int(target_pages * 3)))


def _fetch_batch(
    content_fn,
    source: str,
    locales: List[str],
    seed: Optional[int],
    batch_index: int,
    sentences_range: Tuple[int, int],
    rng: random.Random,
) -> List[ContentBlock]:
    global _wikipedia_fallback_warned
    batch_seed = None if seed is None else seed + batch_index
    if source == "wikipedia":
        # One language per fetched article, not per paragraph -- each batch
        # is one API call for one whole article, so per-paragraph language
        # switching isn't practical here the way it is for `fake`.
        lang = rng.choice(locales).split("_")[0]
        try:
            return content_fn(lang=lang, seed=batch_seed, max_blocks=60, sentences_range=sentences_range)
        except (RuntimeError, requests.RequestException) as exc:
            # RuntimeError: _get_with_retry in content/wikipedia.py gave up
            # after exhausting its own retries; requests.RequestException:
            # a non-retried failure (e.g. a 404, a connection error raised
            # outside _get_with_retry). Either way the Wikipedia API is
            # unreachable right now -- fall back to synthetic (Faker/
            # Mimesis) content for this batch rather than aborting the
            # whole generation run over a transient outage.
            if not _wikipedia_fallback_warned:
                print(f"WARNING: Wikipedia API unavailable ({exc}); falling back to fake content for this and any further failing batches")
                _wikipedia_fallback_warned = True
            return generate_fake_article(
                seed=batch_seed, locales=tuple(locales), n_sections=5, sentences_range=sentences_range
            )
    return content_fn(locales=tuple(locales), seed=batch_seed, n_sections=5, sentences_range=sentences_range)


def assemble_document_blocks(config: AppConfig, seed: Optional[int]) -> Tuple[List[ContentBlock], float]:
    """Returns (blocks, target_pages) -- the target is returned alongside
    the blocks so a caller can flag it if `max_batches` ran out before
    reaching it (see _max_batches_for_target), rather than that shortfall
    passing silently."""
    gen = config.generation
    tables_cfg = config.modules.tables
    images_cfg = config.modules.images
    content_fn = get_content_source(gen.content_source)

    orchestration_rng = random.Random(seed)
    target_pages = orchestration_rng.uniform(*gen.pages_range)
    max_batches = _max_batches_for_target(target_pages)

    local_image_paths = list_local_images(images_cfg.local_dirs) if images_cfg.local_dirs else []

    blocks: List[ContentBlock] = []
    next_checkpoint = 1.0

    for batch_index in range(max_batches):
        if estimate_pages(blocks) >= target_pages:
            break
        batch = _fetch_batch(
            content_fn, gen.content_source, gen.locales, seed, batch_index, gen.paragraph_sentences_range, orchestration_rng
        )

        for block in batch:
            # Stop mid-batch, not just between batches -- a single batch
            # (up to 60 blocks) can be several pages on its own, and
            # without this a high table probability compounds across every
            # checkpoint it crosses in one go.
            if estimate_pages(blocks) >= target_pages:
                break

            if block.type == "image":
                if not images_cfg.enabled:
                    continue  # module off: drop every image block outright
                # `probability_per_page` doubles as a per-image keep chance
                # here, since images arrive at irregular points dictated by
                # the content source, not at our own page checkpoints --
                # higher probability = more of what the source produced
                # survives into the final document.
                if orchestration_rng.random() >= images_cfg.probability_per_page:
                    continue

            blocks.append(block)

            while estimate_pages(blocks) < target_pages and estimate_pages(blocks) >= next_checkpoint:
                next_checkpoint += 1
                if tables_cfg.enabled and orchestration_rng.random() < tables_cfg.probability_per_page:
                    table_locale = orchestration_rng.choice(gen.locales)
                    table = generate_synthetic_table(
                        orchestration_rng, tables_cfg.rows_range, tables_cfg.cols_range,
                        locale=table_locale, seed=seed,
                    )
                    blocks.append(
                        ContentBlock(type="table", table=table, language=table_locale.split("_")[0].lower())
                    )

                if images_cfg.enabled and local_image_paths and orchestration_rng.random() < images_cfg.probability_per_page:
                    image_content = pick_local_image(local_image_paths, orchestration_rng)
                    if image_content is not None:
                        image_locale = orchestration_rng.choice(gen.locales)
                        blocks.append(
                            ContentBlock(
                                type="image", image=image_content, language=image_locale.split("_")[0].lower()
                            )
                        )

    return blocks, target_pages


def _describe(blocks: List[ContentBlock]) -> str:
    counts = {"heading": 0, "paragraph": 0, "table": 0, "image": 0, "list": 0}
    for b in blocks:
        if b.type in counts:
            counts[b.type] += 1
    return (
        f"{len(blocks)} blocks (headings={counts['heading']} paragraphs={counts['paragraph']} "
        f"tables={counts['table']} images={counts['image']} lists={counts['list']}), "
        f"estimated pages={estimate_pages(blocks):.1f}"
    )


def _generate_one_document(task: Tuple[AppConfig, int, Optional[int], int, Path]) -> Tuple[str, DocumentStats]:
    """Module-level (picklable) worker so this can run under
    multiprocessing.Pool -- a bound method or closure can't be pickled for
    Windows' spawn-based process start."""
    config, index, doc_seed, n_documents, out_dir = task
    blocks, target_pages = assemble_document_blocks(config, doc_seed)

    sampler = StyleSampler(config.style, seed=doc_seed)
    doc = build_docx(blocks, sampler)

    out_path = out_dir / f"{index:04d}_{config.generation.content_source}_seed{doc_seed}.docx"
    doc.save(str(out_path))

    # Computed here (not in the parent process) so image bytes and
    # ContentBlock objects never have to cross the multiprocessing.Pool
    # pickle boundary -- only the small, plain-data DocumentStats does.
    doc_stats = compute_document_stats(blocks, sampler)

    lines = [f"[{index + 1}/{n_documents}] {out_path.name}: {_describe(blocks)}"]
    actual_pages = estimate_pages(blocks)
    if actual_pages < 0.9 * target_pages:
        lines.append(
            f"  WARNING: only reached {actual_pages:.1f} of {target_pages:.1f} targeted pages "
            f"(hit the {_max_batches_for_target(target_pages)}-batch cap for this content source)"
        )
    if index == 0:
        lines.append(sampler.summarize())
    return "\n".join(lines), doc_stats


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--seed", type=int, default=None, help="override generation.seed")
    parser.add_argument("--n-documents", type=int, default=None, help="override generation.n_documents")
    parser.add_argument("--source", choices=["wikipedia", "fake"], default=None, help="override generation.content_source")
    parser.add_argument("--out", type=Path, default=None, help="override generation.output_dir")
    parser.add_argument("--parallel", type=int, default=1, help="worker processes for batch generation (default: 1, sequential)")
    parser.add_argument(
        "--stats-report", type=Path, default=None,
        help="where to write the corpus stats report (default: <output_dir>/stats_report.yaml)",
    )
    args = parser.parse_args()

    config = load_config(args.config)
    gen = config.generation
    if args.seed is not None:
        gen.seed = args.seed
    if args.n_documents is not None:
        gen.n_documents = args.n_documents
    if args.source is not None:
        gen.content_source = args.source
    if args.out is not None:
        gen.output_dir = str(args.out)

    out_dir = Path(gen.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"generating {gen.n_documents} document(s) from '{gen.content_source}' into {out_dir}/")

    tasks = [
        (config, i, None if gen.seed is None else gen.seed + i, gen.n_documents, out_dir)
        for i in range(gen.n_documents)
    ]

    corpus_stats = CorpusStats()

    if args.parallel > 1:
        import multiprocessing

        with multiprocessing.Pool(args.parallel) as pool:
            for report, doc_stats in pool.imap(_generate_one_document, tasks):
                print(report)
                corpus_stats.merge(doc_stats)
    else:
        for task in tasks:
            report, doc_stats = _generate_one_document(task)
            print(report)
            corpus_stats.merge(doc_stats)

    stats_path = args.stats_report or (out_dir / "stats_report.yaml")
    corpus_stats.write(stats_path, args.config)
    print(f"stats report written to {stats_path}")


if __name__ == "__main__":
    main()
