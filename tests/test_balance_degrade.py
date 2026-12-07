"""balancer.degrade: связка балансировщика со слоем порчи ocr_markup (backend/degrade.py).

Сама порча и проверка читаемости строки тестируются в ocr_markup; здесь -- конфиг, вызов на
странице, счётчики и один сквозной прогон с настоящим ocr_markup."""
from __future__ import annotations

import random
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from docgen.balance import extract as extract_module
from docgen.balance.config import (
    BalancerConfig,
    DegradeTarget,
    validate_balancer_config,
)

OCR_MARKUP = Path(__file__).resolve().parents[2] / "ocr_markup"
HAS_OCR_MARKUP = (OCR_MARKUP / "backend" / "degrade.py").exists()


class _GeometryChanged(ValueError):
    pass


def _line() -> np.ndarray:
    image = np.full((40, 300, 3), 255, np.uint8)
    for x in range(10, 290, 12):
        image[8:32, x:x + 4] = 0
    return image


def _fake_layer(degraded_page, choice=True):
    """Подделка backend.degrade: maybe_degrade_page берёт из rng столько же, сколько настоящий."""
    def maybe_degrade_page(image, options, rng):
        rng.random()
        rng.getrandbits(32)
        return degraded_page(image)

    return SimpleNamespace(
        DegradeOptions=lambda page_share, min_contrast: SimpleNamespace(page_share=page_share, effects={}),
        maybe_degrade_page=maybe_degrade_page,
        choose_crop=lambda clean, noisy, min_contrast: None if np.array_equal(clean, noisy) else choice,
        GeometryChangedError=_GeometryChanged,
        effects_errors=lambda effects: [],
    )


def _fake_extract():
    box = [[0, 0], [300, 0], [300, 40], [0, 40]]
    style = SimpleNamespace(font_name="Carlito-Regular", font_size=12.0, bold=False, italic=False)
    line = SimpleNamespace(text="Hello world", box=box, style=style)
    return SimpleNamespace(render_page=lambda page, dpi: _line(),
                           extract_page_text_lines=lambda page, width, height, rng=None: [line])


def _candidates(monkeypatch, layer, degrade=None, rng=None):
    if degrade is None:
        degrade = DegradeTarget(page_share=1.0)
    monkeypatch.setattr(extract_module, "_degrade_layer", layer)
    rejected: Counter = Counter()
    found = extract_module.page_candidates(None, 0, _fake_extract(), ["Carlito"], rng or random.Random(0),
                                           rejected, degrade)
    return found, rejected


def _noisy(image):
    return np.clip(image.astype(int) - 12, 0, 255).astype(np.uint8)


# --- вызов на странице --------------------------------------------------------

def test_degradation_off_does_not_touch_rng_or_crops(monkeypatch):
    rng = random.Random(5)
    state = rng.getstate()
    found, rejected = _candidates(monkeypatch, None, DegradeTarget(), rng)
    assert rng.getstate() == state  # прогоны без порчи не меняются
    assert not found[0].degraded and np.array_equal(found[0].crop, _line()) and not rejected


def test_crop_comes_from_degraded_page_when_legible(monkeypatch):
    found, rejected = _candidates(monkeypatch, _fake_layer(_noisy))
    assert found[0].degraded and np.array_equal(found[0].crop, _noisy(_line())) and not rejected


def test_untouched_line_is_not_flagged_degraded(monkeypatch):
    found, rejected = _candidates(monkeypatch, _fake_layer(lambda image: image.copy()))
    assert not found[0].degraded and not rejected


def test_illegible_line_keeps_clean_crop(monkeypatch):
    found, rejected = _candidates(monkeypatch, _fake_layer(_noisy, choice=False))
    assert not found[0].degraded and np.array_equal(found[0].crop, _line())
    assert rejected == {"degrade_illegible_kept_clean": 1}


def test_augraphy_crash_keeps_page_clean_but_geometry_error_stops(monkeypatch):
    def crash(image):
        raise RuntimeError("numba typing failed")

    found, rejected = _candidates(monkeypatch, _fake_layer(crash))
    assert not found[0].degraded and rejected == {"degrade_failed_pages": 1}

    def resize(image):
        raise _GeometryChanged("changed")

    with pytest.raises(_GeometryChanged):
        _candidates(monkeypatch, _fake_layer(resize))


# --- конфиг и проверка после загрузки ocr_markup ------------------------------

def _config_error(degrade: DegradeTarget) -> str:
    with pytest.raises(ValueError) as error:
        validate_balancer_config(BalancerConfig(degrade=degrade))
    return str(error.value)


def test_degrade_is_off_by_default_and_valid():
    validate_balancer_config(BalancerConfig())
    assert BalancerConfig().degrade.page_share == 0.0


def test_config_checks_numbers_and_effects_shape():
    assert "degrade.page_share" in _config_error(DegradeTarget(page_share=1.5))
    assert "degrade.page_share" in _config_error(DegradeTarget(page_share=True))
    assert "degrade.min_contrast" in _config_error(DegradeTarget(min_contrast=-1))
    assert "degrade.effects" in _config_error(DegradeTarget(effects=["Jpeg"]))


def test_check_degrade_effects_needs_the_ocr_markup_layer(monkeypatch):
    monkeypatch.setattr(extract_module, "_degrade_layer", None)
    assert extract_module.check_degrade_effects(DegradeTarget()) == []  # выключено -- слой не нужен
    assert "backend/degrade.py" in extract_module.check_degrade_effects(DegradeTarget(page_share=0.5))[0]

    layer = _fake_layer(_noisy)
    layer.effects_errors = lambda effects: ["нет такого эффекта Augraphy: 'Nope'"]
    monkeypatch.setattr(extract_module, "_degrade_layer", layer)
    assert extract_module.check_degrade_effects(DegradeTarget(page_share=0.5)) == [
        "balancer.degrade.effects: нет такого эффекта Augraphy: 'Nope'"]


def test_degrade_counters_are_not_rejections():
    from docgen.balance.run import rejections

    run = SimpleNamespace(selector=SimpleNamespace(rejections=Counter({"quota": 2})),
                          rejected=Counter({"filler": 1, "degrade_illegible_kept_clean": 5}))
    assert rejections(run) == {"quota": 2, "filler": 1}


# --- настоящий ocr_markup ------------------------------------------------------

@pytest.mark.skipif(not HAS_OCR_MARKUP, reason="ocr_markup with backend/degrade.py not checked out")
def test_pdf_candidates_with_the_real_ocr_markup_layer(tmp_path: Path):
    pytest.importorskip("augraphy")
    from test_balance_pipeline import _styled_pdf

    from docgen.balance.extract import (
        check_degrade_effects,
        load_pdf_extract,
        pdf_candidates,
    )

    pdf_path = tmp_path / "doc.pdf"
    pdf_path.write_bytes(_styled_pdf([("Bold line 2024", "Carlito-Bold", 12, 340),
                                      ("Second line", "Carlito-Regular", 12, 280)]))
    extract = load_pdf_extract(str(OCR_MARKUP))
    jpeg_only = DegradeTarget(page_share=1.0, effects={
        "post": [{"name": "Jpeg", "p": 1.0, "params": {"quality_range": [30, 40]}}]})
    assert check_degrade_effects(jpeg_only) == []
    assert check_degrade_effects(DegradeTarget(page_share=0.5)) == []  # набор по умолчанию ocr_markup собирается

    clean = list(pdf_candidates(pdf_path, extract, ["Carlito"], random.Random(0), Counter()))
    noisy = list(pdf_candidates(pdf_path, extract, ["Carlito"], random.Random(0), Counter(), jpeg_only))

    assert [c.text for c in noisy] == [c.text for c in clean]
    assert not any(c.degraded for c in clean)
    assert all(c.degraded and c.crop.size > 0 for c in noisy)
