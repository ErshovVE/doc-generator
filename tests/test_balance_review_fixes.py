"""Регрессии по итогам ревью балансировщика: крайние настройки и сбойные входы."""
from __future__ import annotations

import json
import random
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from docgen.balance.config import (
    BalancerConfig,
    SizeTarget,
    load_balancer_config,
    validate_balancer_config,
)
from docgen.balance.extract import reject_reason
from docgen.balance.features import text_features
from docgen.balance.line_plan import plan_specs
from docgen.balance.planner import required_lines
from docgen.balance.selector import Selector, apportion
from docgen.balance.sources import SourceDoc, discover, ensure_pdfs
from docgen.balance.state import BalanceState
from docgen.balance.targets import build_targets

# --- п.3: фаза 1 не должна крутиться бесконечно --------------------------------

def test_zero_phase_switch_yield_is_rejected():
    with pytest.raises(ValueError, match="phase_switch_yield"):
        validate_balancer_config(BalancerConfig(phase_switch_yield=0.0))


# --- п.4: деление на ноль на допустимых настройках -----------------------------

def test_size_plateau_up_to_range_end_means_flat_sizes():
    targets = build_targets(BalancerConfig(size=SizeTarget(range=(8.0, 24.0), plateau=(8.0, 24.0))))

    shares = targets.axes["size"].shares

    assert shares[0] == pytest.approx(shares[-1])


def test_zero_number_and_punct_line_share_do_not_break_minimum_volume():
    cfg = BalancerConfig()
    cfg.numbers.line_share = 0.0
    cfg.punctuation.line_share = 0.0
    targets = build_targets(cfg)
    reference = BalanceState.empty(targets)
    reference.add(targets.locate(text_features("Счёт 123, итог 45.")))

    requirement = required_lines(reference, targets, tolerance_pp=1.0)

    assert requirement.n_min >= 0


# --- п.5: остаток только в закрытых маской клетках ------------------------------

def test_plan_is_empty_when_the_mask_closes_every_cell():
    targets = build_targets(BalancerConfig())
    selector = Selector(targets, BalanceState.empty(targets), 100)
    shape = tuple(len(targets.axes[a].bins) for a in ("font", "style", "size", "length"))

    specs = plan_specs(selector, targets, np.zeros(shape, dtype=bool), 50, 0.02, random.Random(0))

    assert specs == []  # а не 50 строк «первый шрифт, первый кегль, первая длина»


# --- п.7: мусорные символы ------------------------------------------------------

@pytest.mark.parametrize("text", ["a\x00b", "bad � char", "symbol  font", "bell\x07"])
def test_garbage_characters_are_rejected(text):
    assert reject_reason(text) == "garbage_chars"


def test_ordinary_unicode_text_is_not_garbage():
    assert reject_reason("Ёлка — «ёж» № 5 % + ×") == ""


# --- п.8: одноимённые документы в подпапках одного источника --------------------

def test_discover_keeps_same_named_docs_in_subfolders_apart(tmp_path: Path):
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "doc_001.docx").write_text(sub)

    docs = discover([tmp_path])

    assert len(docs) == 2
    assert {d.subdir for d in docs} == {"a", "b"}


def test_discover_still_pairs_docx_and_pdf_folders(tmp_path: Path):
    (tmp_path / "docx").mkdir()
    (tmp_path / "pdf").mkdir()
    (tmp_path / "docx" / "x.docx").write_text("d")
    (tmp_path / "pdf" / "x.pdf").write_text("p")

    [doc] = discover([tmp_path])

    assert doc.docx and doc.pdf and doc.subdir == ""


def test_ensure_pdfs_reports_conversion_errors_without_crashing(tmp_path: Path, monkeypatch):
    def fail(docx, out_dir, soffice):
        raise RuntimeError("")  # пустое сообщение -- раньше IndexError в обработчике

    monkeypatch.setattr("docgen.balance.sources.convert_docx_to_pdf", fail)
    docx = tmp_path / "x.docx"
    docx.write_text("d")

    pdfs, errors = ensure_pdfs([SourceDoc("x", docx, None)], tmp_path / "pdf", "soffice", 1)

    assert pdfs == [] and len(errors) == 1 and errors[0].startswith("x.docx")


def test_converted_pdfs_of_same_named_docx_go_to_their_subfolders(tmp_path: Path, monkeypatch):
    targets = []

    def fake_convert(docx, out_dir, soffice):
        targets.append(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        pdf = out_dir / (docx.stem + ".pdf")
        pdf.write_text("p")
        return pdf

    monkeypatch.setattr("docgen.balance.sources.convert_docx_to_pdf", fake_convert)
    docs = [SourceDoc("doc", tmp_path / "a.docx", None, "a"), SourceDoc("doc", tmp_path / "b.docx", None, "b")]

    pdfs, _ = ensure_pdfs(docs, tmp_path / "out", "soffice", 2)

    assert len(set(pdfs)) == 2
    assert sorted(p.name for p in targets) == ["a", "b"]


# --- п.9: флаги командной строки ------------------------------------------------

def test_cli_n_lines_goes_through_config_validation(tmp_path: Path):
    from docgen.balance.__main__ import main

    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump({"balancer": {"output_dir": str(tmp_path / "out")}}), encoding="utf-8")

    with pytest.raises(ValueError, match="n_lines"):
        main(["--config", str(config), "--n-lines", "0", "--dry-run"])


def test_cli_rejects_non_positive_parallel(tmp_path: Path):
    from docgen.balance.__main__ import main

    with pytest.raises(SystemExit):
        main(["--config", str(tmp_path / "none.yaml"), "--parallel", "0", "--dry-run"])


def test_cli_dry_run_exit_code(tmp_path: Path):
    from docgen.balance.__main__ import main

    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump({"balancer": {"output_dir": str(tmp_path / "out")}}), encoding="utf-8")

    assert main(["--config", str(config), "--dry-run"]) == 0


# --- п.10: мелочи надёжности ----------------------------------------------------

def test_apportion_with_zero_shares_gives_zeros():
    assert apportion([0.0, 0.0], 5) == [0, 0]
    assert apportion([0.5, 0.5], 0) == [0, 0]


@pytest.mark.parametrize("balancer, message", [
    ({"size": 5}, "must be a mapping"),
    ({"size": {"range": [8]}}, "list of 2 values"),
    ({"size": {"step": 0.25}}, "multiple of 0.1"),
])
def test_config_shape_errors_are_clear(tmp_path: Path, balancer, message):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"balancer": balancer}), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        load_balancer_config(path)


def test_unreadable_batch_summary_does_not_stop_the_run(tmp_path: Path):
    from docgen.balance.run import starting_phase

    (tmp_path / "batches" / "0000").mkdir(parents=True)
    (tmp_path / "batches" / "0000" / "summary.json").write_text(
        json.dumps({"phase": 1, "extracted": 100, "accepted": 50}), encoding="utf-8")
    (tmp_path / "batches" / "0001").mkdir()
    (tmp_path / "batches" / "0001" / "summary.json").write_text('{"phase": 2, "extr', encoding="utf-8")

    run = SimpleNamespace(out_dir=tmp_path, cfg=BalancerConfig())

    assert starting_phase(run) == 1  # битая последняя сводка пропущена, решает предыдущая


def test_state_write_is_atomic(tmp_path: Path):
    targets = build_targets(BalancerConfig())
    path = tmp_path / "balance_state.json"

    BalanceState.empty(targets).write(path, targets)

    assert json.loads(path.read_text(encoding="utf-8"))["n_lines"] == 0
    assert not (tmp_path / "balance_state.json.tmp").exists()
