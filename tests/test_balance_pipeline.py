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
        writer.commit("x.pdf")

    assert (tmp_path / "dataset.tsv").read_text(encoding="utf-8") == f"{path}\tПривет 12\n"
    assert (tmp_path / path).exists()
    record = json.loads((tmp_path / "meta.jsonl").read_text(encoding="utf-8"))
    assert meta_features(record) == _candidate().features


def test_writer_resumes_numbering_and_harvested_sources(tmp_path: Path):
    with DatasetWriter(tmp_path) as writer:
        writer.add(_candidate(), 1, 0, "x.pdf")
        writer.commit("x.pdf")

    with DatasetWriter(tmp_path) as writer:
        second = writer.add(_candidate("Hello"), 1, 1, "y.pdf")
        writer.commit("y.pdf")
        assert writer.harvested == {"x.pdf", "y.pdf"}
        assert len(list(writer.meta_records())) == 2

    assert second == "crops/0/image_00001.webp"


def test_writer_repairs_interrupted_write_without_dropping_lines(tmp_path: Path):
    with DatasetWriter(tmp_path) as writer:
        writer.add(_candidate(), 1, 0, "x.pdf")
        writer.commit("x.pdf")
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
    from docgen.balance.run import (
        generate,
        ingest_existing,
        make_run,
        restore_generated,
        write_report,
        write_state,
    )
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

    assert not (tmp_path / "dataset.tsv").read_text(encoding="utf-8")  # до commit строк нет
    writer.commit("x.pdf")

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


def test_writer_rollback_removes_crops_and_numbering_of_unfinished_pdf(tmp_path: Path):
    with DatasetWriter(tmp_path) as writer:
        writer.add(_candidate("done"), 1, 0, "a.pdf")
        writer.commit("a.pdf")
        half = [writer.add(_candidate(f"half {i}"), 1, 0, "b.pdf") for i in range(5)]
        writer.rollback()
        assert writer.count == 1
    # закрытие с незавершённым PDF -- тоже откат, а не запись
    with DatasetWriter(tmp_path) as writer:
        writer.add(_candidate("interrupted"), 1, 0, "c.pdf")

    assert len((tmp_path / "dataset.tsv").read_text(encoding="utf-8").splitlines()) == 1
    assert not any((tmp_path / p).exists() for p in half)
    assert (tmp_path / "harvested.txt").read_text(encoding="utf-8").split() == ["a.pdf"]


def test_writer_commit_fails_whole_pdf_when_a_crop_cannot_be_saved(tmp_path: Path, monkeypatch):
    calls = []

    def flaky_save(crop, path, effort=50):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("disk full")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")

    monkeypatch.setattr("docgen.balance.output.save_crop", flaky_save)
    with DatasetWriter(tmp_path, workers=1) as writer:
        for i in range(3):
            writer.add(_candidate(f"line {i}"), 1, 0, "x.pdf")
        with pytest.raises(OSError, match="disk full"):
            writer.commit("x.pdf")
        assert writer.count == 0

    assert not (tmp_path / "dataset.tsv").read_text(encoding="utf-8")
    assert not any(p.exists() for p in calls)


def test_writer_heals_torn_last_lines_on_resume(tmp_path: Path):
    torn_dataset = "crops/0/image_00000.webp\tok\ncrops/0/image_00001.webp"
    first_meta = json.dumps({"path": "crops/0/image_00000.webp", "text": "ok", "length": 2, "lang": "en",
                             "number_digits": []})
    (tmp_path / "dataset.tsv").write_text(torn_dataset, encoding="utf-8")
    (tmp_path / "meta.jsonl").write_text(first_meta + '\n{"path": "crops/0/ima', encoding="utf-8")

    with DatasetWriter(tmp_path) as writer:
        records = list(writer.meta_records())
        writer.add(_candidate("next"), 1, 0, "x.pdf")
        writer.commit("x.pdf")

    lines = (tmp_path / "dataset.tsv").read_text(encoding="utf-8").splitlines()
    assert lines[1] == "crops/0/image_00001.webp"  # обрывок сохранён, не склеен со следующей строкой
    assert lines[2].endswith("\tnext")
    assert [r["text"] for r in records] == ["ok", ""]  # оборванная meta -- по строке dataset


@pytest.mark.skipif(not (OCR_MARKUP / "backend" / "pdf_extract.py").exists(), reason="ocr_markup not checked out")
def test_interrupted_pdf_is_rolled_back_and_bad_pdf_is_skipped(tmp_path: Path, monkeypatch):
    from docgen.balance import run as run_module
    from docgen.balance.extract import load_pdf_extract
    from docgen.balance.run import harvest, make_run, restore_generated
    from docgen.balance.state import BalanceState
    from docgen.balance.targets import build_targets

    good, bad = tmp_path / "good.pdf", tmp_path / "bad.pdf"
    good.write_bytes(_styled_pdf([("Hello world", "Carlito-Regular", 10, 340), ("Bold line", "Carlito-Bold", 12, 280)]))
    bad.write_bytes(b"%PDF-1.4 not really a pdf")
    monkeypatch.chdir(tmp_path)
    cfg = BalancerConfig(n_lines=50, output_dir=str(tmp_path / "out"), fonts=["Carlito"])
    targets = build_targets(cfg)
    pdf_extract = load_pdf_extract(str(OCR_MARKUP))

    def new_run():
        run = make_run(cfg, AppConfig(), targets, BalanceState.empty(targets), pdf_extract, 1, 0)
        restore_generated(run)
        return run

    # обрыв после первой строки PDF: ничего не записано, счётчики как до него
    real = run_module.pdf_candidates

    def interrupted(*args, **kwargs):
        iterator = real(*args, **kwargs)
        yield next(iterator)
        raise KeyboardInterrupt

    monkeypatch.setattr(run_module, "pdf_candidates", interrupted)
    first = new_run()
    with pytest.raises(KeyboardInterrupt):
        harvest(first, [good], phase=0, batch=-1)
    assert first.selector.generated.n_lines == 0
    first.writer.close()

    # перезапуск: хороший PDF читается заново целиком, битый пропускается и запоминается
    monkeypatch.setattr(run_module, "pdf_candidates", real)
    second = new_run()
    _extracted, accepted = harvest(second, [bad, good], phase=0, batch=-1)
    second.writer.close()

    assert accepted == 2 and second.selector.generated.n_lines == 2
    assert len((tmp_path / "out" / "dataset.tsv").read_text(encoding="utf-8").splitlines()) == 2  # без дублей
    assert (tmp_path / "out" / "failed_pdfs.txt").read_text(encoding="utf-8").split() == ["bad.pdf"]
    assert second.rejected["bad_pdf"] == 1
    third = new_run()
    assert harvest(third, [bad, good], phase=0, batch=-1) == (0, 0)  # оба уже учтены
    third.writer.close()


# --- размер кропа в dataset.tsv (append_crop_size) ------------------------------

def test_writer_appends_crop_size_when_enabled(tmp_path: Path):
    with DatasetWriter(tmp_path, append_crop_size=True) as writer:
        path = writer.add(_candidate(), phase=1, batch=0, source="x.pdf")
        writer.commit("x.pdf")

    assert (tmp_path / "dataset.tsv").read_text(encoding="utf-8") == f"{path}\tПривет 12\t60\t20\n"
    record = json.loads((tmp_path / "meta.jsonl").read_text(encoding="utf-8"))
    assert (record["width"], record["height"]) == (60, 20)


def test_writer_meta_has_crop_size_even_without_option(tmp_path: Path):
    with DatasetWriter(tmp_path) as writer:
        path = writer.add(_candidate(), phase=1, batch=0, source="x.pdf")
        writer.commit("x.pdf")

    assert (tmp_path / "dataset.tsv").read_text(encoding="utf-8") == f"{path}\tПривет 12\n"
    record = json.loads((tmp_path / "meta.jsonl").read_text(encoding="utf-8"))
    assert (record["width"], record["height"]) == (60, 20)


def test_writer_resume_with_crop_size_keeps_texts_clean(tmp_path: Path):
    with DatasetWriter(tmp_path, append_crop_size=True) as writer:
        writer.add(_candidate(), 1, 0, "x.pdf")
        writer.commit("x.pdf")

    with DatasetWriter(tmp_path, append_crop_size=True) as writer:
        assert writer.count == 1
        assert writer.unique.add("Привет 12") is False  # текст прочитан без хвоста "	60	20"
        second = writer.add(_candidate("Hello"), 1, 1, "y.pdf")
        writer.commit("y.pdf")

    lines = (tmp_path / "dataset.tsv").read_text(encoding="utf-8").splitlines()
    assert lines[1] == f"{second}\tHello\t60\t20"


@pytest.mark.parametrize("first, second", [(False, True), (True, False)])
def test_writer_refuses_to_mix_line_formats(tmp_path: Path, first, second):
    with DatasetWriter(tmp_path, append_crop_size=first) as writer:
        writer.add(_candidate(), 1, 0, "x.pdf")
        writer.commit("x.pdf")

    with pytest.raises(ValueError, match="crop sizes"):
        DatasetWriter(tmp_path, append_crop_size=second)


def test_writer_restores_dataset_line_with_crop_size_from_meta(tmp_path: Path):
    with DatasetWriter(tmp_path, append_crop_size=True) as writer:
        writer.add(_candidate(), 1, 0, "x.pdf")
        writer.commit("x.pdf")
    # обрыв: запись meta.jsonl есть, строки dataset.tsv нет
    lines = (tmp_path / "dataset.tsv").read_text(encoding="utf-8").splitlines(keepends=True)
    (tmp_path / "dataset.tsv").write_bytes("".join(lines[:0]).encode("utf-8"))

    with DatasetWriter(tmp_path, append_crop_size=True) as writer:
        assert writer.count == 1

    assert (tmp_path / "dataset.tsv").read_text(encoding="utf-8") == "crops/0/image_00000.webp\tПривет 12\t60\t20\n"


def test_split_crop_size():
    from docgen.balance.output import split_crop_size

    assert split_crop_size("Привет 12\t60\t20") == ("Привет 12", (60, 20))
    assert split_crop_size("Привет 12") == ("Привет 12", None)
    assert split_crop_size("Hello\twith tab") == ("Hello\twith tab", None)


# --- нормализация меток: таблица из ocr_markup ----------------------------------

@pytest.mark.skipif(not (OCR_MARKUP / "backend" / "labels.py").exists(), reason="ocr_markup with labels.py not checked out")
def test_normalization_comes_from_ocr_markup_and_fallback_matches_it():
    import importlib

    from docgen.balance import extract
    from docgen.balance.extract import load_pdf_extract

    load_pdf_extract(str(OCR_MARKUP))
    labels = importlib.import_module("backend.labels")

    assert extract._normalize is labels.LABEL_NORMALIZATION
    assert extract._FALLBACK_NORMALIZE == labels.LABEL_NORMALIZATION  # копия не разошлась с ocr_markup
    assert extract.normalize_text("„а” – b") == '"а" — b'


def test_old_ocr_markup_without_labels_is_rejected(tmp_path: Path, monkeypatch):
    from docgen.balance import extract

    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(extract.importlib, "import_module",
                        lambda name: (_ for _ in ()).throw(ModuleNotFoundError(name)))
    with pytest.raises(ImportError, match="labels.py"):
        extract._use_ocr_markup_normalization(tmp_path)


# --- CLI --harvest-only ---------------------------------------------------------

def _harvest_cli_env(tmp_path: Path, monkeypatch, sources_dir: Path) -> tuple:
    """Общая обвязка CLI-теста --harvest-only: конфиг с одним источником PDF и
    заглушки всего, что зависит от установленных шрифтов/LibreOffice/Augraphy.
    Возвращает (balance_main, generated_calls, exit-проверок не содержит)."""
    from docgen.balance import __main__ as balance_main
    from docgen.balance.config import STYLE_KEYS
    from docgen.balance.fonts import FontInfo

    cfg = BalancerConfig(n_lines=1000, sources=[str(sources_dir)], output_dir=str(tmp_path / "out"),
                         fonts=["Carlito"], ocr_markup_path=str(OCR_MARKUP))
    monkeypatch.setattr(balance_main, "load_balancer_config", lambda path: cfg)
    monkeypatch.setattr(balance_main, "load_config", lambda path: AppConfig())
    # probe_fonts/skip_sparse зависят от fontconfig хоста; generate -- от LibreOffice;
    # degrade -- от Augraphy. Тест проверяет plumbing флага, не эти подсистемы.
    monkeypatch.setattr(balance_main, "probe_fonts",
                        lambda families, alphabet=(): {f: FontInfo(f, frozenset(STYLE_KEYS), None) for f in families})
    monkeypatch.setattr(balance_main, "skip_sparse", lambda fonts, cfg_: fonts)
    monkeypatch.setattr(balance_main, "check_degrade_effects", lambda degrade: [])
    generated_calls: list = []
    monkeypatch.setattr(balance_main, "generate", lambda run: generated_calls.append(run))
    return balance_main, generated_calls


@pytest.mark.skipif(not (OCR_MARKUP / "backend" / "pdf_extract.py").exists(), reason="ocr_markup not checked out")
def test_cli_harvest_only_ingests_sources_and_never_generates(tmp_path: Path, monkeypatch):
    sources = tmp_path / "ready" / "pdf"
    sources.mkdir(parents=True)
    (sources / "a.pdf").write_bytes(_styled_pdf([
        ("Hello world", "Carlito-Regular", 10, 340),
        ("Bold line", "Carlito-Bold", 12, 280),
        ("OpenSymbol line", "OpenSymbol", 10, 220),  # шрифт вне balancer.fonts -> отказ
    ]))
    balance_main, generated_calls = _harvest_cli_env(tmp_path, monkeypatch, tmp_path / "ready")

    exit_code = balance_main.main(["--config", str(tmp_path / "unused.yaml"), "--harvest-only"])

    assert exit_code == 0  # harvest-only завершён, гейт баланса не применялся
    assert not generated_calls  # ноль генерации
    dataset = (tmp_path / "out" / "dataset.tsv").read_text(encoding="utf-8").splitlines()
    assert len(dataset) == 2  # строка шрифтом OpenSymbol отбракована
    assert (tmp_path / "out" / "harvested.txt").read_text(encoding="utf-8").strip().endswith("ready/pdf/a.pdf")
    assert (tmp_path / "out" / "balance_report.yaml").exists()


@pytest.mark.skipif(not (OCR_MARKUP / "backend" / "pdf_extract.py").exists(), reason="ocr_markup not checked out")
def test_cli_harvest_only_with_plain_accepts_everything_found(tmp_path: Path, monkeypatch):
    sources = tmp_path / "ready" / "pdf"
    sources.mkdir(parents=True)
    (sources / "a.pdf").write_bytes(_styled_pdf([
        ("Hello world", "Carlito-Regular", 10, 340),
        ("Bold line", "Carlito-Bold", 12, 280),
        ("OpenSymbol line", "OpenSymbol", 10, 220),  # с accept_all принимается
    ]))
    balance_main, generated_calls = _harvest_cli_env(tmp_path, monkeypatch, tmp_path / "ready")

    exit_code = balance_main.main(["--config", str(tmp_path / "unused.yaml"),
                                  "--harvest-only", "--plain", "50"])

    assert exit_code == 0
    assert not generated_calls
    dataset = (tmp_path / "out" / "dataset.tsv").read_text(encoding="utf-8").splitlines()
    assert len(dataset) == 3  # harvest-only + plain = принять всё найденное

