from __future__ import annotations

import io
import json
import random
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from docgen.balance.config import BalancerConfig
from docgen.balance.extract import Candidate, reject_reason
from docgen.balance.features import LineFeatures
from docgen.balance.output import DatasetWriter, crop_path, meta_features
from docgen.balance.sources import discover, next_batch, phase1_app_config
from docgen.config import AppConfig

OCR_MARKUP = Path(__file__).resolve().parents[2] / "ocr_markup"


# --- фильтр текста ------------------------------------------------------------

@pytest.mark.parametrize(
    "text, reason",
    [
        ("Обычная строка", ""),
        ("....................", "filler"),
        ("____", "filler"),
        ("...", ""),  # многоточие -- нормальный текст
        ("a\tb", "control_chars"),
        ("строка\r\n", "control_chars"),
    ],
)
def test_reject_reason(text, reason):
    assert reject_reason(text) == reason


# --- источники ----------------------------------------------------------------

def test_discover_pairs_docx_and_pdf_by_name(tmp_path: Path):
    (tmp_path / "docx").mkdir()
    (tmp_path / "pdf").mkdir()
    for name in ("a.docx", "b.docx", "~$lock.docx", "stats_report.yaml"):
        (tmp_path / "docx" / name).write_text("x")
    (tmp_path / "pdf" / "a.pdf").write_text("x")
    (tmp_path / "pdf" / "c.pdf").write_text("x")

    docs = {d.stem: d for d in discover([tmp_path])}

    assert set(docs) == {"a", "b", "c"}
    assert docs["a"].docx and docs["a"].pdf
    assert docs["b"].pdf is None
    assert docs["c"].docx is None


def test_discover_keeps_same_named_docs_from_different_sources_apart(tmp_path: Path):
    for source in ("recon", "batch"):
        (tmp_path / source / "pdf").mkdir(parents=True)
        (tmp_path / source / "pdf" / "0000_fake_seed42.pdf").write_text(source)

    docs = discover([tmp_path / "recon", tmp_path / "batch"])

    assert len(docs) == 2
    assert {d.pdf.parent.parent.name for d in docs} == {"recon", "batch"}


def test_discover_ignores_missing_paths(tmp_path: Path):
    assert discover([tmp_path / "nope"]) == []


def test_next_batch_continues_after_existing_batches(tmp_path: Path):
    assert next_batch(tmp_path) == 0
    (tmp_path / "batches" / "0000").mkdir(parents=True)
    (tmp_path / "batches" / "0003").mkdir()

    assert next_batch(tmp_path) == 4


def test_phase1_app_config_overrides_without_touching_base():
    base = AppConfig()
    cfg = BalancerConfig()

    app = phase1_app_config(base, cfg, seed=5)

    assert app.generation.pages_range == (10, 10)
    assert app.generation.n_documents == 5
    assert app.generation.content_source == "fake"
    assert app.style.paragraph.font_choices == cfg.fonts
    assert app.style.paragraph.body_font_size_pt_range == (8.0, 24.0)
    assert app.style.paragraph.font_size_step_pt == 0.5
    assert "A3" in app.style.page.page_size_weights
    assert base.generation.pages_range == (1, 10)  # исходник не изменён
    assert base.style.paragraph.font_size_step_pt == 1.0


# --- запись датасета ----------------------------------------------------------

def _candidate(text="Привет 12"):
    features = LineFeatures(length=len(text), lang="ru", number_digits=(2,), font="Carlito", size=10.5,
                            style="bold")
    return Candidate(text, features, "Carlito-Bold", np.full((20, 60, 3), 255, dtype=np.uint8), page=0)


def test_crop_path_matches_ocr_markup_scheme():
    assert crop_path(0) == "crops/0/image_00000.webp"
    assert crop_path(10_001) == "crops/1/image_10001.webp"


def test_writer_writes_dataset_meta_and_crop(tmp_path: Path):
    with DatasetWriter(tmp_path) as writer:
        path = writer.add(_candidate(), phase=1, batch=0, source="x.pdf")

    assert (tmp_path / "dataset.tsv").read_text(encoding="utf-8") == f"{path}\tПривет 12\n"
    assert (tmp_path / path).exists()
    record = json.loads((tmp_path / "meta.jsonl").read_text(encoding="utf-8"))
    assert meta_features(record) == _candidate().features


def test_writer_resumes_numbering_and_harvested_sources(tmp_path: Path):
    with DatasetWriter(tmp_path) as writer:
        writer.add(_candidate(), 1, 0, "x.pdf")
        writer.mark_harvested("x.pdf")

    with DatasetWriter(tmp_path) as writer:
        second = writer.add(_candidate("Hello"), 1, 1, "y.pdf")
        assert writer.harvested == {"x.pdf"}
        assert len(list(writer.meta_records())) == 2

    assert second == "crops/0/image_00001.webp"


def test_writer_repairs_interrupted_write_without_dropping_lines(tmp_path: Path):
    with DatasetWriter(tmp_path) as writer:
        writer.add(_candidate(), 1, 0, "x.pdf")
    # строка попала в dataset.tsv, но не в meta.jsonl
    with open(tmp_path / "dataset.tsv", "a", encoding="utf-8") as f:
        f.write("crops/0/image_00001.webp\tHello world\n")

    with DatasetWriter(tmp_path) as writer:
        records = list(writer.meta_records())
        assert writer.count == 2

    assert records[1]["text"] == "Hello world"
    assert records[1]["restored"] is True and records[1]["font"] is None


# --- извлечение через ocr_markup (без LibreOffice) ----------------------------

def _styled_pdf(lines):
    """Одна страница 600x400, каждая строка -- (text, BaseFont, кегль, y)."""
    fonts = sorted({base for _, base, _, _ in lines})
    num = {base: 5 + i for i, base in enumerate(fonts)}
    stream = "\n".join(f"BT /F{num[b]} {s} Tf 20 {y} Td ({t}) Tj ET" for t, b, s, y in lines).encode()
    refs = " ".join(f"/F{num[b]} {num[b]} 0 R" for b in fonts)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 400] /Resources << /Font << {refs} >> >> "
        f"/Contents 4 0 R >>".encode(),
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
    ] + [f"<< /Type /Font /Subtype /Type1 /BaseFont /{b} >>".encode() for b in fonts]
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(buf.tell())
        buf.write(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        buf.write(f"{off:010d} 00000 n \n".encode())
    buf.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
    return buf.getvalue()


@pytest.mark.skipif(not (OCR_MARKUP / "backend" / "pdf_extract.py").exists(), reason="ocr_markup not checked out")
def test_pdf_candidates_read_style_and_filter_junk(tmp_path: Path):
    from docgen.balance.extract import load_pdf_extract, pdf_candidates

    pdf_path = tmp_path / "doc.pdf"
    pdf_path.write_bytes(_styled_pdf([
        ("Bold line 2024", "Carlito-Bold", 12, 340),
        ("..........", "Carlito-Regular", 12, 280),
        ("Symbol line", "OpenSymbol", 12, 220),
    ]))
    rejected: Counter = Counter()

    candidates = list(pdf_candidates(pdf_path, load_pdf_extract(str(OCR_MARKUP)), ["Carlito"],
                                     random.Random(0), rejected))

    assert rejected == {"filler": 1}
    by_text = {c.text: c for c in candidates}
    assert set(by_text) == {"Bold line 2024", "Symbol line"}
    bold = by_text["Bold line 2024"].features
    assert (bold.font, bold.size, bold.style, bold.number_digits) == ("Carlito", 12.0, "bold", (4,))
    assert by_text["Symbol line"].features.font is None  # не из списка -> отбор откажет
    assert by_text["Bold line 2024"].crop.shape[0] > 0


@pytest.mark.skipif(not (OCR_MARKUP / "backend" / "pdf_extract.py").exists(), reason="ocr_markup not checked out")
def test_run_takes_existing_pdfs_first_and_does_not_count_them_twice(tmp_path: Path, monkeypatch):
    from docgen.balance.extract import load_pdf_extract
    from docgen.balance.run import generate, ingest_existing, make_run, restore_generated, write_report, write_state
    from docgen.balance.state import BalanceState
    from docgen.balance.targets import build_targets

    sources = tmp_path / "ready" / "pdf"
    sources.mkdir(parents=True)
    (sources / "a.pdf").write_bytes(_styled_pdf([
        ("Hello world", "Carlito-Regular", 10, 340),
        # кириллица в Type1-строке этого самодельного PDF читается мешаниной знаков -- только латиница
        ("Bold line", "Carlito-Bold", 12, 280),
        ("OpenSymbol line", "OpenSymbol", 10, 220),
    ]))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("docgen.balance.run.find_soffice", lambda: None)
    cfg = BalancerConfig(n_lines=50, sources=[str(tmp_path / "ready")], output_dir=str(tmp_path / "out"),
                         fonts=["Carlito"])
    targets = build_targets(cfg)
    pdf_extract = load_pdf_extract(str(OCR_MARKUP))

    def one_run():
        run = make_run(cfg, AppConfig(), targets, BalanceState.empty(targets), pdf_extract, 1, 0)
        restore_generated(run)
        ingest_existing(run)
        generate(run)  # без LibreOffice -- останавливается, ничего не ломая
        total = write_state(run)
        run.writer.close()
        write_report(run, total)
        return run

    first = one_run()
    second = one_run()

    assert first.selector.generated.n_lines == 2  # строка шрифтом OpenSymbol -- не из списка, отказ
    assert second.selector.generated.n_lines == first.selector.generated.n_lines
    dataset = (tmp_path / "out" / "dataset.tsv").read_text(encoding="utf-8").splitlines()
    assert len(dataset) == first.selector.generated.n_lines
    assert (tmp_path / "out" / "harvested.txt").read_text(encoding="utf-8").strip() == "ready/pdf/a.pdf"
    assert (tmp_path / "out" / "balance_report.yaml").exists()
    assert json.loads((tmp_path / "out" / "balance_state.json").read_text(encoding="utf-8"))["n_lines"] == len(dataset)


def test_html_report_renders_axes_phases_and_char_coverage(tmp_path: Path):
    from docgen.balance.html_report import write_html

    report = {
        "n_lines_generated": 10, "n_lines_total": 10, "balanced": False,
        "axes": {
            "font": {"status": "ok", "max_dev_pp": 0.0, "tv": 0.0, "note": "",
                     "bins": {"Carlito": {"target": 0.5, "actual": 0.5}, "PT Serif": {"target": 0.5, "actual": 0.5}}},
            "length": {"status": "fail", "max_dev_pp": 3.2, "tv": 0.1, "note": "tail bins below 20% of plateau: 21-30",
                       "bins": {"1-10": {"target": 0.4, "actual": 0.5}, "11-20": {"target": 0.4, "actual": 0.45},
                                "21-30": {"target": 0.2, "actual": 0.05}}},
            "underline": {"status": "empty", "max_dev_pp": 0.0, "tv": 0.0, "note": "", "bins": {}},
        },
        "chars": {"ru_lower": {"status": "fail", "floor": 5.0, "total": 30, "missing": "ъ", "below_floor": {"ё": 1},
                               "counts": {"а": 28, "ё": 1, "ъ": 0}}},
    }
    path = tmp_path / "balance_report.html"

    write_html(path, report, {"1": [5, 4, 0], "2": [0, 1, 1]}, 0.2)

    html = path.read_text(encoding="utf-8")
    assert html.startswith("<!doctype html>") and "<script" not in html  # без внешних зависимостей
    assert "Длина строки" in html and "фаза 2 (однострочные страницы)" in html
    assert "tail bins below 20% of plateau: 21-30" in html
    assert "Русские строчные" in html and "нет: <code>ъ</code>" in html
    assert "Подчёркивание" in html  # пустая ось -- только в сводке
    assert html.count("<svg") == 3  # шрифт, длина, покрытие; пустая ось без графика
    assert "не выровнено" in html


def test_writer_lines_appear_only_after_crops_are_saved(tmp_path: Path):
    writer = DatasetWriter(tmp_path, workers=2)
    paths = [writer.add(_candidate(f"line {i}"), 1, 0, "x.pdf") for i in range(20)]

    assert not (tmp_path / "dataset.tsv").read_text(encoding="utf-8")  # ещё в очереди
    writer.flush()

    lines = (tmp_path / "dataset.tsv").read_text(encoding="utf-8").splitlines()
    assert [line.split("\t")[0] for line in lines] == paths  # порядок номеров сохранён
    assert all((tmp_path / p).exists() for p in paths)
    writer.close()
    writer.close()  # повторное закрытие -- без ошибки


def test_saved_crop_is_pixel_identical(tmp_path: Path):
    from PIL import Image

    from docgen.balance.output import save_crop

    crop = np.random.default_rng(0).integers(0, 256, size=(24, 90, 3), dtype=np.uint8)
    save_crop(crop, tmp_path / "c.webp")

    assert np.array_equal(np.array(Image.open(tmp_path / "c.webp").convert("RGB")), crop)
