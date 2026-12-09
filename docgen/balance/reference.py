"""
Вход балансировщика: уже существующий датасет или прошлый прогон.

- `*.json` -- balance_state.json прошлого прогона, известны все оси;
- иначе -- датасет `path\\ttext` построчно (допускается хвост `\\tw\\th` --
  размер кропа, как у ocr_markup с append_crop_size): из текста считаются длина,
  язык и числа, шрифт/кегль/стиль неизвестны и в эти оси не идут.
"""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from .features import text_features
from .output import split_crop_size
from .state import BalanceState
from .targets import Targets


def load_reference(path: Path, targets: Targets, allowed: Iterable[str] | None = None) -> BalanceState:
    """allowed -- языки прогона (base_languages по ключам balancer.lang) для
    контекстной детекции языка строк датасета; None -- слепое прежнее поведение."""
    if path.suffix.lower() == ".json":
        return BalanceState.read(path, targets)

    state = BalanceState.empty(targets)
    with open(path, "r", encoding="utf-8") as f:
        for lineno, raw in enumerate(f, start=1):
            line = raw.rstrip("\r\n")
            if not line:
                continue
            if "\t" not in line:
                raise ValueError(f"{path}: line {lineno}: expected 'path<TAB>text', got {line[:80]!r}")
            # Текст -- всё после первого таба (в самом тексте таб допустим),
            # без необязательного хвоста "\t{w}\t{h}" с размером кропа.
            text = split_crop_size(line.split("\t", 1)[1])[0]
            state.add(targets.locate(text_features(text, allowed)))
            for char in text:
                if not char.isspace():
                    state.chars[char] = state.chars.get(char, 0) + 1
    return state
