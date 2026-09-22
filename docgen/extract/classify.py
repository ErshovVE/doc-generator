"""
Regex/heuristic field classifier -- turns a block/cell's raw text into
FieldSlots.

_KIND_PATTERNS values MUST reuse docgen/content/kinds.py's column_kinds
(or slot_only_kinds, e.g. "checkbox") string keys ("tax_id", "reg_number", "date", "amount", "phone", "iban",
"postal_code", "email", "bank_account", "card_number", "passport",
"snils", "kpp", "vin", "ip_address", "url", "percent") wherever they
overlap, so docgen/fill/pipeline.py can map FieldSlot.kind -> Faker/
Mimesis provider with zero translation layer.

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
    # A form checkbox, already turned into a ☐/☒ glyph by pdf_layout.py
    # (_collect_checkbox_words). Single characters no other pattern can
    # match, so its position in this list doesn't matter.
    ("checkbox", re.compile("[\u2610\u2612]")),
    ("reg_number", re.compile(r"(?<!\d)\d{15}(?!\d)|(?<!\d)\d{13}(?!\d)")),  # OGRN (RU): 13 or 15 digits
    ("tax_id", re.compile(r"(?<!\d)\d{12}(?!\d)|(?<!\d)\d{10}(?!\d)")),  # INN (RU) / loose SSN-ish: 10 or 12 digits
    ("kpp", re.compile(r"(?<!\d)\d{9}(?!\d)")),  # RU tax registration reason code: 9 digits
    # RU internal passport: 4-digit series + space + 6-digit number
    # (ГОСТ "серия номер" convention). Doesn't collide with tax_id/
    # reg_number -- the space means neither "4510" (4 digits) nor
    # "123456" (6 digits) is a contiguous 10/12/13/15-digit run -- but
    # must come before postal_code below, or postal_code's bare 6-digit
    # pattern claims the number half first and leaves the series
    # unclassified (and mislabeled as a postal code).
    ("passport", re.compile(r"(?<!\d)\d{4}\s\d{6}(?!\d)")),
    # http(s) URL. Must come before ip_address -- a URL can embed a bare
    # IP as its host ("http://192.168.1.1/page"); the longer, more
    # specific match should claim the whole thing, not just the host.
    # Simple/approximate on purpose (matches this codebase's existing
    # phone/iban patterns): stops at whitespace/quotes/angle brackets, so
    # trailing sentence punctuation right after a URL can get swept in too.
    ("url", re.compile(r"https?://[^\s<>\"]+")),
    # IPv4, each octet validated to 0-255. Must come before date -- date's
    # `\d{1,2}[./]\d{1,2}[./]\d{2,4}` pattern can't actually match a typical
    # dotted-quad substring (the required 2-4 digit "year" group doesn't
    # line up with IPv4's usual 1-3 digit octets), but ip_address is kept
    # ahead of it anyway so any edge case is decided in ip_address's favor,
    # not left to accidental non-collision.
    ("ip_address", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b")),
    # A span of years ("2021 - 2024", "2015-2018", "2019–2023"): a CV's or
    # a record's period, variable data like any date. Must come before
    # phone, whose broad digit/dash/space pattern otherwise claimed it
    # ("Data Scientist 2021 - 2024" came out with a fake phone number);
    # the unspaced forms used to match nothing and were copied verbatim.
    ("year_range", re.compile(r"(?<!\d)(?:19|20)\d{2}\s*[-\u2013\u2014]\s*(?:19|20)\d{2}(?!\d)")),
    ("date", re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b")),
    # \b only after the letter-based markers (руб/USD/EUR) -- a symbol-only
    # marker (₽/$/€) is never itself a \w char, so a trailing \b after it
    # can never match (both neighbors are non-word), which silently made
    # those three branches dead code before this fix.
    ("amount", re.compile(r"\b\d[\d\s]*[.,]\d{2}\s?(?:руб\.?\b|₽|\$|USD\b|EUR\b|€)", re.IGNORECASE)),
    # A percentage's digits could in principle be exactly 9/10/12/13/15
    # digits long and get claimed by kpp/tax_id/reg_number first instead
    # (those patterns don't require a trailing marker the way amount/
    # percent do) -- accepted as a not-worth-solving edge case, since a
    # percentage value that many digits long essentially never occurs.
    ("percent", re.compile(r"\b\d+(?:[.,]\d+)?\s?%")),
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
    # VIN (17 chars, letters A-Z/digits, excluding I/O/Q -- never used in
    # real VINs to avoid confusion with 1/0). Never collides with phone
    # (which only matches digits/-/space/parens, no letters), so ordering
    # relative to it doesn't matter in practice.
    ("vin", re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b")),
    ("phone", re.compile(r"\+?\d[\d\-\s()]{8,}\d")),
]

# A LAW citation ("Федеральным законом № 152 от 27.07.2006 г. «О персональных
# данных»") embeds a real date, but that date identifies one specific,
# already-enacted law -- it's boilerplate, not form data. Left to the
# ordinary "date" pattern above, it was classified as a variable FieldSlot
# like any other date and randomized on every fill, producing a document
# that cites a law dated some other, nonexistent day. Matched separately,
# before the main pass, so its date span can be pre-claimed (excluded)
# below rather than ever competing for a "date" match.
#
# Deliberately anchored on a "закон*" stem immediately before "№" (not just
# any "№ <N> от <date>"): that bare shape is also exactly how a real
# document's OWN reference number reads -- "Счет-фактура №972 от
# 31.07.2024", "Товарная накладная № 48 от 23.03.2020" -- and those dates
# must stay classified as ordinary variable "date" slots (confirmed against
# templates/schet_faktura.yaml and templates/torg12_v1.yaml, which already
# carry real "date" FieldSlots on exactly this shape). An earlier version
# of this pattern matched any "№ ... от ..." unconditionally and would have
# frozen those invoices' own dates permanently identical across every
# generated document -- a regression, not a fix.
_CITATION_DATE_RE = re.compile(
    r"закон\w*\s+№\s*\d+[\d\-]*\s*от\s*(\d{1,2}[./]\d{1,2}[./]\d{2,4})", re.IGNORECASE
)


def classify_text(text: str) -> List[FieldSlot]:
    """Run every pattern (in priority order), keep non-overlapping matches
    -- the first pattern to claim a span wins it; a later pattern's match
    is dropped if it overlaps a span already claimed.

    A "\t" is a hard boundary: pdf_layout.py joins a row's separate cells
    or fragments with tabs, and patterns whose character classes include
    whitespace (amount's `[\d\s]*`, phone's) otherwise swallowed one cell
    into the next -- "2\t1625.93 ₽" became a single amount, and filling it
    dropped both the quantity and the tab that kept the columns apart."""
    if not text:
        return []
    if "\t" in text:
        slots: List[FieldSlot] = []
        offset = 0
        for segment in text.split("\t"):
            for slot in _classify_segment(segment):
                slot.start += offset
                slot.end += offset
                slots.append(slot)
            offset += len(segment) + 1
        return slots
    return _classify_segment(text)


def _classify_segment(text: str) -> List[FieldSlot]:
    if not text:
        return []

    # Pre-claim citation-date spans (see _CITATION_DATE_RE) with no
    # corresponding slot, so no pattern below -- "date" included -- can
    # claim them.
    claimed: List[tuple] = [m.span(1) for m in _CITATION_DATE_RE.finditer(text)]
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
