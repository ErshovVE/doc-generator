from __future__ import annotations

import itertools
import math
from pathlib import Path

import pytest
import yaml

from docgen.balance.config import BalancerConfig, load_balancer_config
from docgen.balance.features import LineFeatures, text_features
from docgen.balance.targets import (
    OUT_OF_RANGE,
    TAIL_PLAN_MARGIN,
    build_targets,
    length_label,
    size_label,
)


def test_default_targets_sum_to_one_on_every_axis():
    targets = build_targets(BalancerConfig())

    for axis in targets.axes.values():
        assert sum(axis.shares) == pytest.approx(1.0), axis.name


def test_size_axis_is_flat_on_plateau_and_decays_to_tail_end_weight():
    axis = build_targets(BalancerConfig()).axes["size"]

    assert axis.bins[0] == "8.0" and axis.bins[-1] == "24.0"
    assert len(axis.bins) == 33
    plateau = axis.shares[axis.bins.index("8.0")]
    assert axis.shares[axis.bins.index("14.0")] == pytest.approx(plateau)
    assert axis.shares[axis.bins.index("24.0")] == pytest.approx(0.2 * plateau)
    tail = axis.shares[axis.bins.index("14.5"):]
    assert all(a > b for a, b in itertools.pairwise(tail))


def test_length_axis_marks_plateau_and_tail_bins():
    axis = build_targets(BalancerConfig()).axes["length"]

    assert axis.bins[0] == "1-10" and axis.bins[-1] == "241-250"
    assert axis.bins[axis.plateau_bins[-1]] == "121-130"
    assert axis.bins[axis.tail_bins[0]] == "131-140"
    assert axis.floor == 0.2
    assert axis.shares[axis.tail_bins[-1]] == pytest.approx(0.2 * TAIL_PLAN_MARGIN * axis.shares[0])


def test_style_lang_and_number_axes_follow_config_shares():
    targets = build_targets(BalancerConfig())

    assert dict(zip(targets.axes["style"].bins, targets.axes["style"].shares)) == {
        "regular": 0.40, "italic": 0.25, "bold": 0.25, "bold_italic": 0.10,
    }
    assert dict(zip(targets.axes["lang"].bins, targets.axes["lang"].shares)) == pytest.approx(
        {"ru": 0.475, "en": 0.475, "none": 0.05}
    )
    assert targets.axes["has_number"].shares == pytest.approx((0.10, 0.90))
    digits = targets.axes["number_digits"]
    assert digits.bins == tuple(str(d) for d in range(1, 26))
    assert digits.per == "item"
    assert all(s == pytest.approx(1 / 25) for s in digits.shares)


def test_labels_round_size_to_half_point_and_bin_length_by_ten():
    assert size_label(10.26) == "10.5"
    assert size_label(10.24) == "10.0"
    assert length_label(1, 10) == "1-10"
    assert length_label(10, 10) == "1-10"
    assert length_label(11, 10) == "11-20"


def test_locate_maps_known_features_and_skips_unknown_ones():
    targets = build_targets(BalancerConfig())
    features = text_features("Счёт 40817810099910004312 от 12.05")

    located = targets.locate(features)

    axes = targets.axes
    assert located["lang"] == [axes["lang"].bins.index("ru")]
    assert located["has_number"] == [axes["has_number"].bins.index("yes")]
    assert located["number_digits"] == [
        axes["number_digits"].bins.index("20"), axes["number_digits"].bins.index("2"),
        axes["number_digits"].bins.index("2"),
    ]
    assert located["length"] == [axes["length"].bins.index("31-40")]
    assert located["font"] == [] and located["size"] == [] and located["style"] == []


def test_locate_marks_out_of_range_values():
    targets = build_targets(BalancerConfig())
    features = LineFeatures(length=300, lang="en", number_digits=(30,), font="Carlito", size=30.0, style="bold")

    located = targets.locate(features)

    assert located["length"] == [OUT_OF_RANGE]
    assert located["number_digits"] == [OUT_OF_RANGE]
    assert located["size"] == [OUT_OF_RANGE]
    assert located["font"] == [targets.axes["font"].bins.index("Carlito")]
    assert not targets.in_range(located)


def test_load_balancer_config_overlays_nested_sections(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump({
            "generation": {"n_documents": 3},
            "balancer": {
                "n_lines": 500,
                "fonts": ["Carlito", "PT Serif"],
                "size": {"tail_end_weight": 0.3},
                "numbers": {"line_share": 0.2},
            },
        }),
        encoding="utf-8",
    )

    cfg = load_balancer_config(path)

    assert cfg.n_lines == 500
    assert cfg.fonts == ["Carlito", "PT Serif"]
    assert cfg.size.tail_end_weight == 0.3
    assert cfg.size.step == 0.5  # не заданное — из умолчаний
    assert cfg.numbers.line_share == 0.2
    assert cfg.length.bin == 10


@pytest.mark.parametrize(
    "balancer, message",
    [
        ({"style": {"regular": 0.5, "italic": 0.25, "bold": 0.25, "bold_italic": 0.10}}, "style"),
        ({"lang": {"ru": 0.5, "en": 0.5}}, "lang"),
        ({"fonts": []}, "fonts"),
        ({"fonts": ["Carlito", "Carlito"]}, "fonts"),
        ({"tolerance_pp": 5.0, "hard_limit_pp": 3.0}, "tolerance_pp"),
        ({"size": {"plateau": [8, 30]}}, "size.plateau"),
        ({"unknown_key": 1}, "unknown_key"),
    ],
)
def test_load_balancer_config_rejects_invalid_values(tmp_path: Path, balancer, message):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"balancer": balancer}), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        load_balancer_config(path)


def test_size_tail_decay_is_exponential():
    axis = build_targets(BalancerConfig()).axes["size"]
    plateau = axis.shares[0]

    share_19 = axis.shares[axis.bins.index("19.0")]

    assert share_19 / plateau == pytest.approx(math.exp(-math.log(5) * 0.5))
