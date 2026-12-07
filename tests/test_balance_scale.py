"""Снапшот прогона, параллельный разбор страниц и счётчик уникальных текстов."""
from __future__ import annotations

import json
import random
from collections import Counter
from pathlib import Path

import pytest

from docgen.balance.checkpoint import Checkpoint, load_checkpoint, save_checkpoint
from docgen.balance.config import BalancerConfig
from docgen.balance.output import DatasetWriter
from docgen.balance.state import BalanceState
from docgen.balance.targets import build_targets
from docgen.balance.unique import UniqueTexts
from docgen.config import AppConfig
from tests.test_balance_pipeline import OCR_MARKUP, _candidate, _styled_pdf

# --- уникальные тексты ---------------------------------------------------------

def test_unique_texts_counts_exact_duplicates_by_length_bin():
    unique = UniqueTexts(bin_width=10)
    assert [unique.add(t) for t in ("a", "a", "b", "x" * 25, "x" * 25)] == [True, False, True, True, False]
    summary = unique.summary()
    assert (summary["lines"], summary["unique"], summary["share"]) == (5, 3, 0.6)
    by_bin = {row["bin"]: row for row in summary["by_length"]}
    assert (by_bin["1-10"]["lines"], by_bin["1-10"]["unique"]) == (3, 2)
    assert (by_bin["21-30"]["lines"], by_bin["21-30"]["unique"]) == (2, 1)


def test_writer_counts_unique_texts_and_rebuilds_them_on_resume(tmp_path: Path):
    with DatasetWriter(tmp_path, workers=1) as writer:
        for text in ("same", "same", "other"):
            writer.add(_candidate(text), 2, 0, "a.pdf")
        assert writer.unique.lines == 0  # строки попадают в датасет и в счётчик только после commit
        writer.commit("a.pdf")
        assert (writer.unique.lines, writer.unique.unique) == (3, 2)
    with DatasetWriter(tmp_path, workers=1) as writer:
        assert (writer.unique.lines, writer.unique.unique) == (3, 2)
        writer.add(_candidate("same"), 2, 1, "b.pdf")
        writer.commit("b.pdf")
        assert (writer.unique.lines, writer.unique.unique) == (4, 2)


# --- снапшот -------------------------------------------------------------------

def _written(tmp_path: Path, texts, source="a.pdf") -> DatasetWriter:
    writer = DatasetWriter(tmp_path, workers=1)
    for text in texts:
        writer.add(_candidate(text), 2, 0, source)
    writer.commit(source)
    return writer


def _checkpoint(writer: DatasetWriter, targets) -> Checkpoint:
    lines, dataset_bytes, meta_bytes, dataset_tail, meta_tail = writer.position()
    state = BalanceState.empty(targets)
    state.n_lines = lines
    return Checkpoint(lines, dataset_bytes, meta_bytes, dataset_tail, meta_tail, state, {"2": [lines]})


def test_checkpoint_roundtrip_and_resume_reads_only_the_tail(tmp_path: Path):
    targets = build_targets(BalancerConfig())
    writer = _written(tmp_path, ["one", "two"])
    save_checkpoint(tmp_path, targets, _checkpoint(writer, targets))
    writer.add(_candidate("three"), 2, 1, "b.pdf")
    writer.commit("b.pdf")
    writer.close()

    checkpoint = load_checkpoint(tmp_path, targets)
    assert checkpoint and checkpoint.lines == 2 and checkpoint.length_by_phase == {"2": [2]}
    with DatasetWriter(tmp_path, workers=1, checkpoint=checkpoint) as resumed:
        assert resumed.count == 3
        assert [r["text"] for r in resumed.meta_records(tail_only=True)] == ["three"]
        assert [r["text"] for r in resumed.meta_records()] == ["one", "two", "three"]


def test_position_is_available_after_the_writer_is_closed(tmp_path: Path):
    writer = _written(tmp_path, ["one", "two"])
    open_position = writer.position()
    writer.close()
    assert writer.position() == open_position and open_position[0] == 2


@pytest.mark.parametrize("damage", ["other_targets", "shorter_file", "edited_file", "bad_json", "old_version"])
def test_checkpoint_is_ignored_when_it_does_not_fit_the_files(tmp_path: Path, damage: str):
    targets = build_targets(BalancerConfig())
    writer = _written(tmp_path, ["one", "two"])
    save_checkpoint(tmp_path, targets, _checkpoint(writer, targets))
    writer.close()
    check_targets = targets
    if damage == "other_targets":
        check_targets = build_targets(BalancerConfig(length=type(BalancerConfig().length)(bin=20)))
    elif damage == "shorter_file":
        (tmp_path / "meta.jsonl").write_text("", encoding="utf-8")
    elif damage == "edited_file":
        text = (tmp_path / "dataset.tsv").read_text(encoding="utf-8")
        (tmp_path / "dataset.tsv").write_text(text.replace("two", "TWO"), encoding="utf-8")
    elif damage == "bad_json":
        (tmp_path / "snapshot.json").write_text("{not json", encoding="utf-8")
    else:
        data = json.loads((tmp_path / "snapshot.json").read_text(encoding="utf-8"))
        data["version"] = 999
        (tmp_path / "snapshot.json").write_text(json.dumps(data), encoding="utf-8")
    assert load_checkpoint(tmp_path, check_targets) is None


@pytest.mark.skipif(not (OCR_MARKUP / "backend" / "pdf_extract.py").exists(), reason="ocr_markup not checked out")
def test_run_resumes_from_snapshot_with_the_same_counters_as_a_full_read(tmp_path: Path, monkeypatch):
    from docgen.balance.extract import load_pdf_extract
    from docgen.balance.run import (
        harvest,
        length_by_phase,
        make_run,
        restore_generated,
        write_state,
    )

    monkeypatch.chdir(tmp_path)
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(_styled_pdf([("Hello world", "Carlito-Regular", 10, 340), ("Bold line 12", "Carlito-Bold", 12, 280)]))
    cfg = BalancerConfig(n_lines=50, output_dir=str(tmp_path / "out"), fonts=["Carlito"])
    targets = build_targets(cfg)
    pdf_extract = load_pdf_extract(str(OCR_MARKUP))

    def new_run(use_snapshot=True):
        run = make_run(cfg, AppConfig(), targets, BalanceState.empty(targets), pdf_extract, 1, 0, use_snapshot)
        restore_generated(run)
        return run

    first = new_run()
    harvest(first, [pdf], phase=2, batch=0)
    write_state(first)
    first.writer.close()
    assert (tmp_path / "out" / "snapshot.json").exists()

    from_snapshot, full = new_run(), new_run(use_snapshot=False)
    for run in (from_snapshot, full):
        run.writer.close()
    assert from_snapshot.writer.checkpoint is not None and full.writer.checkpoint is None
    assert from_snapshot.selector.generated.counts == full.selector.generated.counts == first.selector.generated.counts
    assert from_snapshot.selector.generated.chars == full.selector.generated.chars
    assert length_by_phase(from_snapshot) == length_by_phase(full) == length_by_phase(first)


# --- параллельный разбор страниц -----------------------------------------------

def _three_page_pdf(path: Path) -> None:
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument.new()
    for i in range(3):
        source = pdfium.PdfDocument(_styled_pdf([(f"Page {i} line", "Carlito-Regular", 12, 340),
                                                 (f"Bold {i} text 20{i}4", "Carlito-Bold", 12, 280)]))
        document.import_pages(source)
    document.save(str(path))


@pytest.mark.skipif(not (OCR_MARKUP / "backend" / "pdf_extract.py").exists(), reason="ocr_markup not checked out")
def test_parallel_page_extraction_gives_the_same_candidates_in_the_same_order(tmp_path: Path):
    from docgen.balance.extract import (
        load_pdf_extract,
        make_pool,
        ocr_markup_root,
        pdf_candidates,
        pdf_candidates_parallel,
    )

    pdf = tmp_path / "three.pdf"
    _three_page_pdf(pdf)
    extract = load_pdf_extract(str(OCR_MARKUP))
    sequential_rejected: Counter = Counter()
    sequential = list(pdf_candidates(pdf, extract, ["Carlito"], random.Random(0), sequential_rejected))
    pool = make_pool(2, ocr_markup_root())
    try:
        parallel_rejected: Counter = Counter()
        parallel = list(pdf_candidates_parallel(pdf, pool, ["Carlito"], 7, parallel_rejected, window=2))
    finally:
        pool.shutdown()
    assert len(sequential) == 6
    assert [(c.text, c.features, c.page, c.pdf_font) for c in parallel] == \
           [(c.text, c.features, c.page, c.pdf_font) for c in sequential]
    assert parallel_rejected == sequential_rejected
    assert all(c.crop.shape[0] > 0 for c in parallel)
