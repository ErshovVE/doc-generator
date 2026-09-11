"""
Corpus-level statistics report.

For a batch of generated documents this aggregates:

  * ground-truth counts derived from each document's `list[ContentBlock]`
    (documents, pages, tables, table rows, images, words, characters,
    standalone numbers -- overall and broken down by `ContentBlock.language`)
  * style counts derived from each document's `StyleSampler.log` (how many
    runs used which font, how many used which font size)
  * a verbatim snapshot of the YAML config that produced the batch

The point is not rendering fidelity -- it's judging, before spending time
training an OCR model on the output, whether the corpus actually covers
languages/fonts/sizes evenly or is secretly lopsided (e.g. 90% Arial, or
one language with 10x the word count of the other).

`compute_document_stats()` runs once per generated document and returns a
small, picklable `DocumentStats` (no image bytes, no ContentBlock objects)
so it can cross a multiprocessing.Pool boundary cheaply; `CorpusStats.merge()`
folds any number of those into a running total in the parent process.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import yaml

from .content.base import ContentBlock, TableContent
from .estimate import estimate_pages
from .style import StyleSampler

_UNKNOWN_LANGUAGE = "unknown"

# Letters only (any script) -- digits are counted separately below, so a
# token like "COVID19" contributes to both a word and a number rather than
# neither.
_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
# A run of digits (optionally with internal . or , as a decimal/thousands
# separator: "12,345.67") not glued to a letter on either side -- "a1" is
# not a standalone number, but "INN 1234567890" contains one.
_STANDALONE_NUMBER_RE = re.compile(r"(?<![^\W\d_])\d+(?:[.,]\d+)*(?![^\W\d_])", re.UNICODE)


@dataclass
class LanguageBucket:
    words: int = 0
    characters: int = 0
    standalone_numbers: int = 0
    tables: int = 0
    table_rows: int = 0
    images: int = 0

    def add(self, other: "LanguageBucket") -> None:
        self.words += other.words
        self.characters += other.characters
        self.standalone_numbers += other.standalone_numbers
        self.tables += other.tables
        self.table_rows += other.table_rows
        self.images += other.images

    def to_dict(self) -> Dict[str, int]:
        return {
            "words": self.words,
            "characters": self.characters,
            "standalone_numbers": self.standalone_numbers,
            "tables": self.tables,
            "table_rows": self.table_rows,
            "images": self.images,
        }


@dataclass
class DocumentStats:
    """Per-document aggregate -- deliberately holds nothing but plain
    numbers/strings so it stays cheap to pickle back from a worker
    process."""

    pages_estimated: float = 0.0
    n_tables: int = 0
    n_images: int = 0
    n_table_rows: int = 0
    n_words: int = 0
    n_characters: int = 0
    n_standalone_numbers: int = 0
    by_language: Dict[str, LanguageBucket] = field(default_factory=dict)
    font_usage: Counter = field(default_factory=Counter)
    font_size_usage: Counter = field(default_factory=Counter)


def _text_counts(text: str) -> Dict[str, int]:
    return {
        "words": len(_WORD_RE.findall(text)),
        "characters": len(text),
        "standalone_numbers": len(_STANDALONE_NUMBER_RE.findall(text)),
    }


def _walk_table(table: TableContent, bucket: LanguageBucket, doc: DocumentStats, top_level: bool) -> None:
    """Recurse into nested tables (docgen/content/synthetic_table.py's
    `nested_table` cells) so their rows/cell text are counted too, without
    double-counting the outer table's own row as a nested one."""
    bucket.tables += 1
    if top_level:
        doc.n_tables += 1
    bucket.table_rows += len(table.rows)
    doc.n_table_rows += len(table.rows)

    for row in table.rows:
        for cell in row:
            if cell.nested_table is not None:
                _walk_table(cell.nested_table, bucket, doc, top_level=False)
            elif cell.text:
                _add_text(cell.text, bucket, doc)


def _add_text(text: str, bucket: LanguageBucket, doc: DocumentStats) -> None:
    counts = _text_counts(text)
    bucket.words += counts["words"]
    bucket.characters += counts["characters"]
    bucket.standalone_numbers += counts["standalone_numbers"]
    doc.n_words += counts["words"]
    doc.n_characters += counts["characters"]
    doc.n_standalone_numbers += counts["standalone_numbers"]


def compute_document_stats(blocks: List[ContentBlock], sampler: StyleSampler) -> DocumentStats:
    doc = DocumentStats(pages_estimated=estimate_pages(blocks))
    buckets: Dict[str, LanguageBucket] = defaultdict(LanguageBucket)

    for block in blocks:
        bucket = buckets[block.language or _UNKNOWN_LANGUAGE]

        if block.type in ("heading", "paragraph") and block.text:
            _add_text(block.text, bucket, doc)
        elif block.type == "list" and block.list:
            for item in block.list.items:
                _add_text(item, bucket, doc)
        elif block.type == "table" and block.table and block.table.rows:
            _walk_table(block.table, bucket, doc, top_level=True)
        elif block.type == "image":
            bucket.images += 1
            doc.n_images += 1

    doc.by_language = dict(buckets)

    for name, value in sampler.log:
        if name in ("body_font", "heading_font"):
            doc.font_usage[value] += 1
        elif name in ("body_font_size_pt", "heading_font_size_pt"):
            doc.font_size_usage[value] += 1

    return doc


class CorpusStats:
    """Running total across a whole generation batch. Feed it one
    `DocumentStats` per generated document via `merge()`, then `write()` a
    YAML report next to the batch's config snapshot."""

    def __init__(self) -> None:
        self.n_documents = 0
        self.pages_estimated: List[float] = []
        self.n_tables = 0
        self.n_images = 0
        self.n_table_rows = 0
        self.n_words = 0
        self.n_characters = 0
        self.n_standalone_numbers = 0
        self.by_language: Dict[str, LanguageBucket] = defaultdict(LanguageBucket)
        self.font_usage: Counter = Counter()
        self.font_size_usage: Counter = Counter()

    def merge(self, doc: DocumentStats) -> None:
        self.n_documents += 1
        self.pages_estimated.append(doc.pages_estimated)
        self.n_tables += doc.n_tables
        self.n_images += doc.n_images
        self.n_table_rows += doc.n_table_rows
        self.n_words += doc.n_words
        self.n_characters += doc.n_characters
        self.n_standalone_numbers += doc.n_standalone_numbers
        for lang, bucket in doc.by_language.items():
            self.by_language[lang].add(bucket)
        self.font_usage.update(doc.font_usage)
        self.font_size_usage.update(doc.font_size_usage)

    def to_report_dict(self, config_snapshot: Dict[str, Any]) -> Dict[str, Any]:
        pages = self.pages_estimated
        pages_summary = {
            "total": round(sum(pages), 2),
            "mean": round(sum(pages) / len(pages), 2) if pages else 0.0,
            "min": round(min(pages), 2) if pages else 0.0,
            "max": round(max(pages), 2) if pages else 0.0,
        }
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "config": config_snapshot,
            "summary": {
                "documents": self.n_documents,
                "pages_estimated": pages_summary,
                "tables": self.n_tables,
                "table_rows": self.n_table_rows,
                "images": self.n_images,
                "words": self.n_words,
                "characters": self.n_characters,
                "standalone_numbers": self.n_standalone_numbers,
            },
            "by_language": {lang: bucket.to_dict() for lang, bucket in sorted(self.by_language.items())},
            "by_font": dict(sorted(self.font_usage.items(), key=lambda kv: (-kv[1], kv[0]))),
            "by_font_size_pt": dict(sorted(self.font_size_usage.items())),
        }

    def write(self, path: Path, config_path: Path) -> None:
        raw_config: Dict[str, Any] = {}
        if config_path.exists():
            with open(config_path, "r", encoding="utf-8") as f:
                raw_config = yaml.safe_load(f) or {}

        report = self.to_report_dict(raw_config)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(report, f, allow_unicode=True, sort_keys=False)
