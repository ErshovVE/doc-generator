"""
Pure text-similarity helpers used by refine.py to compare a structured
LLM-vision extraction against an independent raw-OCR transcription of the
same image. No LLM/IO here at all -- this module is importable and
testable with zero network/API dependency.
"""
from __future__ import annotations

import difflib
from typing import List

from .schema import TemplateBlock


def block_text(blocks: List[TemplateBlock]) -> str:
    """Join block/cell text in document order, tables flattened row-by-row."""
    lines: List[str] = []
    for block in blocks:
        if block.text:
            lines.append(block.text)
        if block.table_rows:
            for row in block.table_rows:
                for cell in row:
                    lines.append(cell.text or "")
    return "\n".join(lines)


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def diff_summary(a: str, b: str, context: int = 2) -> str:
    diff = difflib.unified_diff(
        a.splitlines(),
        b.splitlines(),
        fromfile="structured",
        tofile="transcript",
        n=context,
        lineterm="",
    )
    return "\n".join(diff)
