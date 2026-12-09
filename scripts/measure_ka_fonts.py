# -*- coding: utf-8 -*-
"""Грузинские шрифты балансеру: начертания из variable-шрифтов и замер em-ширины.

Зачем. docgen/balance/feasibility.py строит маску достижимости «шрифт x стиль x
кегль x длина» по двум фактам: какие начертания у семейства НАСТОЯЩИЕ (их
спрашивает fontconfig, fonts.probe_fonts) и средняя ширина символа в долях кегля
(EM_PER_CHAR; для неизмеренного берётся консервативный DEFAULT_EM_PER_CHAR).
Грузинских семейств в EM_PER_CHAR не было, а data/fonts/ka почти одноначертанные:
стилевые клетки маски закрывались, IPF не сходился -- прогон падал на check_plan.

Этот скрипт делает три вещи (по флагам, всё локально, Docker не нужен):

  --instantiate  собрать статические начертания из variable-файлов Noto Georgian
                 (оси wdth/wght) через fontTools и положить их рядом в
                 data/fonts/ka/, чтобы fontconfig увидел отдельные жирные
                 начертания вместо одного дефолтного.
  --inspect      напечатать имя/начертание каждого файла data/fonts/ka (name
                 table): какие семейства и начертания вообще есть на диске.
  --measure      замерить среднюю ширину символа (em) каждого начертания по
                 выборке грузинских слов и английского текста (hmtx advance
                 widths), максимум из двух языков x коэффициент запаса, и
                 напечатать готовые записи для EM_PER_CHAR.
  --verify       офлайн-проверка планера: Targets из config.ka.yaml, стили по
                 файлам на диске (замена fontconfig), feasibility_mask +
                 plan_joint. Флаг --baseline считает исходное состояние (квоты
                 0.40/0.25/0.25/0.10, без новых начертаний и без новых
                 измерений) -- те же числа, что печатает check_plan в Docker.

Метод замера повторяет этап 0 docs/ru/BALANCER.md: там ширина строки бралась из
PDF (pdfium) и делилась на (число символов x кегль), рендер -- Docker/LibreOffice;
новые шрифты умножались на 1.077 -- наибольшее отношение такого замера к замеру
разведки. Здесь тот же множитель, но Ширина берётся изadvance-ов шрифта (hmtx), а
не из готового PDF: это замена замеру в Docker, поэтому её точность проверяется
только реальным прогоном (см. --verify и отчёт хендоффа).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FONT_DIR = REPO / "data" / "fonts" / "ka"
CONFIG = REPO / "config.ka.yaml"

# Variable-источники (google/fonts, OFL). Скачаны один раз в data/fonts/ka как
# *-variable.ttf; из них собираются статические начертания ниже.
VARIABLE_SOURCES = {
    "Noto Sans Georgian": ("NotoSansGeorgian-variable.ttf", "NotoSansGeorgian"),
    "Noto Serif Georgian": ("NotoSerifGeorgian-variable.ttf", "NotoSerifGeorgian"),
}
# Начертания, которые собираем: вес -> (суффикс имени,usWeightClass,macStyle/fsSelection bold)
WEIGHTS = [(400, "Regular"), (600, "SemiBold"), (700, "Bold"), (900, "Black")]
SAFETY_FACTOR = 1.077  # как у существующих записей EM_PER_CHAR (docs/ru/BALANCER.md, риск 2)
# Семейства, для которых этот скрипт добавляет начертания и измерения.
NEW_FAMILIES = ("Noto Sans Georgian", "Noto Serif Georgian")
BASELINE_STYLE_SHARES = {"regular": 0.40, "italic": 0.25, "bold": 0.25, "bold_italic": 0.10}

sys.path.insert(0, str(REPO))


# --------------------------------------------------------------------------- #
# --instantiate
# --------------------------------------------------------------------------- #
def _set_names(font, family: str, subfamily: str, weight: int) -> None:
    """Имена так, чтобы fontconfig и ocr_markup узнали семейство и начертание.

    ocr_markup/backend/pdf_extract.py определяет начертание по PostScript-имени
    (bold|black|heavy|semibold|demi -> bold, italic|oblique -> italic), а
    fonts.describe() сверяет имена файла с семейством из balancer.fonts.
    """
    base = family.replace(" ", "")
    full = family if subfamily == "Regular" else f"{family} {subfamily}"
    ps_name = f"{base}-{subfamily}"
    ww_sub = subfamily
    names = {
        1: family,                       # family
        2: subfamily,                    # subfamily
        3: f"{ps_name};Ouroboros-static",  # unique identifier
        4: full,                         # full name
        6: ps_name,                      # PostScript name
        16: family,                      # typographic family
        17: subfamily,                   # typographic subfamily
        21: family,                      # WWS family
        22: ww_sub,                      # WWS subfamily
    }
    name = font["name"]
    for nid, value in names.items():
        name.setName(value, nid, 3, 1, 0x409)  # Windows, Unicode, en-US
    os2 = font["OS/2"]
    os2.usWeightClass = weight
    bold = weight >= 600
    # Бит «regular» (6) у не-regular весов снимаем, иначе fontTools/LibreOffice
    # могут прочесть начертание как regular (warning при инстанцировании).
    if bold:
        os2.fsSelection = (os2.fsSelection | 0x20) & ~0x40
    else:
        os2.fsSelection = (os2.fsSelection & ~0x20) & ~0x01
    post = font["post"]
    post.italicAngle = 0.0
    head = font["head"]
    head.macStyle = (head.macStyle | 1) if bold else (head.macStyle & ~1)


def instantiate(family: str, source: Path, ps_base: str, out_dir: Path) -> list[Path]:
    """Статические начертания из variable-файла: контуры из гвар-дельт (mutator),
    ось wdth зафиксирована на 100, wght -- нужный вес; fvar/gvar и производные
    таблицы удалены, чтобы файл читался как обычный статический шрифт."""
    from fontTools import ttLib
    from fontTools.varLib.mutator import instantiateVariableFont as mutate

    made: list[Path] = []
    for weight, subfamily in WEIGHTS:
        font = ttLib.TTFont(str(source))
        inst = mutate(font, {"wdth": 100.0, "wght": float(weight)})
        for table in ("fvar", "gvar", "HVAR", "VVAR", "MVAR", "cvar"):
            if table in inst.keys():
                del inst[table]
        _set_names(inst, family, subfamily, weight=weight)
        out = out_dir / f"{ps_base}-{subfamily}.ttf"
        inst.save(str(out))
        made.append(out)
    return made


# --------------------------------------------------------------------------- #
# --inspect / начертания по файлам на диске
# --------------------------------------------------------------------------- #
def font_meta(path: Path) -> dict[str, str]:
    from fontTools import ttLib

    font = ttLib.TTFont(str(path), lazy=True)
    name = font["name"]

    def get(nid: int) -> str:
        record = name.getDebugName(nid)
        return record or ""

    return {
        "file": path.name,
        "family": get(1),
        "subfamily": get(2),
        "ps": get(6),
        "typo_family": get(16),
        "variable": "fvar" in font.keys(),
    }


def style_of(meta: dict[str, str]) -> str:
    """Начертание по имени, как его узнаёт ocr_markup (fonts._BOLD_NAME/_ITALIC_NAME)."""
    ps = meta["ps"] or meta["subfamily"] or meta["file"]
    bold = any(word in ps.lower() for word in ("bold", "black", "heavy", "semibold", "demi"))
    italic = any(word in ps.lower() for word in ("italic", "oblique"))
    if italic and bold:
        return "bold_italic"
    if italic:
        return "italic"
    if bold:
        return "bold"
    return "regular"


def local_styles(exclude_new: bool = False) -> dict[str, set[str]]:
    """Семейство -> настоящие начертания по файлам data/fonts/ka (замена fontconfig:
    здесь только то, что лежит в этом каталоге; системные семейства образа
    -- Liberation/Noto Sans/DejaVu/Free* -- сюда не входят)."""
    out: dict[str, set[str]] = {}
    for path in sorted(FONT_DIR.iterdir()):
        if path.suffix.lower() not in (".ttf", ".otf"):
            continue
        if exclude_new and _is_generated(path.name):
            continue
        meta = font_meta(path)
        family = meta["typo_family"] or meta["family"]
        out.setdefault(family, set()).add(style_of(meta))
    return out


def _is_generated(filename: str) -> bool:
    return any(filename.startswith(base + "-") for _, (_, base) in VARIABLE_SOURCES.items())


# --------------------------------------------------------------------------- #
# --measure
# --------------------------------------------------------------------------- #
EN_SAMPLE = (
    "The quick brown fox jumps over the lazy dog while nine programmers review the balanced dataset. "
    "Government reports, university archives and news portals publish documents with numbers, dates, "
    "punctuation marks and proper nouns such as Tbilisi, Belgrade and Saint Petersburg. Lorem ipsum "
    "dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut labore."
)


def ka_words(limit: int = 4000) -> list[str]:
    """Грузинские слова: ../PaddleOCR/ka/wiki_words.txt (как words_source в конфиге),
    иначе -- буквы мхедрули из алфавита модели."""
    path = REPO.parent / "PaddleOCR" / "ka" / "wiki_words.txt"
    words: list[str] = []
    if path.is_file():
        words = [w for w in path.read_text(encoding="utf-8", errors="replace").split() if w]
    if not words:
        alphabet = REPO / "data" / "alphabets" / "ka.txt"
        if alphabet.is_file():
            words = list(alphabet.read_text(encoding="utf-8"))
    words = words[:limit]
    return words


def em_width(path: Path, text: str) -> tuple[float, int]:
    """Средняя ширина символа в em: сумма advance'ов символов текста / unitsPerEm /
    число символов. Возвращает (em, сколько символов нет в шрифте)."""
    from fontTools import ttLib

    font = ttLib.TTFont(str(path), lazy=False)
    upm = font["head"].unitsPerEm
    cmap = font.getBestCmap()
    hmtx = font["hmtx"]
    total = 0
    missing = 0
    for ch in text:
        glyph = cmap.get(ord(ch))
        if glyph is None:
            missing += 1
            continue
        total += hmtx.metrics[glyph][0]
    drawn = sum(1 for ch in text if cmap.get(ord(ch)) is not None)
    return (total / upm / drawn if drawn else 0.0), missing


def measure(families: list[str] | None = None) -> dict[tuple[str, str], float]:
    words = ka_words()
    ka_text = " ".join(words)
    table: dict[tuple[str, str], float] = {}
    detail: list[str] = []
    for path in sorted(FONT_DIR.iterdir()):
        if path.suffix.lower() not in (".ttf", ".otf"):
            continue
        meta = font_meta(path)
        family = meta["typo_family"] or meta["family"]
        if families and family not in families:
            continue
        ka_em, ka_missing = em_width(path, ka_text)
        en_em, en_missing = em_width(path, EN_SAMPLE)
        em = round(max(ka_em, en_em) * SAFETY_FACTOR, 3)
        key = (family, style_of(meta))
        # При нескольких начертаниях одного стиля (Regular/SemiBold/Bold/Black) берём
        # МАКСИМУМ: консервативная маска не должна недооценивать самую широкую вариацию.
        if em > table.get(key, 0.0):
            table[key] = em
        detail.append(
            f"{meta['file']:38s} {family:24s} {style_of(meta):12s} ka={ka_em:.3f} en={en_em:.3f} "
            f"-> em={em:.3f} (missing ka={ka_missing} en={en_missing})"
        )
    for line in detail:
        print(line)
    return table


# --------------------------------------------------------------------------- #
# --verify
# --------------------------------------------------------------------------- #
def verify(baseline: bool) -> None:
    import numpy as np

    from docgen.balance.config import load_balancer_config
    from docgen.balance.feasibility import DEFAULT_EM_PER_CHAR, EM_PER_CHAR, feasibility_mask
    from docgen.balance.planner import generation_shares, plan_joint
    from docgen.balance.state import BalanceState
    from docgen.balance.targets import build_targets

    cfg = load_balancer_config(CONFIG)
    targets = build_targets(cfg)
    styles = local_styles(exclude_new=baseline)
    if baseline:
        cfg.style = dict(BASELINE_STYLE_SHARES)
        targets = build_targets(cfg)
        widths = {k: v for k, v in EM_PER_CHAR.items() if k[0] not in NEW_FAMILIES}
    else:
        widths = dict(EM_PER_CHAR)
    mask = feasibility_mask(targets, cfg.max_page, widths=widths, styles=styles)
    shares = generation_shares(BalanceState.empty(targets), targets, cfg.n_lines)
    plan = plan_joint(shares, targets, mask)
    tag = "baseline (квоты 0.40/0.25/0.25/0.10, без новых начертаний/измерений)" if baseline else "current"
    print(f"[{tag}] сетка {mask.shape}, маска: закрыто {int((~mask).sum())} из {mask.size} клеток, "
          f"open {int(mask.sum())}")
    print(f"[{tag}] план: max_error_pp={plan.max_error_pp:.3f} (порог tolerance {cfg.tolerance_pp}), "
          f"unreachable={len(plan.unreachable)}")
    if plan.unreachable:
        print(f"[{tag}] недостижимые бины: {', '.join(plan.unreachable[:12])}"
              + (" ..." if len(plan.unreachable) > 12 else ""))
    by_style = mask.any(axis=(0, 2, 3)).astype(int)
    bins = targets.axes["style"].bins
    print(f"[{tag}] открытые клетки по стилю: "
          + ", ".join(f"{label} {n}" for label, n in zip(bins, by_style)))
    by_font = mask.any(axis=(1, 2, 3)).astype(int)
    print(f"[{tag}] шрифты с открытыми клетками: {int((by_font > 0).sum())} из {len(by_font)}")
    unmeasured = sorted({font for font in targets.axes["font"].bins if font not in {f for f, _ in widths}})
    if unmeasured:
        print(f"[{tag}] семейства без замера в EM_PER_CHAR (берут DEFAULT {DEFAULT_EM_PER_CHAR}): {', '.join(unmeasured)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--instantiate", action="store_true", help="собрать статические начертания из variable")
    parser.add_argument("--inspect", action="store_true", help="имена/начертания файлов data/fonts/ka")
    parser.add_argument("--measure", action="store_true", help="замер em-ширин и таблица EM_PER_CHAR")
    parser.add_argument("--verify", action="store_true", help="офлайн-проверка маски и плана")
    parser.add_argument("--baseline", action="store_true", help="для --verify: исходное состояние до правок")
    args = parser.parse_args(argv)
    if not any([args.instantiate, args.inspect, args.measure, args.verify]):
        parser.print_help()
        return 2
    if args.instantiate:
        made: list[Path] = []
        for family, (source_name, ps_base) in VARIABLE_SOURCES.items():
            source = FONT_DIR / source_name
            if not source.is_file():
                print(f"SKIP {family}: нет источника {source_name}")
                continue
            made.extend(instantiate(family, source, ps_base, FONT_DIR))
        for path in made:
            print(f"made {path.relative_to(REPO).as_posix()} ({path.stat().st_size // 1024} КБ)")
    if args.inspect:
        for path in sorted(FONT_DIR.iterdir()):
            if path.suffix.lower() in (".ttf", ".otf"):
                meta = font_meta(path)
                print(f"{meta['file']:38s} family={meta['family']!r} typo={meta['typo_family']!r} "
                      f"sub={meta['subfamily']!r} ps={meta['ps']!r} variable={meta['variable']} "
                      f"-> {style_of(meta)}")
    if args.measure:
        table = measure()
        print("\nEM_PER_CHAR:")
        for (family, style), em in sorted(table.items()):
            print(f'    ("{family}", "{style}"): {em},')
    if args.verify:
        verify(baseline=args.baseline)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())