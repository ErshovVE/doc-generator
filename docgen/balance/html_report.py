"""
balance_report.html -- тот же отчёт, что balance_report.yaml, графиками.

Один самодостаточный файл: графики -- inline SVG, без внешних скриптов и
шрифтов, открывается без интернета; светлая и тёмная тема -- по настройке
системы. Пишется в конце каждого прогона и при --report-only.
"""
from __future__ import annotations

import math
from html import escape
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .state import write_atomic

_W, _H = 860, 220  # размер области графика (viewBox), px
_PAD_L, _PAD_B, _PAD_T = 44, 46, 10
_PHASE_COLORS = {"input": "var(--c-input)", "0": "var(--c-existing)", "1": "var(--c-p1)", "2": "var(--c-p2)",
                 "restored": "var(--c-gray)"}
_PHASE_NAMES = {"input": "входной датасет", "0": "готовые документы", "1": "фаза 1 (обычные документы)",
                "2": "фаза 2 (однострочные страницы)", "restored": "восстановленные строки (без meta)"}
_STATUS = {"ok": ("в допуске", "ok"), "warn": ("предупреждение", "warn"), "fail": ("вне допуска", "fail"),
           "empty": ("нет данных", "empty")}
_AXIS_NAMES = {
    "font": "Шрифт", "size": "Кегль, pt", "style": "Стиль", "underline": "Подчёркивание", "length": "Длина строки",
    "lang": "Язык", "has_number": "Есть число", "number_digits": "Длина числа, цифр", "has_punct": "Есть знаки",
    "punct_mark": "Знаки препинания",
}
_GROUP_NAMES = {"ru_lower": "Русские строчные", "ru_upper": "Русские заглавные", "en_lower": "Английские строчные",
                "en_upper": "Английские заглавные", "digits": "Цифры", "punct": "Знаки", "other": "Прочее"}

_CSS = """
:root{--bg:#fbfbfa;--surface:#fff;--ink:#141413;--ink2:#52514e;--muted:#898781;--grid:#e6e5df;--base:#c3c2b7;
--c-act:#2a78d6;--c-tgt:#52514e;--c-floor:#e34948;--c-input:#8a8983;--c-existing:#1baf7a;--c-p1:#2a78d6;
--c-p2:#eb6834;--c-gray:#c9c8c1;--ok:#0c8a0c;--warn:#b77d00;--fail:#c93232;--bd:rgba(0,0,0,.1)}
@media (prefers-color-scheme:dark){:root{--bg:#1a1a19;--surface:#222221;--ink:#f0efec;--ink2:#c3c2b7;
--grid:#2e2e2c;--base:#45453f;--c-act:#3987e5;--c-tgt:#c3c2b7;--c-p1:#3987e5;--c-p2:#d95926;--c-gray:#55554f;
--ok:#4fbf4f;--warn:#e3a92a;--fail:#e66767;--bd:rgba(255,255,255,.12)}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:960px;margin:0 auto;padding:28px 16px 48px}h1{font-size:24px;font-weight:600;margin:0 0 4px}
h2{font-size:18px;font-weight:600;margin:36px 0 6px}h3{font-size:15px;font-weight:600;margin:22px 0 4px}
.sub{color:var(--ink2);margin:0 0 20px}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}
.kpi{background:var(--surface);border:1px solid var(--bd);border-radius:10px;padding:12px 14px}
.kpi b{display:block;font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}.kpi span{color:var(--ink2);font-size:13px}
.legend{display:flex;flex-wrap:wrap;gap:14px;font-size:12px;color:var(--ink2);margin:4px 0}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}
.legend i.line{height:0;border-top:2px dashed var(--c-tgt);border-radius:0;width:14px;vertical-align:3px}
.legend i.floor{height:0;border-top:2px dotted var(--c-floor);border-radius:0;width:14px;vertical-align:3px}
svg{width:100%;height:auto;display:block}svg text{fill:var(--muted);font-size:11px;font-family:inherit}
table{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
td,th{padding:6px 8px;border-bottom:1px solid var(--bd);text-align:left}th{color:var(--ink2);font-weight:500}
.badge{font-size:12px;padding:2px 8px;border-radius:999px;border:1px solid currentColor;white-space:nowrap}
.ok{color:var(--ok)}.warn{color:var(--warn)}.fail{color:var(--fail)}.empty{color:var(--muted)}
.note{color:var(--ink2);font-size:13px;margin:2px 0 0}code{font-size:13px}
"""


def _svg_open(height: int = _H) -> List[str]:
    return [f'<svg viewBox="0 0 {_W} {height}" role="img">']


def _y_axis(parts: List[str], top: float, height: int, fmt: str) -> None:
    plot_h = height - _PAD_B - _PAD_T
    for k in range(5):
        value = top * k / 4
        y = height - _PAD_B - plot_h * k / 4
        parts.append(f'<line x1="{_PAD_L}" x2="{_W}" y1="{y:.1f}" y2="{y:.1f}" stroke="var(--grid)"/>')
        parts.append(f'<text x="{_PAD_L - 6}" y="{y + 4:.1f}" text-anchor="end">{fmt.format(value)}</text>')


def _x_labels(parts: List[str], labels: Sequence[str], step: float, height: int) -> None:
    rotate = len(labels) > 14 and max(map(len, labels)) > 2
    for i, label in enumerate(labels):
        x = _PAD_L + step * (i + 0.5)
        y = height - _PAD_B + 14
        attrs = f'transform="rotate(-50 {x:.1f} {y:.1f})" text-anchor="end"' if rotate else 'text-anchor="middle"'
        parts.append(f'<text x="{x:.1f}" y="{y:.1f}" {attrs}>{escape(label)}</text>')


def _polyline(values: Sequence[Optional[float]], step: float, scale, height: int, css: str) -> str:
    points = [f"{_PAD_L + step * (i + 0.5):.1f},{height - _PAD_B - scale(v):.1f}"
              for i, v in enumerate(values) if v is not None]
    return f'<polyline points="{" ".join(points)}" fill="none" {css}/>' if len(points) > 1 else ""


def _log_axis(parts: List[str], top: float, height: int) -> None:
    plot_h = height - _PAD_B - _PAD_T
    for power in range(int(math.log10(top)) + 1):
        y = height - _PAD_B - math.log10(10 ** power + 1) / math.log10(top + 1) * plot_h
        parts.append(f'<line x1="{_PAD_L}" x2="{_W}" y1="{y:.1f}" y2="{y:.1f}" stroke="var(--grid)"/>')
        parts.append(f'<text x="{_PAD_L - 6}" y="{y + 4:.1f}" text-anchor="end">{10 ** power:,}</text>'.replace(",", " "))


def bars_chart(labels: Sequence[str], series: Sequence[Tuple[str, Sequence[float]]], target: Sequence[float],
               floor: Optional[Sequence[Optional[float]]] = None, percent: bool = True,
               bar_colors: Optional[Sequence[str]] = None, height: int = _H, log: bool = False) -> str:
    """Столбцы (одна серия или стопка серий) + пунктир цели (+ точечный пол).
    log=True -- логарифмическая шкала: редкие значения (ъ, ё) не сливаются с нулём."""
    totals = [sum(values[i] for _, values in series) for i in range(len(labels))]
    top = max(max(totals, default=0), max(target, default=0)) * 1.12 or 1
    plot_h = height - _PAD_B - _PAD_T
    step = (_W - _PAD_L) / max(len(labels), 1)
    bar_w = min(step * 0.72, 26)

    def scale(v: float) -> float:
        if log:
            return math.log10(v + 1) / math.log10(top + 1) * plot_h
        return v / top * plot_h

    parts = _svg_open(height)
    if log:
        _log_axis(parts, top, height)
    else:
        _y_axis(parts, top, height, "{:.1f}%" if percent else "{:.0f}")
    for i in range(len(labels)):
        y = height - _PAD_B
        x = _PAD_L + step * (i + 0.5) - bar_w / 2
        for s, (name, values) in enumerate(series):
            h = scale(y_top := sum(v[i] for _, v in series[: s + 1])) - scale(y_top - values[i]) if log else scale(values[i])
            color = bar_colors[i] if bar_colors else _PHASE_COLORS.get(name, "var(--c-act)")
            tip = f"{labels[i]} — {_PHASE_NAMES.get(name, name)}: {values[i]:.2f}{'%' if percent else ''}"
            parts.append(f'<rect x="{x:.1f}" y="{y - h:.1f}" width="{bar_w:.1f}" height="{max(h, 0):.1f}" '
                         f'fill="{color}"><title>{escape(tip)}</title></rect>')
            y -= h
    parts.append(f'<line x1="{_PAD_L}" x2="{_W}" y1="{height - _PAD_B}" y2="{height - _PAD_B}" stroke="var(--base)"/>')
    parts.append(_polyline(target, step, scale, height, 'stroke="var(--c-tgt)" stroke-width="2" stroke-dasharray="5 4"'))
    if floor:
        parts.append(_polyline(floor, step, scale, height,
                               'stroke="var(--c-floor)" stroke-width="2" stroke-dasharray="2 3"'))
    _x_labels(parts, labels, step, height)
    parts.append("</svg>")
    return "".join(parts)


def hbars_chart(rows: Sequence[Tuple[str, float, float]]) -> str:
    """Горизонтальные пары «цель / факт» для категориальных осей, %."""
    row_h, label_w = 30, 150
    height = row_h * len(rows) + 24
    top = max([max(t, a) for _, t, a in rows] + [1]) * 1.1
    width = _W - label_w - 60
    parts = _svg_open(height)
    for i, (label, target, actual) in enumerate(rows):
        y = 8 + i * row_h
        parts.append(f'<text x="{label_w - 8}" y="{y + 15}" text-anchor="end">{escape(label)}</text>')
        for k, (value, color) in enumerate(((target, "var(--c-gray)"), (actual, "var(--c-act)"))):
            w = value / top * width
            parts.append(f'<rect x="{label_w}" y="{y + k * 11}" width="{w:.1f}" height="9" rx="2" fill="{color}">'
                         f'<title>{escape(label)}: {"цель" if k == 0 else "факт"} {value:.2f}%</title></rect>')
        parts.append(f'<text x="{label_w + actual / top * width + 6:.1f}" y="{y + 19}">{actual:.1f}%</text>')
    parts.append("</svg>")
    return "".join(parts)


def _badge(status: str) -> str:
    text, css = _STATUS.get(status, (status, "empty"))
    return f'<span class="badge {css}">{text}</span>'


def _legend(items: Sequence[Tuple[str, str]]) -> str:
    return '<div class="legend">' + "".join(f"<span><i {cls}></i>{escape(t)}</span>" for cls, t in items) + "</div>"


def _axis_section(name: str, axis: dict) -> str:
    bins = axis["bins"]
    labels = list(bins)
    target = [bins[b]["target"] * 100 for b in labels]
    actual = [bins[b]["actual"] * 100 for b in labels]
    head = f'<h3>{escape(_AXIS_NAMES.get(name, name))} {_badge(axis["status"])}</h3>'
    note = f'<p class="note">{escape(axis["note"])}</p>' if axis.get("note") else ""
    if len(labels) <= 5:
        return head + note + hbars_chart(list(zip(labels, target, actual)))
    return head + note + bars_chart(labels, [("act", actual)], target)


def _length_section(axis: dict, by_phase: Dict[str, List[int]], floor: float) -> str:
    labels = list(axis["bins"])
    total = sum(sum(v) for v in by_phase.values()) or 1
    series = [(phase, [c / total * 100 for c in counts]) for phase, counts in by_phase.items()]
    target = [axis["bins"][b]["target"] * 100 for b in labels]
    plateau = [t for t in target if abs(t - target[0]) < 1e-9]
    floor_line = [floor * sum(plateau) / len(plateau) if t < target[0] - 1e-9 else None for t in target]
    legend = _legend([(f'style="background:{_PHASE_COLORS.get(p, "var(--c-act)")}"', _PHASE_NAMES.get(p, p))
                      for p in by_phase] + [('class="line"', "цель"), ('class="floor"', f"пол хвоста {floor:.0%}")])
    return (f'<h3>Длина строки, символов {_badge(axis["status"])}</h3>'
            + (f'<p class="note">{escape(axis["note"])}</p>' if axis.get("note") else "")
            + legend + bars_chart(labels, series, target, floor_line))


def _chars_section(chars: dict) -> str:
    parts = ["<h2>Покрытие алфавита</h2>",
             '<p class="sub">Каждый символ группы — не реже пола (доля от средней частоты символа группы, '
             'пунктир). Шкала логарифмическая. Красным — символы ниже пола, «нет» — не встретились ни разу.</p>']
    for group, data in chars.items():
        counts = data["counts"]
        labels = list(counts)
        values = [float(counts[c]) for c in labels]
        colors = ["var(--c-floor)" if counts[c] < data["floor"] else "var(--c-act)" for c in labels]
        missing = f' <span class="note">нет: <code>{escape(data["missing"])}</code></span>' if data["missing"] else ""
        parts.append(f'<h3>{escape(_GROUP_NAMES.get(group, group))} {_badge(data["status"])}{missing}</h3>')
        parts.append(bars_chart(labels, [("act", values)], [data["floor"]] * len(labels), percent=False,
                                bar_colors=colors, height=180, log=True))
    return "".join(parts)


def _summary_table(axes: dict, chars: dict) -> str:
    rows = [f'<tr><td>{escape(_AXIS_NAMES.get(a, a))}</td><td>{_badge(v["status"])}</td>'
            f'<td>{v["max_dev_pp"]:.2f}</td><td>{v["tv"]:.3f}</td></tr>' for a, v in axes.items()]
    rows += [f'<tr><td>Символы: {escape(_GROUP_NAMES.get(g, g))}</td><td>{_badge(v["status"])}</td>'
             f'<td colspan="2">{"нет: " + escape(v["missing"]) if v["missing"] else ""}'
             f'{" ниже пола: " + escape("".join(v["below_floor"])) if v["below_floor"] else ""}</td></tr>'
             for g, v in chars.items()]
    return ('<table><tr><th>Ось</th><th>Статус</th><th>Макс. отклонение, п.п.</th><th>TV</th></tr>'
            + "".join(rows) + "</table>")


def _unique_section(unique: Optional[dict]) -> str:
    if not unique or not unique["lines"]:
        return ""
    rows = "".join(f'<tr><td>{escape(r["bin"])}</td><td>{r["lines"]}</td><td>{r["unique"]}</td>'
                   f'<td>{r["share"]:.1%}</td></tr>' for r in unique["by_length"])
    return ('<h2>Уникальность текстов</h2>'
            f'<p class="note">Строк с многоточием из трёх точек: {unique.get("ellipsis_lines", 0)}. '
            f'Уникальных текстов: {unique["unique"]} из {unique["lines"]} ({unique["share"]:.1%}). '
            'Считается по точному совпадению текста, шрифт и кегль не учитываются: короткие строки повторяются '
            'чаще всего.</p>'
            f'<table><tr><th>Длина</th><th>Строк</th><th>Уникальных</th><th>Доля</th></tr>{rows}</table>')


_STAGE_NAMES = {"generate": "генерация docx", "convert": "конвертация в PDF", "harvest": "отбор строк и кропы"}


def _timing_table(timing: Optional[dict]) -> str:
    if not timing or not timing["seconds"]:
        return ('<p class="note">Время генерации ещё не записано: оно считается с запусков, где уже есть '
                '<code>runs.jsonl</code>.</p>')
    rows = "".join(f"<tr><td>{escape(_STAGE_NAMES.get(k, k))}</td><td>{v:.0f} с</td></tr>"
                   for k, v in timing["stage_seconds"].items())
    return (f'<h3>Время</h3><p class="note">{escape(timing["duration"])} за {timing["runs"]} запуск(а), '
            f'добавлено {timing["lines_added"]} строк ({timing["lines_per_minute"] or 0:.0f} строк/мин). '
            'Этапы пакетов (без готовых документов):</p>'
            f'<table><tr><th>Этап</th><th>Всего</th></tr>{rows}</table>')


def render(report: dict, length_by_phase: Dict[str, List[int]], length_floor: float, title: str) -> str:
    axes, chars = report["axes"], report.get("chars", {})
    balanced = report.get("balanced")
    worst = max((v["max_dev_pp"] for v in axes.values() if v["status"] != "empty"), default=0.0)
    kpis = [
        (f'{report["n_lines_total"]:,}'.replace(",", " "), "строк в датасете"),
        (f'{report["n_lines_generated"]:,}'.replace(",", " "), "из них сгенерировано"),
        (f"{worst:.2f} п.п.", "макс. отклонение по осям"),
        ("выровнено" if balanced else "не выровнено", "итог"),
    ]
    timing = report.get("timing")
    if timing and timing["seconds"]:
        kpis.append((timing["duration"], f'время генерации, {timing["lines_per_minute"] or 0:.0f} строк/мин'))
    body = ['<main>', f"<h1>{escape(title)}</h1>",
            '<p class="sub">Итог балансировщика строк OCR: цель и факт по каждой оси.</p>',
            '<div class="kpis">' + "".join(f"<div class='kpi'><b>{escape(v)}</b><span>{escape(k)}</span></div>"
                                          for v, k in kpis) + "</div>",
            "<h2>Сводка</h2>", _summary_table(axes, chars), _timing_table(timing),
            "<h2>Оси</h2>", _legend([('style="background:var(--c-act)"', "факт"),
                                     ('style="background:var(--c-gray)"', "цель (горизонтальные)"),
                                     ('class="line"', "цель (столбцы)")])]
    for name, axis in axes.items():
        if name == "length":
            body.append(_length_section(axis, length_by_phase, length_floor))
        elif axis["status"] != "empty":
            body.append(_axis_section(name, axis))
    if chars:
        body.append(_chars_section(chars))
    body.append(_unique_section(report.get("unique")))
    body.append("</main>")
    return (f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title>'
            f"<style>{_CSS}</style></head><body>{''.join(body)}</body></html>")


def write_html(path: Path, report: dict, length_by_phase: Dict[str, List[int]], length_floor: float) -> None:
    write_atomic(path, render(report, length_by_phase, length_floor, "Баланс датасета строк"))
