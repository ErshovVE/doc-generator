"""
Вход балансировщика: уже существующий датасет или прошлый прогон.

- `*.json` -- balance_state.json прошлого прогона, известны все оси;
- иначе -- датасет `path\\ttext` построчно: из текста считаются длина,
  язык и числа, шрифт/кегль/стиль неизвестны и в эти оси не идут.
"""
from __future__ import annotations

from pathlib import Path

from .features import text_features
from .state import BalanceState
from .targets import Targets


def load_reference(path: Path, targets: Targets) -> BalanceState:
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
            # Текст -- всё после первого таба: в самом тексте таб допустим.
            text = line.split("\t", 1)[1]
            state.add(targets.locate(text_features(text)))
            for char in text:
                if not char.isspace():
                    state.chars[char] = state.chars.get(char, 0) + 1
    return state
