"""ka/sr: языковые ключи балансировщика, группировки алфавита, файл слов и detect_lang.

Обратная совместимость ru/en-конфигов: валидация lang ослаблена до произвольного
непустого подмножества LANG_KEYS (сумма 1), поэтому ru/en-набор {ru, en, none}
по-прежнему валиден как раньше.

Плюс balancer.allow_any_font: harvested-строки из реальных PDF проходят отбор
без осей font/size/style (флаг выключен по дефолту; переопределяется из env
BALANCER_ALLOW_ANY_FONT).
"""
from __future__ import annotations

import json
import random
from pathlib import Path

import numpy as np
import pytest
import yaml

from docgen.balance.alphabet import GROUP_ORDER, SR_LAT, load_alphabet, _group_of
from docgen.balance.config import ALLOW_ANY_FONT_ENV, LANG_KEYS, BalancerConfig, load_balancer_config, validate_balancer_config
from docgen.balance.extract import Candidate
from docgen.balance.features import LineFeatures, detect_lang, detect_script, text_features
from docgen.balance.line_plan import LineSpec, TextPolicy, plan_specs
from docgen.balance.line_text import TextSource, make_text, no_word_source_error
from docgen.balance.output import DatasetWriter
from docgen.balance.selector import Selector
from docgen.balance.state import BalanceState
from docgen.balance.targets import build_targets

_KA_WORDS = "საქართველო თბილისი ქუთაისი ბათუმი გორი ზუგდიდი რუსთავი ფოთი ქობულეთი"
_SR_WORDS = "љубљана његош ћерка џеп џез ћошак људи њива ђурђевдан џамија"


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


def test_words_file_key(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"balancer": {"lang": {"ka": 0.95, "none": 0.05},
                                                 "words_file": {"ka": "words/ka.txt"}}}), encoding="utf-8")
    cfg = load_balancer_config(path)
    assert cfg.words_file == {"ka": "words/ka.txt"}
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump({"balancer": {"lang": {"ru": 1.0},
                                                 "words_file": {"xx": "words/xx.txt"}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="words_file"):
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
    assert len(alpha.groups["en_lower"]) == 26  # полная аналогия с ru_en: грузинско-английский словарь
    assert len(alpha.groups["en_upper"]) == 26
    assert "digits" in alpha.groups and "punct" in alpha.groups


def test_sr_alphabet_file():
    alpha = load_alphabet("data/alphabets/sr.txt")
    assert len(alpha.groups["sr_cyr"]) == 12    # 6 строчных + 6 заглавных сверх русских
    assert len(alpha.groups["sr_lat"]) == 10    # 5 строчных + 5 заглавных сверх английских
    assert len(alpha.groups["ru_lower"]) == 24  # общая сербская/русская кириллица
    assert len(alpha.groups["en_lower"]) == 26  # полная английская латиница (включая q/w/x/y)
    assert len(alpha.groups["en_upper"]) == 26


def test_load_alphabet_warns_on_other(tmp_path: Path):
    path = tmp_path / "alpha.txt"
    path.write_text("\u03b1\n", encoding="utf-8")  # греческая alpha -- вне известных групп
    with pytest.warns(UserWarning, match="other"):
        load_alphabet(str(path))


# --- detect_lang: грузинский и сербские specials ---------------------------------

@pytest.mark.parametrize("text, expected", [
    ("საქართველო დამოუკიდებელი ქვეყანაა", "ka"),   # мхедрули
    ("улица ბათუმი 12", "ka"),                     # грузинские буквы -- решающий признак
    ("Љубљана и Његош", "sr"),                      # сербская кириллица (specials)
    ("Ћерка и џеп", "sr"),
    ("Novi Sad i živi gradovi", "sr"),              # гайица (латинские specials)
    ("привет мир", "ru"),
    ("hello world", "en"),
    ("123 45.67", "none"),
    ("глава III", "ru"),                            # римские числа -- не буквы (регресс)
    ("MIX", "en"),
])
def test_detect_lang(text: str, expected: str):
    assert detect_lang(text) == expected


# --- источник слов из файла (фаза 2 ka/sr) ----------------------------------------

def _spec(lang: str, length: tuple[int, int] = (20, 40)) -> LineSpec:
    return LineSpec(font="DejaVu Sans", style="regular", size=10.0, length=length,
                    lang=lang, digits=None, underline=False)


def _words_file(tmp_path: Path, name: str, words: str) -> str:
    path = tmp_path / name
    path.write_text(words, encoding="utf-8")
    return str(path)


def _first_text(spec, source: TextSource, seed: int) -> str | None:
    rng = random.Random(seed)
    for _ in range(10):
        text = make_text(spec, source, [1 / 25] * 25, rng)
        if text:
            return text
    return None


def test_textsource_words_file(tmp_path: Path):
    ts = TextSource(1, {"ka": _words_file(tmp_path, "ka.txt", _KA_WORDS)})
    assert "ka" in ts and "sr" not in ts
    words = ts.words("ka", 5)
    assert len(words) == 5 and set(words) <= set(_KA_WORDS.split())
    assert ts.file_words("ka") == _KA_WORDS.split()


def test_textsource_warns_on_unreadable_words_file(tmp_path: Path):
    messages: list[str] = []
    ts = TextSource(2, {"sr": str(tmp_path / "nope.txt")}, warn=messages.append)
    assert "sr" not in ts
    assert len(messages) == 1 and "sr" in messages[0]


def test_make_text_ka_with_words_file(tmp_path: Path):
    ts = TextSource(3, {"ka": _words_file(tmp_path, "ka.txt", _KA_WORDS)})
    text = _first_text(_spec("ka", (15, 40)), ts, 3)
    assert text and any("\u10d0" <= ch <= "\u10ff" for ch in text)


def test_make_text_sr_with_words_file(tmp_path: Path):
    ts = TextSource(4, {"sr": _words_file(tmp_path, "sr.txt", _SR_WORDS)})
    text = _first_text(_spec("sr", (15, 40)), ts, 4)
    assert text and any(ch in "ђјљњћџčćšžđ" for ch in text.lower())


def test_make_text_degrades_without_word_source():
    ts = TextSource(5)  # без words_file: у ka/sr нет источника
    assert make_text(_spec("ka"), ts, [1 / 25] * 25, random.Random(5)) is None
    assert make_text(_spec("sr"), ts, [1 / 25] * 25, random.Random(5)) is None  # честный пропуск, не raise


def test_make_text_short_bin_without_short_words(tmp_path: Path):
    ts = TextSource(6, {"sr": _words_file(tmp_path, "sr.txt", _SR_WORDS)})
    # бин 1-2 символа: у ka/sr нет списка коротких слов -- не должно быть KeyError
    assert make_text(_spec("sr", (1, 2)), ts, [1 / 25] * 25, random.Random(6)) is None


def test_ka_sr_have_no_faker_word_source():
    ts = TextSource(7)
    assert "ru" in ts and "en" in ts
    assert "ka" not in ts and "sr" not in ts
    for lang in ("ka", "sr"):
        with pytest.raises(ValueError, match="No word source"):
            raise no_word_source_error(lang)


# --- balancer.allow_any_font: harvested-строки без осей font/size/style ----------

def test_allow_any_font_default_is_off(tmp_path: Path):
    """По дефолту проверка включена: строка без шрифта по-прежнему отбраковывается как unknown."""
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"balancer": {"lang": {"ka": 0.95, "none": 0.05}}}), encoding="utf-8")
    cfg = load_balancer_config(path)
    assert cfg.allow_any_font is False
    targets = build_targets(cfg)
    selector = Selector(targets, BalanceState.empty(targets), n_lines=10)
    assert not selector.offer(targets.locate(text_features("საქართველო თბილისი")))
    assert selector.rejections["unknown"] == 1


def test_allow_any_font_accepts_harvested_line_without_font_axes():
    """Флаг включён: harvested-строка с шрифтом вне balancer.fonts (font/size/style
    неизвестны) проходит отбор; квоты font/size/style синтетики не потребляет."""
    cfg = BalancerConfig(lang={"ka": 1.0}, allow_any_font=True)
    targets = build_targets(cfg)
    selector = Selector(targets, BalanceState.empty(targets), n_lines=10, allow_any_font=True)
    assert selector.offer(targets.locate(text_features("საქართველო თბილისი 12")))
    assert "unknown" not in selector.rejections
    for axis in ("font", "size", "style"):
        assert sum(selector.generated.counts[axis]) == 0  # в counts последний слот -- out_of_range
    assert sum(selector.generated.counts["length"]) == 1  # остальные квоты сохранены


def test_allow_any_font_keeps_known_font_quota_for_synthetic_lines():
    """Строка со шрифтом из balancer.fonts при включённом флаге ведёт себя как раньше:
    потребляет квоту font/size/style (синтетика не меняет квоты)."""
    cfg = BalancerConfig(allow_any_font=True)
    targets = build_targets(cfg)
    selector = Selector(targets, BalanceState.empty(targets), n_lines=100, allow_any_font=True)
    located = targets.locate(LineFeatures(length=20, lang="ru", number_digits=(),
                                          font="Liberation Sans", size=10.0, style="regular"))
    assert selector.offer(located)
    font_idx = targets.axes["font"].bins.index("Liberation Sans")
    assert selector.generated.counts["font"][font_idx] == 1
    assert selector.generated.counts["size"][targets.axes["size"].bins.index("10.0")] == 1


def test_allow_any_font_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"balancer": {"lang": {"ru": 1.0}}}), encoding="utf-8")
    monkeypatch.delenv(ALLOW_ANY_FONT_ENV, raising=False)
    assert load_balancer_config(path).allow_any_font is False
    monkeypatch.setenv(ALLOW_ANY_FONT_ENV, "1")
    assert load_balancer_config(path).allow_any_font is True
    monkeypatch.setenv(ALLOW_ANY_FONT_ENV, "false")
    assert load_balancer_config(path).allow_any_font is False
    # env переопределяет и yaml-значение
    path.write_text(yaml.safe_dump({"balancer": {"allow_any_font": True}}), encoding="utf-8")
    monkeypatch.setenv(ALLOW_ANY_FONT_ENV, "0")
    assert load_balancer_config(path).allow_any_font is False
    monkeypatch.setenv(ALLOW_ANY_FONT_ENV, "not-a-bool")
    with pytest.raises(ValueError, match=ALLOW_ANY_FONT_ENV):
        load_balancer_config(path)


def test_harvested_line_meta_keeps_font_axes_empty(tmp_path: Path):
    """У принятой harvested-строки с неизвестным шрифтом в meta.jsonl остаются
    пустые font/size/style; исходное имя шрифта PDF сохраняется в pdf_font."""
    cfg = BalancerConfig(lang={"ka": 1.0}, allow_any_font=True)
    targets = build_targets(cfg)
    selector = Selector(targets, BalanceState.empty(targets), n_lines=10, allow_any_font=True)
    features = text_features("საქართველო 12")
    assert selector.offer(targets.locate(features))
    candidate = Candidate("საქართველო 12", features, "SomeWebFont", np.zeros((8, 60, 3), dtype=np.uint8), 0)
    writer = DatasetWriter(tmp_path)
    try:
        writer.add(candidate, 0, -1, "ka/sample.pdf")
        writer.commit("ka/sample.pdf")
    finally:
        writer.close()
    record = json.loads((tmp_path / "meta.jsonl").read_text(encoding="utf-8"))
    assert record["font"] is None and record["size"] is None and record["style"] is None
    assert record["pdf_font"] == "SomeWebFont"

# --- мультиалфавитная генерация: words_source, псевдоключи письменностей -------
# (план .claude/PRPs/plans/multialphabet-generation.plan.md, задачи 1-5)

from docgen.balance.features import detect_script, lang_script


def _load_raw(tmp_path: Path, balancer: dict) -> object:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"balancer": balancer}), encoding="utf-8")
    return load_balancer_config(path)


_SR_WS = {"sr": [
    {"path": "w_lat.txt", "weight": 0.4, "script": "sr_lat"},
    {"path": "w_cyr.txt", "weight": 0.4, "script": "sr_cyr"},
]}
_SR_PSEUDO_LANG = {"sr:sr_cyr": 0.475, "sr:sr_lat": 0.475, "none": 0.05}


def test_words_source_parses(tmp_path: Path):
    cfg = _load_raw(tmp_path, {"lang": _SR_PSEUDO_LANG, "words_source": _SR_WS})
    assert cfg.words_source["sr"][0]["script"] == "sr_lat"
    assert cfg.words_source["sr"][0]["weight"] == 0.4
    assert "weight" not in cfg.words_source["sr"][1] or cfg.words_source["sr"][1].get("weight")


@pytest.mark.parametrize("balancer", [
    {"lang": _SR_PSEUDO_LANG, "words_source": {"sr": [{"path": "a", "faker": "en_US"}]}},   # path+faker вместе
    {"lang": _SR_PSEUDO_LANG, "words_source": {"sr": [{"path": "a", "bogus": 1}]}},          # неизвестный ключ
    {"lang": _SR_PSEUDO_LANG, "words_source": {"sr": [{"path": "a", "script": "nope"}]}},    # скрипт вне алфавита
    {"lang": _SR_PSEUDO_LANG, "words_source": {"sr": [{"path": "a", "weight": 0}]}},         # вес <= 0
    {"lang": _SR_PSEUDO_LANG, "words_source": {"sr": []}},                                   # пустой список
    {"lang": _SR_PSEUDO_LANG, "words_source": {"xx": [{"path": "a"}]}},                      # язык не в lang
    {"lang": _SR_PSEUDO_LANG, "words_source": {"sr:sr_lat": [{"path": "a"}]}},               # псевдоключ в words_source
    {"lang": _SR_PSEUDO_LANG, "words_source": _SR_WS, "words_file": {"sr": "old.txt"}},      # дубль с words_file
])
def test_words_source_rejects_bad(tmp_path: Path, balancer: dict):
    with pytest.raises(ValueError, match="words_source|words_file"):
        _load_raw(tmp_path, balancer)


@pytest.mark.parametrize("lang", [
    {"sr:sr_cyr": 0.5, "sr:sr_lat": 0.45, "none": 0.05},
    {"ka:ka": 0.9, "en": 0.1},
])
def test_lang_pseudo_keys_valid(tmp_path: Path, lang: dict):
    cfg = _load_raw(tmp_path, {"lang": lang})
    assert dict(cfg.lang) == lang


@pytest.mark.parametrize("lang", [
    {"sr:sr_cyr": 0.5, "sr_lat": 0.5},        # база и псевдоключ одного языка
    {"sr:nope": 0.5, "none": 0.5},            # скрипт вне групп алфавита
    {"xx:sr_lat": 1.0},                       # язык вне LANG_KEYS
    {"sr::sr_lat": 1.0},                      # пустая часть ключа
])
def test_lang_pseudo_keys_invalid(tmp_path: Path, lang: dict):
    with pytest.raises(ValueError, match="lang"):
        _load_raw(tmp_path, {"lang": lang})


def test_words_file_deprecation_warning(tmp_path: Path):
    with pytest.warns(DeprecationWarning, match="words_source"):
        cfg = _load_raw(tmp_path, {"lang": {"ka": 1.0}, "words_file": {"ka": "ka.txt"}})
    assert cfg.words_file == {"ka": "ka.txt"}  # старый ключ продолжает работать


def _ws_files(tmp_path: Path) -> dict:
    (tmp_path / "w_lat.txt").write_text("ćупо čovek živ ćе", encoding="utf-8")
    (tmp_path / "w_cyr.txt").write_text("људи ћерка џеп", encoding="utf-8")
    return {"sr": [
        {"path": str(tmp_path / "w_lat.txt"), "weight": 0.5, "script": "sr_lat"},
        {"path": str(tmp_path / "w_cyr.txt"), "weight": 0.5, "script": "sr_cyr"},
    ]}


def test_textsource_words_source_scripts_and_determinism(tmp_path: Path):
    ws = _ws_files(tmp_path)
    ts1 = TextSource(11, None, ws)
    assert "sr:sr_lat" in ts1 and "sr:sr_cyr" in ts1 and "sr" in ts1 and "sr:ka" not in ts1
    # воспроизводимость под seed: два свежих экземпляра с одинаковым seed дают одну выборку
    assert TextSource(11, None, ws).words("sr:sr_lat", 30) == TextSource(11, None, ws).words("sr:sr_lat", 30)
    lat = ts1.words("sr:sr_lat", 30)
    assert all(any(c in "ćčž" for c in w) or w in ("ćупо",) for w in lat[:5])  # слова латинского источника
    assert not any("љ" in w for w in ts1.words("sr:sr_lat", 20))
    assert any("љ" in w for w in ts1.words("sr:sr_cyr", 20))


def test_textsource_glob_and_dedupe(tmp_path: Path):
    (tmp_path / "sr_a.txt").write_text(" Alfa Beta ", encoding="utf-8")
    (tmp_path / "sr_b.txt").write_text("beta gamma", encoding="utf-8")
    ts = TextSource(12, None, {"sr": [{"path": str(tmp_path / "sr_*.txt"), "weight": 1.0}]})
    assert ts.file_words("sr") == ["alfa", "beta", "gamma"]  # glob + дедупликация между файлами


def test_textsource_faker_entry_and_unavailable_locale(tmp_path: Path):
    messages: list[str] = []
    ts = TextSource(13, None, {"en": [{"faker": "en_US", "weight": 1.0}],
                               "zz": [{"faker": "not_A_locale", "weight": 1.0}]}, warn=messages.append)
    assert "en" in ts and len(ts.words("en", 4)) == 4
    assert "zz" not in ts and len(messages) == 1 and "zz" in messages[0]  # честная деградация


def test_short_words_derived_without_code_edits(tmp_path: Path):
    # новый язык без правок кода: короткие слова выводятся из его словаря (задача 3 плана)
    (tmp_path / "new.txt").write_text("da ne da", encoding="utf-8")
    ts = TextSource(14, None, {"nw": [{"path": str(tmp_path / "new.txt"), "weight": 1.0}]})
    spec = LineSpec(font="DejaVu Sans", style="regular", size=10.0, length=(1, 2),
                    lang="nw", digits=None, underline=False)
    result = make_text(spec, ts, [1 / 25] * 25, random.Random(14))
    assert result is None or isinstance(result, str)  # нет KeyError; честная механика бина 1-2


@pytest.mark.parametrize("text, expected", [
    ("საქართველო", "ka"),
    ("Novi Sad i živi gradovi", "sr_lat"),   # гайица
    ("Љубљана и Његош", "sr_cyr"),           # сербская кириллица сверх русской
    ("привет мир", None),                    # общие буквы -- решающих нет
    ("hello world", None),
])
def test_detect_script(text: str, expected: str | None):
    assert detect_script(text) == expected


def test_lang_script_pseudo_key():
    assert lang_script("sr:sr_lat").match("č")
    assert not lang_script("sr:sr_lat").search("а")     # обычные буквы чужого скрипта
    assert lang_script("sr:sr_cyr").match("љ")
    assert lang_script("sr").search("љ")                 # базовый ключ как раньше


def test_make_text_pseudo_lang(tmp_path: Path):
    ws = _ws_files(tmp_path)
    ts = TextSource(15, None, ws)
    spec = LineSpec(font="DejaVu Sans", style="regular", size=10.0, length=(15, 60),
                    lang="sr:sr_lat", digits=None, underline=False)
    rng = random.Random(15)
    texts = [t for t in (make_text(spec, ts, [1 / 25] * 25, rng) for _ in range(5)) if t]
    assert texts and any(any(c in "čćšžđČĆŠŽĐ" for c in t) for t in texts)


def test_targets_pseudo_lang_mapping():
    cfg = BalancerConfig(lang=_SR_PSEUDO_LANG)
    targets = build_targets(cfg)
    assert targets.axes["lang"].bins == ("none", "sr:sr_cyr", "sr:sr_lat")
    assert targets.lang_aliases == {"sr": ("sr:sr_cyr", "sr:sr_lat")}
    latin = text_features("Novi Sad i živi gradovi")
    assert targets.in_range(targets.locate(latin))
    assert targets.axes["lang"].bins[targets.locate(latin)["lang"][0]] == "sr:sr_lat"
    cyril = text_features("Љубљана и Његош")
    assert targets.axes["lang"].bins[targets.locate(cyril)["lang"][0]] == "sr:sr_cyr"
    russian = text_features("привет мир")  # базовый язык вне оси -- честный out_of_range
    assert targets.locate(russian)["lang"] == [-1]


def test_real_ka_sr_configs_are_mixtures():
    """Рабочие примеры смеси (задача 4): ka = вики-файл + Faker en_US (0.7/0.3);
    sr = готовые списки латиницы и кириллицы через words_source с весами."""
    ka = load_balancer_config(Path("config.ka.yaml"))
    assert ka.lang == {"ka": 0.65, "en": 0.3, "none": 0.05}
    assert ka.words_source["ka"] == [{"path": "../PaddleOCR/ka/wiki_words.txt", "weight": 1.0}]
    assert ka.words_source["en"] == [{"faker": "en_US", "weight": 1.0}]
    assert not ka.words_file
    sr = load_balancer_config(Path("config.sr.yaml"))
    assert sr.lang == {"sr:sr_cyr": 0.475, "sr:sr_lat": 0.475, "none": 0.05}
    srcs = {(e.get("script"), e["path"]) for e in sr.words_source["sr"]}
    assert ("sr_lat", "data/words/sr_lat_words.txt") in srcs
    assert ("sr_cyr", "data/words/sr_cyr_words.txt") in srcs
    assert sum(e["weight"] for e in sr.words_source["sr"]) == 1.0
    validate_balancer_config(ka)
    validate_balancer_config(sr)


# --- контекстная детекция языка: allowed из ключей balancer.lang ------------------
# Чистая кириллица без specials неразличима по тексту между ru и sr; в sr-конфиге
# слепой фолбэк на ru терял настоящий сербский текст («БЕОГРАД СКУПШТИНА» уходил
# в out_of_range). detect_lang с allowed разрешает такой фолбэк среди языков прогона.

from docgen.balance.features import base_languages


def test_base_languages_cuts_pseudo_suffix():
    assert base_languages({"sr:sr_cyr": 0.475, "sr:sr_lat": 0.475, "none": 0.05}) == {"sr", "none"}
    assert base_languages({"ru": 1.0}) == {"ru"}
    assert base_languages({"ka": 0.7, "en": 0.3}) == {"ka", "en"}


def test_detect_lang_allowed_context_pure_cyrillic():
    # sr-конфиг: чистая кириллица без specials -- sr, не слепой ru
    assert detect_lang("БЕОГРАД СКУПШТИНА", allowed={"sr"}) == "sr"
    assert detect_lang("БЕОГРАД СКУПШТИНА", allowed={"sr", "none"}) == "sr"
    assert text_features("БЕОГРАД", allowed=base_languages(_SR_PSEUDO_LANG)).lang == "sr"


def test_detect_lang_ru_en_and_default_unchanged():
    # ru в allowed (ru/en-конфиги) или без allowed -- поведение полностью прежнее
    assert detect_lang("привет мир", allowed={"ru", "en"}) == "ru"
    assert detect_lang("БЕОГРАД СКУПШТИНА", allowed={"ru", "en"}) == "ru"
    assert detect_lang("БЕОГРАД СКУПШТИНА") == "ru"  # дефолт: слепой фолбэк, как раньше
    assert text_features("БЕОГРАД").lang == "ru"


def test_detect_lang_decisive_signs_ignore_allowed():
    # решающие признаки не зависят от allowed
    assert detect_lang("საქართველო", allowed={"sr"}) == "ka"      # мхедрули -> ka
    assert detect_lang("Љубљана и Његош", allowed={"ka"}) == "sr"  # сербские specials -> sr
    assert detect_lang("Novi Sad i živi gradovi", allowed={"sr"}) == "sr"  # гайица -> sr
    # sr-only прогон (ru/en нет в allowed): чистая латиница тоже опознаётся как sr
    # (иначе такие строки уходили бы во весь out_of_range -- бина "en" в осях нет)
    assert detect_lang("BEOGRAD SKTUPSTINA", allowed={"sr"}) == "sr"
    # при "en" среди языков прогона латиница остаётся en, как и раньше
    assert detect_lang("BEOGRAD SKTUPSTINA", allowed={"sr", "en"}) == "en"


def test_detect_lang_allowed_without_ru_nor_sr_degrades_honestly():
    # ka-конфиг без ru/sr в allowed: честная деградация к прежнему правилу, не падение
    assert detect_lang("привет мир", allowed=base_languages({"ka": 0.7, "en": 0.3})) == "ru"


def test_sr_config_pure_cyrillic_locates_into_pseudo_bin():
    cfg = BalancerConfig(lang=_SR_PSEUDO_LANG)
    targets = build_targets(cfg)
    features = text_features("БЕОГРАД СКУПШТИНА", allowed=base_languages(cfg.lang))
    assert features.lang == "sr"
    located = targets.locate(features)
    # без deciding-символов строка ложится в первый псевдобин языка (кириллица)
    assert targets.axes["lang"].bins[located["lang"][0]] == "sr:sr_cyr"
    assert targets.in_range(located)  # раньше такая строка была out_of_range


def test_sr_config_accepts_pure_cyrillic_harvested_line():
    """Живой сценарий: harvested-строка sr-документа проходит отбор вместо
    отбраковки out_of_range (ru-бина в sr-конфиге нет)."""
    cfg = BalancerConfig(lang=_SR_PSEUDO_LANG, allow_any_font=True)
    targets = build_targets(cfg)
    selector = Selector(targets, BalanceState.empty(targets), n_lines=10, allow_any_font=True)
    features = text_features("БЕОГРАД СКУПШТИНА", allowed=base_languages(cfg.lang))
    assert selector.offer(targets.locate(features))
    assert sum(selector.generated.counts["lang"]) == 1


def test_ka_config_language_axis_untouched():
    # ka-конфиг: мхедрули по-прежнему ka; чистая кириллица -- честная деградация в ru
    cfg = BalancerConfig(lang={"ka": 0.7, "en": 0.3})
    targets = build_targets(cfg)
    ka_line = text_features("საქართველო თბილისი", allowed=base_languages(cfg.lang))
    assert ka_line.lang == "ka"
    assert targets.axes["lang"].bins[targets.locate(ka_line)["lang"][0]] == "ka"


# --- фикс SR: чистая латиница в sr-only прогоне; приоритет слов по скрипту ---------------


def test_detect_lang_latin_fallback_sr_only_run():
    # sr-конфиг без ru/en в allowed: чистая латиница неразличима между en и sr -> sr
    assert detect_lang("hello world", allowed=base_languages(_SR_PSEUDO_LANG)) == "sr"
    assert detect_lang("BEOGRAD SKTUPSTINA", allowed={"sr", "none"}) == "sr"
    # при "en" среди языков прогона латиница остаётся en (ru/en-конфиги не меняются)
    assert detect_lang("hello world", allowed={"ru", "en"}) == "en"
    assert detect_lang("BEOGRAD SKTUPSTINA") == "en"  # без allowed -- слепое прежнее поведение


def test_sr_pure_latin_locates_into_sr_lat_bin():
    cfg = BalancerConfig(lang=_SR_PSEUDO_LANG)
    targets = build_targets(cfg)
    allowed = base_languages(cfg.lang)
    plain = text_features("grad Beograd i Novi Sad", allowed=allowed)
    assert plain.lang == "sr" and plain.script == "sr_lat"
    located = targets.locate(plain)
    # чистая сербская латиница без диакритики ложится в sr:sr_lat, а не в кириллицу
    assert targets.axes["lang"].bins[located["lang"][0]] == "sr:sr_lat"
    assert targets.in_range(located)
    cyr = text_features("БЕОГРАД СКУПШТИНА", allowed=allowed)
    assert cyr.lang == "sr" and cyr.script == "sr_cyr"
    assert targets.axes["lang"].bins[targets.locate(cyr)["lang"][0]] == "sr:sr_cyr"
    gajica = text_features("ćaeli živi gradovi", allowed=allowed)
    assert gajica.lang == "sr" and gajica.script == "sr_lat"
    located_g = targets.locate(gajica)
    assert targets.axes["lang"].bins[located_g["lang"][0]] == "sr:sr_lat"


def test_text_source_prefers_words_of_requested_script(tmp_path: Path):
    special = sorted(SR_LAT)[0]
    path = tmp_path / "sr_lat.txt"
    gaica = [f"a{i}{special}b{i}" for i in range(15)]
    plain_words = [f"plain{i}" for i in range(85)]
    path.write_text(" ".join(gaica + plain_words), encoding="utf-8")
    src = TextSource(seed=1, words_source={"sr": [{"path": str(path), "weight": 1.0, "script": "sr_lat"}]})
    got = src.words("sr:sr_lat", 10)
    assert len(got) == 10
    # минимум одно решающее слово присутствует, но обычные слова без диакритики НЕ вытесняются
    assert any(detect_script(w) == "sr_lat" for w in got)
    assert any(detect_script(w) is None for w in got)
    # базовый язык без скрипта -- выборка как раньше
    assert len(src.words("sr", 10)) == 10


def test_unrenderable_share_checks_sr_pseudo_lang_keys():
    from docgen.balance.fonts import FontInfo, unrenderable_share

    cfg = BalancerConfig(lang={"sr:sr_cyr": 0.475, "sr:sr_lat": 0.475, "none": 0.05})
    # Шрифт только с ASCII-латиницей (без кириллицы и гаицы) должен браковаться на обоих sr-скриптах
    ascii_only = FontInfo("TestASCII", frozenset({"regular"}), frozenset(range(0x20, 0x7F)))
    assert unrenderable_share(ascii_only, cfg) > cfg.font_max_unrenderable


def test_extract_normalize_text_ka_sr():
    from docgen.balance.extract import normalize_text

    assert normalize_text("ᲡᲐᲥᲐᲠᲗᲕᲔᲚᲝ NATO") == "საქართველო NATO"
    assert normalize_text("c\u030c \u00d0 \u01c5") == "č Đ Dž"


# --- режим --plain: Selector.accept_all и mask=all-true на sr-конфиге ---------------------


def test_selector_accept_all_takes_everything_until_n():
    cfg = BalancerConfig(lang=_SR_PSEUDO_LANG, allow_any_font=True)
    targets = build_targets(cfg)
    selector = Selector(targets, BalanceState.empty(targets), n_lines=3, accept_all=True)
    located = targets.locate(text_features("grad Beograd", allowed=base_languages(cfg.lang)))
    located["length"] = [-1]  # вне бинов -- plain-режим принимает и такое
    for _ in range(3):
        assert selector.offer(located)
    assert selector.generated.n_lines == 3
    assert selector.done  # стоп только по ровно n_lines, исчерпание осей игнорируется
    assert not selector.rejections
    # обычный режим ту же строку отбраковал бы (out_of_range)
    strict = Selector(targets, BalanceState.empty(targets), n_lines=3)
    too_long = targets.locate(text_features("x" * 300, allowed=base_languages(cfg.lang)))
    assert not strict.offer(too_long)


def test_plain_mask_plan_specs_on_sr_config():
    # plan-слой plain-режима не падает на sr-конфиге при маске всех клеток
    cfg = BalancerConfig(lang=_SR_PSEUDO_LANG)
    targets = build_targets(cfg)
    selector = Selector(targets, BalanceState.empty(targets), n_lines=50, accept_all=True)
    shape = tuple(len(targets.axes[axis].bins) for axis in ("font", "style", "size", "length"))
    specs = plan_specs(selector, targets, np.ones(shape, dtype=bool), 20, cfg.underline, random.Random(42),
                       TextPolicy())
    assert len(specs) == 20