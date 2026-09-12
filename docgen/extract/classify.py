"""
Regex/heuristic field classifier -- turns a block/cell's raw text into
FieldSlots.

_KIND_PATTERNS values MUST reuse docgen/content/kinds.py's column_kinds
string keys ("tax_id", "reg_number", "date", "amount", "phone", "iban",
"postal_code", "email", "bank_account", "card_number", "passport",
"snils") wherever they overlap, so docgen/fill/pipeline.py can map
FieldSlot.kind -> Faker/Mimesis provider with zero translation layer.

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
    # RU internal passport: 4-digit series + space + 6-digit number
    # (ГОСТ "серия номер" convention). Doesn't collide with tax_id/
    # reg_number -- the space means neither "4510" (4 digits) nor
    # "123456" (6 digits) is a contiguous 10/12/13/15-digit run -- but
    # must come before postal_code below, or postal_code's bare 6-digit
    # pattern claims the number half first and leaves the series
    # unclassified (and mislabeled as a postal code).
    ("passport", re.compile(r"(?<!\d)\d{4}\s\d{6}(?!\d)")),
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
    # Bank card number: 16 digits, optionally grouped in 4s by a space or
    # dash (each gap independently optional). Must come before phone for
    # the same reason bank_account does -- phone's pattern would otherwise
    # claim it first (confirmed: "номер карты 4276 1234 5678 9012" was
    # misclassified as "phone" before this pattern existed).
    ("card_number", re.compile(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")),
    # SNILS (RU individual insurance account number): always written
    # "XXX-XXX-XXX YY" -- dashes internally, a space before the 2-digit
    # checksum. Must come before phone for the same reason as above
    # (confirmed: "СНИЛС 123-456-789 00" was misclassified as "phone").
    ("snils", re.compile(r"(?<!\d)\d{3}-\d{3}-\d{3}\s\d{2}(?!\d)")),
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
