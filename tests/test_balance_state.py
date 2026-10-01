from __future__ import annotations

import json
from pathlib import Path

import pytest

from docgen.balance.config import BalancerConfig
from docgen.balance.features import LineFeatures, text_features
from docgen.balance.reference import load_reference
from docgen.balance.state import BalanceState, evaluate
from docgen.balance.targets import build_targets

FAMILIES = BalancerConfig().fonts


def _targets(**overrides):
    return build_targets(BalancerConfig(**overrides))


def test_add_counts_known_axes_and_lines():
    targets = _targets()
    state = BalanceState.empty(targets)

    state.add(targets.locate(text_features("Привет 42")))
    state.add(targets.locate(LineFeatures(length=5, lang="en", number_digits=(), font="Carlito", size=9.0,
                                          style="bold")))

    assert state.n_lines == 2
    assert state.known("lang") == 2
    assert state.known("font") == 1
    assert state.known("number_digits") == 1  # одно число на две строки
    assert state.shares("lang")[targets.axes["lang"].bins.index("ru")] == pytest.approx(0.5)


def test_state_json_roundtrip(tmp_path: Path):
    targets = _targets()
    state = BalanceState.empty(targets)
    state.add(targets.locate(text_features("Hello 2024")))
    path = tmp_path / "balance_state.json"

    state.write(path, targets)
    loaded = BalanceState.read(path, targets)

    assert loaded.n_lines == 1
    assert loaded.counts == state.counts


def test_state_json_rejects_different_bins(tmp_path: Path):
    path = tmp_path / "balance_state.json"
    BalanceState.empty(_targets()).write(path, _targets())

    with pytest.raises(ValueError, match="font"):
        BalanceState.read(path, _targets(fonts=["Carlito"]))


def _fill_to_target(targets, n):
    """Состояние, где на каждой оси счётчики ровно равны цели × n."""
    state = BalanceState.empty(targets)
    for name, axis in targets.axes.items():
        state.counts[name] = [round(s * n) for s in axis.shares] + [0]
    state.n_lines = n
    return state


def test_evaluate_passes_exact_target():
    targets = _targets()

    report = evaluate(_fill_to_target(targets, 100_000), targets, tolerance_pp=1.0, hard_limit_pp=3.0)

    assert all(axis.status == "ok" for axis in report), [(a.axis, a.status, a.max_dev_pp) for a in report]


def test_evaluate_grades_deviation_by_tolerance_and_hard_limit():
    targets = _targets()
    state = _fill_to_target(targets, 1000)
    ru, en = targets.axes["lang"].bins.index("ru"), targets.axes["lang"].bins.index("en")

    state.counts["lang"][ru] += 20  # +2 п.п. → warn
    state.counts["lang"][en] -= 20
    warn = {a.axis: a for a in evaluate(state, targets, tolerance_pp=1.0, hard_limit_pp=3.0)}
    state.counts["lang"][ru] += 30  # +5 п.п. → fail
    state.counts["lang"][en] -= 30
    fail = {a.axis: a for a in evaluate(state, targets, tolerance_pp=1.0, hard_limit_pp=3.0)}

    assert warn["lang"].status == "warn"
    assert fail["lang"].status == "fail"
    assert fail["lang"].max_dev_pp == pytest.approx(5.0, abs=0.1)


def test_evaluate_length_allows_tail_hump_but_not_dip_below_floor():
    targets = _targets()
    axis = targets.axes["length"]
    plateau = [100] * len(axis.plateau_bins)

    hump = BalanceState.empty(targets)
    hump.counts["length"] = plateau + [60] * len(axis.tail_bins) + [0]
    hump.counts["length"][axis.tail_bins[5]] = 150  # горб в хвосте — можно
    dip = BalanceState.empty(targets)
    dip.counts["length"] = plateau + [60] * len(axis.tail_bins) + [0]
    dip.counts["length"][axis.tail_bins[-1]] = 15  # 15 % от плато — нельзя

    ok = {a.axis: a for a in evaluate(hump, targets, 1.0, 3.0)}["length"]
    bad = {a.axis: a for a in evaluate(dip, targets, 1.0, 3.0)}["length"]

    assert ok.status == "ok"
    assert bad.status == "fail"
    assert "241-250" in bad.note


def test_evaluate_reports_empty_axes():
    targets = _targets()

    report = {a.axis: a for a in evaluate(BalanceState.empty(targets), targets, 1.0, 3.0)}

    assert report["font"].status == "empty"


def test_load_reference_tsv_counts_text_axes_only(tmp_path: Path):
    path = tmp_path / "dataset.tsv"
    path.write_text(
        "crops/0/a.webp\tПривет 12\ncrops/0/b.webp\tHello\twith tab\n\ncrops/0/c.webp\t15.03.2024\n",
        encoding="utf-8",
    )
    targets = _targets()

    state = load_reference(path, targets)

    assert state.n_lines == 3
    assert state.known("lang") == 3
    assert state.known("font") == 0 and state.known("size") == 0 and state.known("style") == 0
    lang = dict(zip(targets.axes["lang"].bins, state.counts["lang"]))
    assert lang == {"ru": 1, "en": 1, "none": 1}
    length = targets.axes["length"]
    assert state.counts["length"][length.bins.index("11-20")] == 1  # "Hello\twith tab" — таб внутри текста


def test_load_reference_json_is_previous_state(tmp_path: Path):
    targets = _targets()
    previous = BalanceState.empty(targets)
    previous.add(targets.locate(text_features("Hello")))
    path = tmp_path / "balance_state.json"
    previous.write(path, targets)

    assert load_reference(path, targets).counts == previous.counts


def test_load_reference_rejects_malformed_tsv(tmp_path: Path):
    path = tmp_path / "dataset.tsv"
    path.write_text("no tab here\n", encoding="utf-8")

    with pytest.raises(ValueError, match="line 1"):
        load_reference(path, _targets())


def test_state_file_is_plain_json(tmp_path: Path):
    targets = _targets()
    path = tmp_path / "s.json"
    BalanceState.empty(targets).write(path, targets)

    data = json.loads(path.read_text(encoding="utf-8"))

    assert set(data) >= {"version", "n_lines", "axes"}
    assert data["axes"]["style"]["bins"] == ["regular", "italic", "bold", "bold_italic"]


def test_load_reference_ignores_crop_size_columns(tmp_path: Path):
    path = tmp_path / "good.txt"
    path.write_text("crops/0/a.webp\tПривет 12\t60\t20\ncrops/0/b.webp\tHello\n", encoding="utf-8")
    targets = _targets()

    state = load_reference(path, targets)

    length = targets.axes["length"]
    assert state.counts["length"][length.bins.index("1-10")] == 2  # "Привет 12" -- 9 символов, без "\t60\t20"
    assert "6" not in state.chars and "0" not in state.chars


def test_append_crop_size_config_is_validated():
    from docgen.balance.config import validate_balancer_config

    validate_balancer_config(BalancerConfig(append_crop_size=True))
    with pytest.raises(ValueError, match="append_crop_size"):
        validate_balancer_config(BalancerConfig(append_crop_size="yes"))
