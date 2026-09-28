"""
Which source page overflowed onto an extra generated page, by how much,
and what to change in the template so it fits -- the concrete recipe
behind compare_to_source's "page count differs" warning.

Generated pages are matched to source pages by the words they share:
docgen.fill copies every character outside a field slot verbatim, so a
form's labels survive and identify their page even though the field
values are fake. Consecutive generated pages that match the same source
page are that page plus its spill; the spill's content height (first to
last ink on the extra page) is what the source page needs to absorb.

    hints = overflow_hints_for_pdfs(source_pdf, generated_pdf, {0: 73.8})
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set

import pdfplumber

# Shortest word used for matching: skips prepositions and single letters.
_MIN_WORD_LEN = 3
# A generated page maps to a source page only when at least this share of
# its words appear there -- below it, the page matches nothing.
_MIN_OVERLAP = 0.3
# Extra room asked for beyond the measured spill: the spilled content's own
# spacing above it, which a page-top position doesn't show.
_SPILL_SLACK_PT = 20.0
# Margins aren't taken below this (printers, and the source's own look).
_MIN_BOTTOM_MARGIN_PT = 18.0


@dataclass(frozen=True)
class GeneratedPage:
    words: Set[str]
    content_top_pt: float
    content_bottom_pt: float


def page_words(text: str) -> Set[str]:
    return {w.lower() for w in text.split() if len(w) >= _MIN_WORD_LEN and any(c.isalpha() for c in w)}


def map_generated_pages(source_words: List[Set[str]], generated: List[GeneratedPage]) -> List[Optional[int]]:
    """The source page index each generated page belongs to (None when it
    shares too few words with every source page)."""
    mapping: List[Optional[int]] = []
    for page in generated:
        if not page.words:
            mapping.append(None)
            continue
        overlaps = [len(page.words & words) / len(page.words) for words in source_words]
        best = max(range(len(overlaps)), key=overlaps.__getitem__, default=None)
        mapping.append(best if best is not None and overlaps[best] >= _MIN_OVERLAP else None)
    return mapping


def overflow_hints(
    source_words: List[Set[str]], generated: List[GeneratedPage], bottom_margins_pt: Dict[int, float]
) -> List[str]:
    mapping = map_generated_pages(source_words, generated)
    hints: List[str] = []
    for index, source_page in enumerate(mapping):
        if source_page is None or index == 0 or mapping[index - 1] != source_page:
            continue
        spill = generated[index]
        needed = round(spill.content_bottom_pt - spill.content_top_pt + _SPILL_SLACK_PT, 1)
        margin = bottom_margins_pt.get(source_page)
        head = (
            f"page {source_page}: its content overflows onto generated page {index} (about "
            f"{needed - _SPILL_SLACK_PT:.0f}pt of content) -- make room on page {source_page}, do NOT delete blocks: "
        )
        if margin is not None and margin - needed >= _MIN_BOTTOM_MARGIN_PT:
            hints.append(
                head + f"lower pages[{source_page}].margin_bottom_pt from {margin} to about {margin - needed:.1f}pt"
            )
        else:
            hints.append(
                head + f"the bottom margin cannot absorb {needed:.0f}pt, so reduce space_before_pt of blocks on "
                f"page {source_page} (or a too-large font_size_pt / line_pitch_pt) by about {needed:.0f}pt in total"
            )
    return hints


def _generated_page(page) -> GeneratedPage:
    words = page.extract_words()
    tops = [w["top"] for w in words] + [r["top"] for r in page.rects + page.lines]
    bottoms = [w["bottom"] for w in words] + [r["bottom"] for r in page.rects + page.lines]
    return GeneratedPage(
        words=page_words(" ".join(w["text"] for w in words)),
        content_top_pt=min(tops, default=0.0),
        content_bottom_pt=max(bottoms, default=0.0),
    )


def overflow_hints_for_pdfs(
    source_pdf: Path, generated_pdf: Path, bottom_margins_pt: Dict[int, float]
) -> List[str]:
    with pdfplumber.open(str(source_pdf)) as pdf:
        source_words = [page_words(page.extract_text() or "") for page in pdf.pages]
    with pdfplumber.open(str(generated_pdf)) as pdf:
        generated = [_generated_page(page) for page in pdf.pages]
    return overflow_hints(source_words, generated, bottom_margins_pt)
