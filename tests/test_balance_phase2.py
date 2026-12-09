from __future__ import annotations

import json
import random
from collections import Counter
from pathlib import Path

import pytest
from docx import Document

from docgen.balance.config import BalancerConfig
from docgen.balance.feasibility import feasibility_mask
from docgen.balance.features import text_features
from docgen.balance.line_pages import build_line_docs, estimate_width_pt, page_class
from docgen.balance.line_plan import LineSpec, plan_specs
from docgen.balance.line_text import TextSource, make_text
from docgen.balance.selector import Selector
from docgen.balance.state import BalanceState
from docgen.balance.targets import build_targets


def _selector(n_lines=2000):
    targets = build_targets(BalancerConfig())
    return targets, Selector(targets, BalanceState.empty(targets), n_lines)


def _spec(**kw):
    base = {"font": "Carlito", "style": "regular", "size": 10.0, "length": (31, 40), "lang": "ru", "digits": None,
                "underline": False}
    base.update(kw)
    return LineSpec(**base)


# --- план --------------------------------------------------------------------

def test_plan_specs_follow_remaining_marginals():
    targets, selector = _selector()

    specs = plan_specs(selector, targets, feasibility_mask(targets, "A3"), 2000, 0.02, random.Random(0))

    assert len(specs) == 2000
    fonts = Counter(s.font for s in specs)
    assert set(fonts) == set(targets.axes["font"].bins)
    assert all(count == pytest.approx(400, abs=2) for count in fonts.values())
    langs = Counter(s.lang for s in specs)
    assert langs["none"] == 100
    assert langs["ru"] == pytest.approx(950, abs=1) and langs["en"] == pytest.approx(950, abs=1)


def test_plan_specs_give_none_lang_to_the_shortest_lines():
    targets, selector = _selector()

    specs = plan_specs(selector, targets, feasibility_mask(targets, "A3"), 2000, 0.02, random.Random(0))

    longest_none = max(s.length[1] for s in specs if s.lang == "none")
    shortest_letters = sorted(s.length[1] for s in specs if s.lang != "none")
    assert longest_none <= shortest_letters[len(shortest_letters) // 10]


def test_plan_specs_only_use_feasible_cells():
    targets, selector = _selector()
    mask = feasibility_mask(targets, "A3")
    axes = targets.axes

    specs = plan_specs(selector, targets, mask, 2000, 0.02, random.Random(1))

    for s in specs:
        cell = (axes["font"].bins.index(s.font), axes["style"].bins.index(s.style),
                axes["size"].bins.index(f"{s.size:.1f}"), axes["length"].bins.index(f"{s.length[0]}-{s.length[1]}"))
        assert mask[cell]


def test_numbered_lines_have_room_for_their_number():
    targets, selector = _selector()

    specs = plan_specs(selector, targets, feasibility_mask(targets, "A3"), 2000, 0.02, random.Random(2))

    numbered = [s for s in specs if s.digits]
    assert numbered
    assert all(s.digits <= s.length[1] - 2 and s.lang != "none" for s in numbered)


# --- текст -------------------------------------------------------------------

@pytest.mark.parametrize("lang", ["ru", "en"])
@pytest.mark.parametrize("length", [(1, 10), (41, 50), (121, 130), (241, 250)])
def test_letter_lines_fit_bin_and_language(lang, length):
    rng = random.Random(3)
    source = TextSource(3)

    for _ in range(20):
        text = make_text(_spec(lang=lang, length=length), source, [1 / 25] * 25, rng)
        features = text_features(text)
        assert length[0] <= features.length <= length[1]
        assert features.lang == lang
        assert features.number_digits == ()


def test_letter_line_carries_its_number_as_a_separate_word():
    rng = random.Random(4)

    text = make_text(_spec(digits=20, length=(51, 60)), TextSource(4), [1 / 25] * 25, rng)

    assert 20 in text_features(text).number_digits
    assert 51 <= len(text) <= 60


@pytest.mark.parametrize("length", [(1, 10), (71, 80), (241, 250)])
def test_numeric_lines_have_no_letters_and_fit_bin(length):
    rng = random.Random(5)

    for _ in range(20):
        text = make_text(_spec(lang="none", length=length), TextSource(5), [1 / 25] * 25, rng)
        features = text_features(text)
        assert features.lang == "none"
        assert features.has_number
        assert length[0] <= features.length <= length[1]


# --- страницы ----------------------------------------------------------------

def test_page_class_picks_smallest_sheet_that_fits():
    assert page_class(300, "A3") == ("A4", "portrait")
    assert page_class(600, "A3") == ("A4", "landscape")
    assert page_class(700, "A3") == ("A3", "landscape")  # A4 альбомная -- только с запасом 15 %
    assert page_class(1000, "A3") == ("A3", "landscape")
    assert page_class(1000, "A4") is None
    assert page_class(5000, "A3") is None


def test_build_line_docs_one_paragraph_per_line_with_exact_style(tmp_path: Path):
    lines = [
        (_spec(font="PT Serif", style="bold_italic", size=12.5, underline=True), "Короткая строка"),
        (_spec(font="Carlito", size=8.0, length=(241, 250)), "w" * 60 + " " + "x" * 60 + " " + "y" * 60),
    ]

    paths, skipped, deferred = build_line_docs(lines, tmp_path, 7, "A3", [], random.Random(0), max_pages=50)

    assert skipped == 0 and deferred == 0
    texts = {}
    for path in paths:
        doc = Document(str(path))
        for p in doc.paragraphs:
            run = p.runs[0]
            assert len(p.runs) == 1
            texts[p.text] = (run.font.name, run.font.size.pt, run.font.bold, run.font.italic, run.font.underline)
    assert texts["Короткая строка"] == ("PT Serif", 12.5, True, True, True)
    assert [p.name for p in paths] == ["0007_lines_A3_landscape.docx"]  # весь пакет -- один документ


def test_estimate_width_uses_measured_char_width():
    spec = _spec(font="Liberation Mono", size=10.0)

    assert estimate_width_pt("a" * 100, spec) == pytest.approx(100 * 0.608 * 10)


# --- продолжение с нужной фазы ------------------------------------------------

def test_starting_phase_follows_last_batch_summary(tmp_path: Path):
    from types import SimpleNamespace

    from docgen.balance.run import starting_phase

    run = SimpleNamespace(out_dir=tmp_path, cfg=BalancerConfig())
    assert starting_phase(run) == 1

    (tmp_path / "batches" / "0000").mkdir(parents=True)
    (tmp_path / "batches" / "0000" / "summary.json").write_text(json.dumps(
        {"phase": 1, "extracted": 1000, "accepted": 500}))
    assert starting_phase(run) == 1

    (tmp_path / "batches" / "0001").mkdir()
    (tmp_path / "batches" / "0001" / "summary.json").write_text(json.dumps(
        {"phase": 1, "extracted": 1000, "accepted": 30}))
    assert starting_phase(run) == 2


def test_build_line_docs_keeps_within_page_limit_and_defers_the_rest(tmp_path: Path):
    from docgen.balance.line_pages import fit_pages

    lines = [(_spec(size=24.0), "Строка крупным кеглем")] * 200  # ~34 pt на строку, ~22 строки на лист A3

    per_two_pages = fit_pages(lines, ("A3", "landscape"), 2)
    paths, skipped, deferred = build_line_docs(lines, tmp_path, 1, "A3", [], random.Random(0), max_pages=2)

    assert 30 < per_two_pages < 60
    assert deferred == 200 - per_two_pages and skipped == 0
    assert len(Document(str(paths[0])).paragraphs) == per_two_pages


def test_build_line_docs_uses_a4_landscape_when_a3_not_allowed(tmp_path: Path):
    paths, _, _ = build_line_docs([(_spec(), "Строка")], tmp_path, 3, "A4", [], random.Random(0), max_pages=50)

    assert paths[0].name == "0003_lines_A4_landscape.docx"


def test_build_line_docs_chunks_packages_over_the_lo_safe_limit(tmp_path: Path):
    from docgen.balance.line_pages import _MAX_LINES_PER_DOC

    lines = [(_spec(size=10.0), "Строка") for _ in range(_MAX_LINES_PER_DOC + 50)]

    paths, skipped, deferred = build_line_docs(lines, tmp_path, 9, "A3", [], random.Random(0), max_pages=10_000)

    assert skipped == 0 and deferred == 0
    assert [p.name for p in paths] == [
        "0009_0_lines_A3_landscape.docx", "0009_1_lines_A3_landscape.docx"]
    total = sum(len(Document(str(p)).paragraphs) for p in paths)
    assert total == _MAX_LINES_PER_DOC + 50


def test_pair_marks_are_ordered_once_and_quotes_count_double():
    from docgen.balance.line_plan import _order_weights

    labels = ("(", ")", '"', ",")
    weights = _order_weights([100, 120, 100, 100], labels)
    assert weights == [110.0, 0.0, 50.0, 100.0]  # пара -- один заказ, кавычка -- два символа


def test_number_marks_only_go_to_lines_with_a_number():
    import random

    from docgen.balance.line_plan import _draw_marks

    labels = (",", "№", "%")
    rng = random.Random(1)
    for _ in range(50):
        assert not set(_draw_marks([1, 1, 1], labels, 3, False, rng)) & {"№", "%"}
    assert _draw_marks([1, 1, 1], labels, 2, True, rng)[0] in ("№", "%")


def test_numeric_line_carries_only_ordered_number_marks():
    import random

    from docgen.balance.line_plan import LineSpec
    from docgen.balance.line_text import _numeric_line, make_text

    rng = random.Random(3)
    plain = LineSpec("Carlito", "regular", 10.0, (10, 30), "none", None, False)
    marked = LineSpec("Carlito", "regular", 10.0, (10, 30), "none", None, False, marks=("№", "%"))
    for _ in range(100):
        assert not set(_numeric_line(plain, [1.0] * 8, rng)) - set("0123456789 ")  # без знаков в плане -- без знаков
        text = make_text(marked, None, [1.0] * 8, rng)  # как в фазе 2: с повторными попытками
        assert text is not None and 10 <= len(text) <= 30
        assert set(text) <= set("0123456789 №%") and set(text) & set("№%")  # только заказанные знаки, хоть один


def test_marks_are_spread_by_target_when_remaining_is_smaller_than_lines():
    import random
    from collections import Counter

    from docgen.balance import line_plan
    from docgen.balance.config import BalancerConfig
    from docgen.balance.feasibility import feasibility_mask
    from docgen.balance.selector import Selector
    from docgen.balance.state import BalanceState
    from docgen.balance.targets import build_targets

    cfg = BalancerConfig(n_lines=2000)
    targets = build_targets(cfg)
    selector = Selector(targets, BalanceState.empty(targets), cfg.n_lines, cfg.tolerance_pp)
    # остаток знаков меньше числа строк со знаками, и тот сосредоточен в трёх бинах
    labels = targets.axes["punct_mark"].bins
    few = [100 if m in (".", ",", ":") else 0 for m in labels]
    selector.remaining = lambda axis, _o=selector.remaining: few if axis == "punct_mark" else _o(axis)
    specs = line_plan.plan_specs(selector, targets, feasibility_mask(targets, cfg.max_page), 1000, 0.0,
                                 random.Random(5))
    drawn = Counter(m for spec in specs for m in spec.marks)
    assert len(drawn) > 10 and max(drawn.values()) < 0.5 * sum(drawn.values())


def test_selector_remembers_bins_that_reject_lines_and_stop_diagnostics_names_them():
    from docgen.balance.config import BalancerConfig
    from docgen.balance.run import stop_diagnostics
    from docgen.balance.selector import Selector
    from docgen.balance.state import BalanceState
    from docgen.balance.targets import build_targets

    cfg = BalancerConfig(n_lines=100)
    targets = build_targets(cfg)
    selector = Selector(targets, BalanceState.empty(targets), cfg.n_lines, cfg.tolerance_pp)
    located = {axis: [0] for axis in targets.axes}
    located["font"], located["size"], located["style"] = [0], [0], [0]
    while selector.offer(located):
        pass
    assert selector.blocked_bins
    assert "bins that rejected most in the last batch" in stop_diagnostics(type("R", (), {"selector": selector})())
