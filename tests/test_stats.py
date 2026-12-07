from __future__ import annotations

from pathlib import Path

import yaml

from docgen.content.base import (
    ContentBlock,
    ListContent,
    TableCellContent,
    TableContent,
)
from docgen.stats import CorpusStats, compute_document_stats
from docgen.style import RandomStyleConfig, StyleSampler


def _sampler(seed: int = 1) -> StyleSampler:
    return StyleSampler(RandomStyleConfig(), seed=seed)


def test_text_counts_words_characters_and_standalone_numbers():
    blocks = [
        ContentBlock(type="heading", text="Report 2024", level=1, language="en"),
        ContentBlock(type="paragraph", text="Contact: 12345. Address: ул. Ленина 5.", language="ru"),
    ]
    doc = compute_document_stats(blocks, _sampler())

    # "Report" + "2024"(number) -> 1 word; "Address" + "ул" + "Ленина" -> words;
    # standalone numbers: "2024", "12345", "5" = 3
    assert doc.n_standalone_numbers == 3
    assert doc.n_words > 0
    assert doc.n_characters == len("Report 2024") + len("Contact: 12345. Address: ул. Ленина 5.")


def test_language_breakdown_is_kept_separate():
    blocks = [
        ContentBlock(type="paragraph", text="Hello world", language="en"),
        ContentBlock(type="paragraph", text="Привет мир", language="ru"),
        ContentBlock(type="paragraph", text="No language tag here"),
    ]
    doc = compute_document_stats(blocks, _sampler())

    assert set(doc.by_language.keys()) == {"en", "ru", "unknown"}
    assert doc.by_language["en"].words == 2
    assert doc.by_language["ru"].words == 2
    assert doc.by_language["unknown"].words == 4


def test_table_rows_and_nested_table_are_counted():
    nested = TableContent(rows=[[TableCellContent(text="n1"), TableCellContent(text="n2")]])
    outer = TableContent(
        rows=[
            [TableCellContent(text="Header A", is_header=True), TableCellContent(text="Header B", is_header=True)],
            [TableCellContent(text="", nested_table=nested), TableCellContent(text="42")],
        ]
    )
    blocks = [ContentBlock(type="table", table=outer, language="en")]
    doc = compute_document_stats(blocks, _sampler())

    assert doc.n_tables == 1  # nested table doesn't count as a separate top-level table
    assert doc.n_table_rows == 3  # 2 outer rows + 1 nested row
    assert doc.by_language["en"].standalone_numbers == 1  # "42"


def test_list_items_are_counted_as_text():
    blocks = [ContentBlock(type="list", list=ListContent(items=["Item one", "Item two"]), language="en")]
    doc = compute_document_stats(blocks, _sampler())

    assert doc.n_words == 4
    assert doc.by_language["en"].words == 4


def test_image_block_increments_image_count():
    blocks = [ContentBlock(type="image", language="ru")]
    doc = compute_document_stats(blocks, _sampler())

    assert doc.n_images == 1
    assert doc.by_language["ru"].images == 1


def test_font_and_font_size_usage_come_from_sampler_log():
    # compute_document_stats reads whatever the builder already recorded in
    # sampler.log (see docgen/builder.py::_style_run) -- it doesn't sample
    # anything itself, so simulate one heading run and one body run here.
    blocks = [ContentBlock(type="heading", text="Title", level=1), ContentBlock(type="paragraph", text="Body text")]
    sampler = _sampler(seed=7)
    sampler.heading_font()
    sampler.heading_font_size(level=1)
    sampler.body_font()
    sampler.body_font_size()
    doc = compute_document_stats(blocks, sampler)

    assert sum(doc.font_usage.values()) == 2  # one heading run, one body run
    assert sum(doc.font_size_usage.values()) == 2


def test_corpus_stats_merges_multiple_documents_and_writes_report(tmp_path: Path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({"generation": {"n_documents": 2}}), encoding="utf-8")

    doc1 = compute_document_stats(
        [ContentBlock(type="paragraph", text="one two three", language="en")], _sampler(seed=1)
    )
    doc2 = compute_document_stats(
        [ContentBlock(type="paragraph", text="раз два", language="ru")], _sampler(seed=2)
    )

    corpus = CorpusStats()
    corpus.merge(doc1)
    corpus.merge(doc2)

    report_path = tmp_path / "stats_report.yaml"
    corpus.write(report_path, config_path)

    report = yaml.safe_load(report_path.read_text(encoding="utf-8"))
    assert report["summary"]["documents"] == 2
    assert report["summary"]["words"] == 5
    assert report["by_language"]["en"]["words"] == 3
    assert report["by_language"]["ru"]["words"] == 2
    assert report["config"]["generation"]["n_documents"] == 2
    assert "by_font" in report and "by_font_size_pt" in report
