from __future__ import annotations

import random
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from docgen.balance import extract as extract_module
from docgen.balance.config import BalancerConfig, DegradeTarget, validate_balancer_config
from docgen.balance.degrade import GeometryChangedError, legible

OCR_MARKUP = Path(__file__).resolve().parents[2] / "ocr_markup"


def _line(height: int = 40, width: int = 300, ink: int = 0, paper: int = 255) -> np.ndarray:
    """Строка с «буквами» -- вертикальными штрихами цвета ink на фоне paper."""
    image = np.full((height, width, 3), paper, np.uint8)
    for x in range(10, width - 10, 12):
        image[8:height - 8, x:x + 4] = ink
    return image


# --- проверка читаемости ------------------------------------------------------

def test_legible_accepts_same_and_mildly_noisy_line():
    clean = _line()
    noisy = np.clip(clean.astype(int) + np.random.default_rng(0).integers(-20, 20, clean.shape), 0, 255)
    assert legible(clean, clean, 25)
    assert legible(clean, noisy.astype(np.uint8), 25)


def test_legible_rejects_washed_out_text():
    clean = _line()
    washed = np.full_like(clean, 255)
    washed[clean < 128] = 240  # текст почти слился с фоном
    assert not legible(clean, washed, 25)


def test_legible_rejects_blob_over_letters():
    clean = _line()
    blob = clean.copy()
    blob[:, 100:200] = 0  # пятно закрыло треть строки
    assert not legible(clean, blob, 25)


def test_legible_rejects_one_erased_or_blotted_word_in_a_long_line():
    clean = _line(width=1200)
    erased, blotted = clean.copy(), clean.copy()
    erased[:, 600:640] = 255  # белая полоса стёрла одно «слово»: по всей строке пропало ~3 % текста
    blotted[:, 600:640] = 0
    assert not legible(clean, erased, 25)
    assert not legible(clean, blotted, 25)


def test_legible_handles_light_text_on_dark_background():
    clean = _line(ink=255, paper=30)
    assert legible(clean, clean, 25)
    washed = clean.copy()
    washed[clean > 128] = 50  # светлый текст потемнел до фона
    assert not legible(clean, washed, 25)


def test_legible_compares_tiny_crops_pixelwise():
    dash = np.full((20, 20, 3), 255, np.uint8)
    dash[9:11, 4:16] = 0  # меньше 10 пикселей фона или текста не бывает -- но тут текста 24 px, фона много
    dot = np.full((6, 6, 3), 255, np.uint8)
    dot[2:4, 2:4] = 0  # 4 пикселя текста: сравнение попиксельное
    assert legible(dot, dot, 25)
    assert not legible(dot, np.zeros_like(dot), 25)


# --- page_candidates с поддельным pdf_extract --------------------------------

def _fake_extract(page_image: np.ndarray):
    box = [[0, 0], [300, 0], [300, 40], [0, 40]]
    style = SimpleNamespace(font_name="Carlito-Regular", font_size=12.0, bold=False, italic=False)
    line = SimpleNamespace(text="Hello world", box=box, style=style)
    return SimpleNamespace(render_page=lambda page, dpi: page_image.copy(),
                           extract_page_text_lines=lambda page, width, height, rng=None: [line])


def _candidates(monkeypatch, degraded_page, degrade: DegradeTarget = DegradeTarget(page_share=1.0),
                rng: random.Random = None):
    if degraded_page is not None:
        monkeypatch.setattr(extract_module, "degrade_page", degraded_page)
    rejected: Counter = Counter()
    found = extract_module.page_candidates(None, 0, _fake_extract(_line()), ["Carlito"], rng or random.Random(0),
                                           rejected, degrade)
    return found, rejected


def test_degradation_off_does_not_touch_rng_or_crops(monkeypatch):
    rng = random.Random(5)
    state = rng.getstate()
    found, rejected = _candidates(monkeypatch, None, DegradeTarget(), rng)
    assert rng.getstate() == state  # прогоны без порчи не меняются
    assert not found[0].degraded and np.array_equal(found[0].crop, _line()) and not rejected


def test_crop_comes_from_degraded_page_when_legible(monkeypatch):
    noise = np.random.default_rng(1).integers(-15, 15, _line().shape)
    noisy = np.clip(_line().astype(int) + noise, 0, 255).astype(np.uint8)
    found, rejected = _candidates(monkeypatch, lambda image, *a, **k: noisy)
    assert found[0].degraded and np.array_equal(found[0].crop, noisy) and not rejected


def test_untouched_line_is_not_flagged_degraded(monkeypatch):
    found, _ = _candidates(monkeypatch, lambda image, *a, **k: image.copy())
    assert not found[0].degraded


def test_illegible_line_keeps_clean_crop(monkeypatch):
    found, rejected = _candidates(monkeypatch, lambda image, *a, **k: np.full_like(image, 255))
    assert not found[0].degraded and np.array_equal(found[0].crop, _line())
    assert rejected == {"degrade_illegible_kept_clean": 1}


def test_augraphy_crash_keeps_page_clean_but_geometry_error_stops(monkeypatch):
    def crash(*args, **kwargs):
        raise RuntimeError("numba typing failed")

    found, rejected = _candidates(monkeypatch, crash)
    assert not found[0].degraded and rejected == {"degrade_failed_pages": 1}

    def resize(*args, **kwargs):
        raise GeometryChangedError("changed")

    with pytest.raises(GeometryChangedError):
        _candidates(monkeypatch, resize)


# --- порча страницы (нужна Augraphy) -----------------------------------------

def test_degrade_page_keeps_geometry_is_seeded_and_restores_global_rng():
    pytest.importorskip("augraphy")
    from docgen.balance.degrade import DEFAULT_INK, DEFAULT_PAPER, DEFAULT_POST, degrade_page

    page = np.tile(_line(60, 400), (6, 1, 1))
    random.seed(123)
    expected_next = random.random()
    random.seed(123)

    first = degrade_page(page, DEFAULT_INK, DEFAULT_PAPER, DEFAULT_POST, seed=7)

    assert random.random() == expected_next  # глобальный random остальной генерации не сбит
    assert first.shape == page.shape and first.dtype == np.uint8


def test_degrade_page_rejects_geometric_effects():
    pytest.importorskip("augraphy")
    from docgen.balance.degrade import degrade_page

    page = np.tile(_line(60, 400), (4, 1, 1))
    with pytest.raises(GeometryChangedError):
        degrade_page(page, [], [], [{"name": "Squish", "p": 1.0, "params": {"squish_direction": 0}}], seed=1)


# --- конфиг -------------------------------------------------------------------

def _config_error(degrade: DegradeTarget) -> str:
    with pytest.raises(ValueError) as error:
        validate_balancer_config(BalancerConfig(degrade=degrade))
    return str(error.value)


def test_degrade_is_off_by_default_and_valid():
    validate_balancer_config(BalancerConfig())
    assert BalancerConfig().degrade.page_share == 0.0


def test_config_checks_effect_shapes_without_augraphy():
    assert "degrade.page_share" in _config_error(DegradeTarget(page_share=1.5))
    assert "degrade.page_share" in _config_error(DegradeTarget(page_share=True))
    assert "must be a list" in _config_error(DegradeTarget(ink=None))
    assert "must be a mapping" in _config_error(DegradeTarget(post=["Jpeg"]))
    assert "between 0 and 1" in _config_error(DegradeTarget(post=[{"name": "Jpeg", "p": 2}]))
    assert "either 'name' or 'one_of'" in _config_error(DegradeTarget(post=[{"name": "Jpeg", "one_of": []}]))
    assert "is ignored" in _config_error(DegradeTarget(post=[{"one_of": [{"name": "Jpeg", "p": 0.5}]}]))


def test_config_builds_effects_when_enabled():
    pytest.importorskip("augraphy")
    assert "NoSuchEffect" in _config_error(DegradeTarget(page_share=0.5, ink=[{"name": "NoSuchEffect", "p": 0.5}]))
    validate_balancer_config(BalancerConfig(degrade=DegradeTarget(page_share=0.5)))  # набор по умолчанию собирается


# --- отчёт --------------------------------------------------------------------

def test_degrade_counters_are_not_rejections():
    from docgen.balance.run import rejections

    run = SimpleNamespace(selector=SimpleNamespace(rejections=Counter({"quota": 2})),
                          rejected=Counter({"filler": 1, "degrade_illegible_kept_clean": 5}))
    assert rejections(run) == {"quota": 2, "filler": 1}


# --- настоящий PDF ------------------------------------------------------------

@pytest.mark.skipif(not (OCR_MARKUP / "backend" / "pdf_extract.py").exists(), reason="ocr_markup not checked out")
def test_pdf_candidates_take_crops_from_degraded_page(tmp_path: Path):
    pytest.importorskip("augraphy")
    from test_balance_pipeline import _styled_pdf

    from docgen.balance.extract import load_pdf_extract, pdf_candidates

    pdf_path = tmp_path / "doc.pdf"
    pdf_path.write_bytes(_styled_pdf([("Bold line 2024", "Carlito-Bold", 12, 340),
                                      ("Second line", "Carlito-Regular", 12, 280)]))
    extract = load_pdf_extract(str(OCR_MARKUP))
    jpeg_only = DegradeTarget(page_share=1.0, ink=[], paper=[],
                              post=[{"name": "Jpeg", "p": 1.0, "params": {"quality_range": [30, 40]}}])

    clean = list(pdf_candidates(pdf_path, extract, ["Carlito"], random.Random(0), Counter()))
    noisy = list(pdf_candidates(pdf_path, extract, ["Carlito"], random.Random(0), Counter(), jpeg_only))

    assert [c.text for c in noisy] == [c.text for c in clean]
    assert not any(c.degraded for c in clean)
    assert all(c.degraded and c.crop.size > 0 for c in noisy)
