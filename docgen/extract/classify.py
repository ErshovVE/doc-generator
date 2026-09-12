"""
Regex/heuristic field classifier -- turns a block/cell's raw text into
FieldSlots.

_KIND_PATTERNS values MUST reuse docgen/content/kinds.py's column_kinds
string keys ("tax_id", "reg_number", "date", "amount", "phone", "iban",
"postal_code", "email", "bank_account") wherever they overlap, so
docgen/fill/pipeline.py can map FieldSlot.kind -> Faker/Mimesis provider
with zero translation layer.

Pattern order is a priority order, not an arbitrary dict order: a 13-digit
OGRN-shaped run of digits must never also register as a 10/12-digit tax_id
match on an overlapping span -- the same kind of ambiguity
docgen/stats.py::_STANDALONE_NUMBER_RE already has to reason about ("a
token like COVID19 contributes to both a word and a number").
"""
from __future__ import annotations

import re
from typing import List

from .schema import FieldSlot

# Order matters: earlier patterns win ties on overlapping spans (see
# classify_text's `claimed` list below). More specific/longer patterns first.
_KIND_PATTERNS = [
    ("reg_number", re.compile(r"(?<!\d)\d{15}(?!\d)|(?<!\d)\d{13}(?!\d)")),  # OGRN (RU): 13 or 15 digits
    ("tax_id", re.compile(r"(?<!\d)\d{12}(?!\d)|(?<!\d)\d{10}(?!\d)")),  # INN (RU) / loose SSN-ish: 10 or 12 digits
    ("date", re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b")),
    # \b only after the letter-based markers (руб/USD/EUR) -- a symbol-only
    # marker (₽/$/€) is never itself a \w char, so a trailing \b after it
    # can never match (both neighbors are non-word), which silently made
    # those three branches dead code before this fix.
    ("amount", re.compile(r"\b\d[\d\s]*[.,]\d{2}\s?(?:руб\.?\b|₽|\$|USD\b|EUR\b|€)", re.IGNORECASE)),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b")),
    ("email", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
    ("postal_code", re.compile(r"\b\d{6}\b|\b\d{5}(?:-\d{4})?\b")),
    # Must come after iban -- an IBAN's digit run alone can be exactly 20
    # digits (e.g. "DE89370400440532013000"'s digits after the 2-letter
    # country code), and bank_account must not steal that span from the
    # more specific iban match. Must come before phone -- phone's pattern
    # is a broad catch-all for any long digit run and would otherwise claim
    # a bank account number first, mislabeling it as a phone number.
    ("bank_account", re.compile(r"(?<!\d)\d{20}(?!\d)")),  # RU checking/correspondent account: 20 digits
    ("phone", re.compile(r"\+?\d[\d\-\s()]{8,}\d")),
]


def classify_text(text: str) -> List[FieldSlot]:
    """Run every pattern (in priority order), keep non-overlapping matches
    -- the first pattern to claim a span wins it; a later pattern's match
    is dropped if it overlaps a span already claimed."""
    if not text:
        return []

    claimed: List[tuple] = []  # (start, end)
    slots: List[FieldSlot] = []
    for kind, pattern in _KIND_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.span()
            if any(start < c_end and end > c_start for c_start, c_end in claimed):
                continue
            claimed.append((start, end))
            slots.append(FieldSlot(start=start, end=end, kind=kind, raw_text=match.group(0)))

    slots.sort(key=lambda s: s.start)
    return slots
