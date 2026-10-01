"""
Счётчик уникальных текстов датасета.

Строки фазы 2 собираются из небольших наборов слов, цифр и знаков, поэтому
короткие бины длины на больших объёмах повторяются. Счётчик показывает, сколько
строк с уникальным текстом (точное совпадение) и как это распределено по длине.
Шрифт, кегль и стиль не учитываются: одинаковый текст другим шрифтом -- другой
пример для OCR, но не другой текст.

Множество хешей строится при открытии датасета одним проходом по dataset.tsv
(2 млн строк -- секунды), на диск не пишется.
"""
from __future__ import annotations

from typing import Dict, List


class UniqueTexts:
    def __init__(self, bin_width: int = 10, max_bins: int = 26):
        self.bin_width = bin_width
        self.max_bins = max_bins
        self._seen = set()
        self.lines = 0
        self.unique = 0
        self.ellipsis_lines = 0  # строки с многоточием из трёх точек подряд: модель обязана его уметь
        self._by_bin: Dict[int, List[int]] = {}  # бин длины -> [строк, уникальных]

    def _bin(self, text: str) -> int:
        return min(max(len(text) - 1, 0) // self.bin_width, self.max_bins - 1)

    def add(self, text: str) -> bool:
        """Учитывает строку; True -- такого текста ещё не было."""
        key = hash(text)  # хеш в рамках процесса: множество строится заново при каждом открытии
        if "..." in text:
            self.ellipsis_lines += 1
        row = self._by_bin.setdefault(self._bin(text), [0, 0])
        row[0] += 1
        self.lines += 1
        if key in self._seen:
            return False
        self._seen.add(key)
        row[1] += 1
        self.unique += 1
        return True

    @property
    def share(self) -> float:
        return self.unique / self.lines if self.lines else 1.0

    def summary(self) -> dict:
        """{"lines", "unique", "share", "ellipsis_lines", "by_length": [{"bin", "lines", "unique", "share"}]}."""
        rows = []
        for index in sorted(self._by_bin):
            lines, unique = self._by_bin[index]
            lo = index * self.bin_width + 1
            label = f"{lo}-{lo + self.bin_width - 1}" if index < self.max_bins - 1 else f"{lo}+"
            rows.append({"bin": label, "lines": lines, "unique": unique, "share": round(unique / lines, 4)})
        return {"lines": self.lines, "unique": self.unique, "share": round(self.share, 4),
                "ellipsis_lines": self.ellipsis_lines, "by_length": rows}
