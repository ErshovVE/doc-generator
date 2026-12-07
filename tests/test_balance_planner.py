from __future__ import annotations

import numpy as np
import pytest

from docgen.balance.config import BalancerConfig
from docgen.balance.feasibility import feasibility_mask, max_chars, usable_width_pt
from docgen.balance.features import LineFeatures, text_features
from docgen.balance.planner import (
    JOINT_AXES,
    generation_shares,
    ipf,
    plan_joint,
    required_lines,
)
from docgen.balance.selector import Selector, apportion
from docgen.balance.state import BalanceState
from docgen.balance.targets import build_targets


def _targets(**overrides):
    return build_targets(BalancerConfig(**overrides))


# --- feasibility -------------------------------------------------------------

def test_usable_width_of_a3_landscape_is_wider_than_a4():
    assert usable_width_pt("A3") > 1100
    assert usable_width_pt("A4") < 800


def test_max_chars_shrinks_with_size_and_monospace():
    width = usable_width_pt("A3")

    assert max_chars("Liberation Serif", "regular", 8.0, width) >= 250
    assert max_chars("Liberation Mono", "regular", 8.0, width) < 250
    assert max_chars("Liberation Serif", "regular", 24.0, width) < 100


def test_feasibility_mask_blocks_long_lines_at_large_sizes():
    targets = _targets()
    axes = targets.axes

    mask = feasibility_mask(targets, "A3")

    assert mask.shape == tuple(len(axes[a].bins) for a in JOINT_AXES)
    font, style = axes["font"].bins.index("Liberation Serif"), axes["style"].bins.index("regular")
    size8, size24 = axes["size"].bins.index("8.0"), axes["size"].bins.index("24.0")
    short, longest = axes["length"].bins.index("1-10"), axes["length"].bins.index("241-250")
    assert mask[font, style, size8, longest]
    assert not mask[font, style, size24, longest]
    assert mask[:, :, :, short].all()
    mono = axes["font"].bins.index("Liberation Mono")
    assert not mask[mono, :, :, longest].any()


def test_unknown_font_falls_back_to_conservative_width():
    width = usable_width_pt("A3")

    assert max_chars("Some Unknown Font", "regular", 10.0, width) <= max_chars("Liberation Sans", "regular", 10.0, width)


# --- IPF ----------------------------------------------------------------------

def test_ipf_matches_marginals_on_unmasked_grid():
    rows, cols = np.array([0.2, 0.8]), np.array([0.5, 0.3, 0.2])

    joint, error = ipf([rows, cols], np.ones((2, 3), dtype=bool))

    assert error < 1e-6
    assert joint.sum(axis=1) == pytest.approx(rows)
    assert joint.sum(axis=0) == pytest.approx(cols)


def test_ipf_respects_mask_and_still_matches_marginals_when_feasible():
    rows, cols = np.array([0.5, 0.5]), np.array([0.5, 0.5])
    mask = np.array([[True, False], [True, True]])

    joint, error = ipf([rows, cols], mask)

    # решение на границе (joint[1, 0] -> 0) -- IPF сходится медленно, но сходится
    assert joint[0, 1] == 0
    assert error < 1e-3
    assert joint[0, 0] == pytest.approx(0.5, abs=1e-3) and joint[1, 1] == pytest.approx(0.5, abs=1e-3)


def test_ipf_reports_error_when_mask_makes_marginals_impossible():
    rows, cols = np.array([0.5, 0.5]), np.array([0.5, 0.5])
    mask = np.array([[True, False], [True, False]])  # второй столбец недостижим

    _, error = ipf([rows, cols], mask)

    assert error > 0.1


def test_plan_joint_on_default_targets_is_reachable_on_a3():
    targets = _targets()
    shares = generation_shares(BalanceState.empty(targets), targets, 10_000)

    plan = plan_joint(shares, targets, feasibility_mask(targets, "A3"))

    assert plan.unreachable == []
    assert plan.max_error_pp < 0.5


def test_plan_joint_names_bins_that_no_cell_can_reach():
    targets = _targets()
    shares = generation_shares(BalanceState.empty(targets), targets, 10_000)

    plan = plan_joint(shares, targets, feasibility_mask(targets, "A4"))

    assert "length 241-250" in plan.unreachable


# --- минимальный объём и доли генерации ---------------------------------------

def _reference(texts):
    targets = _targets()
    state = BalanceState.empty(targets)
    for text in texts:
        state.add(targets.locate(text_features(text)))
    return targets, state


def test_required_lines_is_zero_without_reference():
    targets = _targets()

    requirement = required_lines(BalanceState.empty(targets), targets, tolerance_pp=1.0)

    assert requirement.n_min == 0


def test_required_lines_grows_with_overrepresented_reference_bin():
    # 1000 коротких английских строк без чисел: перебор по length 1-10 и lang en.
    targets, reference = _reference(["short"] * 1000)

    requirement = required_lines(reference, targets, tolerance_pp=1.0)

    length = targets.axes["length"]
    t = length.shares[length.bins.index("1-10")]
    assert requirement.n_min == pytest.approx(1000 / (t + 0.01) - 1000, rel=0.01)
    assert requirement.bottleneck == "length 1-10"


def test_generation_shares_fill_the_reference_deficit():
    targets, reference = _reference(["Hello world"] * 100)  # всё en

    shares = generation_shares(reference, targets, 900)

    lang = dict(zip(targets.axes["lang"].bins, shares["lang"]))
    # итог 1000 строк: ru 475, en 475 (есть 100), none 50
    assert lang["ru"] == pytest.approx(475 / 900)
    assert lang["en"] == pytest.approx(375 / 900)
    assert lang["none"] == pytest.approx(50 / 900)
    assert sum(shares["font"]) == pytest.approx(1.0)  # шрифта у reference нет -> просто цель


# --- отбор строк --------------------------------------------------------------

def _line(**kw):
    base = {"length": 20, "lang": "ru", "number_digits": (), "font": "Carlito", "size": 10.0, "style": "regular"}
    base.update(kw)
    return LineFeatures(**base)


def test_selector_accepts_until_bin_quota_is_full():
    targets = _targets()
    selector = Selector(targets, BalanceState.empty(targets), n_lines=100)
    font_quota = selector.quota("font")[targets.axes["font"].bins.index("Carlito")]

    accepted = sum(selector.offer(targets.locate(_line())) for _ in range(100))

    assert font_quota == 20
    # упирается в самую тесную квоту среди осей этой строки
    assert accepted == min(
        selector.quota(a)[targets.axes[a].bins.index(label)]
        for a, label in [("font", "Carlito"), ("size", "10.0"), ("style", "regular"),
                         ("length", "11-20"), ("lang", "ru"), ("has_number", "no")]
    )
    assert selector.rejections["quota"] == 100 - accepted


def test_selector_rejects_lines_without_pdf_style_or_out_of_range():
    targets = _targets()
    selector = Selector(targets, BalanceState.empty(targets), n_lines=100)

    assert not selector.offer(targets.locate(text_features("no style")))
    assert not selector.offer(targets.locate(_line(font=None)))
    assert not selector.offer(targets.locate(_line(size=30.0)))
    assert selector.rejections == {"unknown": 2, "out_of_range": 1}


def test_selector_is_done_when_a_line_axis_has_no_room_left():
    targets = _targets(fonts=["Carlito"], style={"regular": 1.0, "italic": 0.0, "bold": 0.0, "bold_italic": 0.0})
    selector = Selector(targets, BalanceState.empty(targets), n_lines=3)

    assert not selector.done
    for _ in range(3):
        selector.offer(targets.locate(_line()))

    assert selector.generated.n_lines <= 3
    assert selector.done or selector.generated.n_lines < 3


def test_selector_quota_accounts_for_reference_counts():
    targets, reference = _reference(["Hello world"] * 100)
    selector = Selector(targets, reference, n_lines=900)

    lang = dict(zip(targets.axes["lang"].bins, selector.quota("lang")))

    assert lang == {"ru": 475, "en": 375, "none": 50}


def test_apportion_sums_exactly_to_total():
    assert apportion([0.1] * 10, 3) == [1, 1, 1, 0, 0, 0, 0, 0, 0, 0]
    assert sum(apportion([1 / 3] * 3, 100)) == 100
    assert apportion([0.475, 0.475, 0.05], 1000) == [475, 475, 50]


def test_selector_number_digits_follow_share_not_a_fixed_count():
    targets = _targets()
    selector = Selector(targets, BalanceState.empty(targets), n_lines=10_000)
    digits = targets.axes["number_digits"]

    # потолок бина -- доля от max(план, есть): в начале план (1300 чисел ->
    # 52 на бин) даёт место строке с тремя одинаковыми числами
    many_threes = _line(number_digits=(3, 3, 3), length=15, size=8.0)
    assert selector.offer(targets.locate(many_threes))
    for d in range(1, 26):
        assert selector.offer(targets.locate(_line(number_digits=(d,), length=15, size=8.0 + (d % 5))))
    counts = selector.generated.counts["number_digits"][: len(digits.bins)]
    assert counts == [1, 1, 4] + [1] * 22
    assert sum(selector.remaining("number_digits")) >= 0


def test_selector_item_cap_grows_past_plan_but_keeps_share():
    targets = _targets()
    selector = Selector(targets, BalanceState.empty(targets), n_lines=100)
    three = targets.axes["number_digits"].bins.index("3")
    planned = sum(selector.quota("number_digits"))

    accepted = 0
    for _ in range(200):  # только трёхзначные числа -- бин «3» упирается в свою долю
        accepted += selector.offer(targets.locate(_line(number_digits=(3,), length=15, size=8.0 + (accepted % 9))))

    assert selector.generated.counts["number_digits"][three] <= 0.04 * planned + max(1.0, 0.005 * planned) + 1
