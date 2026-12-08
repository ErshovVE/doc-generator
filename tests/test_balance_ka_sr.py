"""ka/sr: языковые ключи балансировщика, группировки алфавита и ограничение источника слов.

Обратная совместимость ru/en-конфигов: валидация lang放宽 до произвольного непустого
подмножества LANG_KEYS (сумма 1), поэтому ru/en-набор {ru, en, none} по-прежнему валиден.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from docgen.balance.alphabet import GROUP_ORDER, load_alphabet, _group_of
from docgen.balance.config import LANG_KEYS, load_balancer_config, validate_balancer_config
from docgen.balance.line_text import TextSource, no_word_source_error


def _load(tmp_path: Path, lang: dict) -> object:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"balancer": {"lang": lang}}), encoding="utf-8")
    cfg = load_balancer_config(path)
    validate_balancer_config(cfg)
    return cfg


def test_lang_keys_include_ka_sr():
    assert "ka" in LANG_KEYS and "sr" in LANG_KEYS


@pytest.mark.parametrize("lang", [
    {"ka": 0.95, "none": 0.05},
    {"sr": 0.95, "none": 0.05},
    {"ka": 0.5, "sr": 0.5},
    {"ru": 0.475, "en": 0.475, "none": 0.05},
])
def test_lang_subsets_valid(tmp_path: Path, lang: dict):
    cfg = _load(tmp_path, lang)
    assert dict(cfg.lang) == lang


def test_invalid_lang_sum_rejected(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"balancer": {"lang": {"ka": 0.5, "none": 0.4}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="lang"):
        load_balancer_config(path)


def test_group_of_ka_sr():
    assert _group_of("\u10d0") == "ka"          # ა (мхедрули, регистра нет)
    assert _group_of("\u0459") == "sr_cyr"      # љ (сербская кириллица сверх русской)
    assert _group_of("\u0107") == "sr_lat"      # ć (сербская латиница сверх английской)
    assert _group_of("\u0430") == "ru_lower"    # а -- общая с русской
    assert _group_of("a") == "en_lower"         # a -- общая с английской
    assert "ka" in GROUP_ORDER and "sr_cyr" in GROUP_ORDER and "sr_lat" in GROUP_ORDER


def test_ka_alphabet_file():
    alpha = load_alphabet("data/alphabets/ka.txt")
    assert len(alpha.groups["ka"]) == 33        # 33 мхедрули
    assert "digits" in alpha.groups and "punct" in alpha.groups


def test_sr_alphabet_file():
    alpha = load_alphabet("data/alphabets/sr.txt")
    assert len(alpha.groups["sr_cyr"]) == 12    # 6 строчных + 6 заглавных сверх русских
    assert len(alpha.groups["sr_lat"]) == 10    # 5 строчных + 5 заглавных сверх английских
    assert len(alpha.groups["ru_lower"]) == 24  # общая сербская/русская кириллица
    assert len(alpha.groups["en_lower"]) == 22  # общая сербская/английская латиница


def test_load_alphabet_warns_on_other(tmp_path: Path):
    path = tmp_path / "alpha.txt"
    path.write_text("\u03b1\n", encoding="utf-8")  #希腊 alpha -- вне известных групп
    with pytest.warns(UserWarning, match="other"):
        load_alphabet(str(path))


def test_ka_sr_have_no_faker_word_source():
    ts = TextSource(7)
    assert "ru" in ts and "en" in ts
    assert "ka" not in ts and "sr" not in ts
    for lang in ("ka", "sr"):
        with pytest.raises(ValueError, match="No Faker word source"):
            raise no_word_source_error(lang)