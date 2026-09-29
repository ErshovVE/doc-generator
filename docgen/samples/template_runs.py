"""
Bookkeeping for the extract-once, edit-the-YAML loop compare_to_source
runs (the compare-fill skill's sandbox loop): extraction must not silently
discard a hand-edited template, and the best-scoring version of the
template must survive a bad edit even if whoever is editing forgets to
revert it.

Files kept next to the template in the output dir:
  template.extracted.yaml  -- exactly what the last extraction wrote; a
                              template.yaml that differs from it has edits.
  template.best.yaml       -- the template of the best-scoring run so far.
  best.json                -- {"score": ...} of that run.
"""
from __future__ import annotations

import json
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Dict, List, Tuple

import yaml

_TEMPLATE = "template.yaml"
_EXTRACTED = "template.extracted.yaml"
_BEST = "template.best.yaml"
_BEST_SCORE = "best.json"


class TemplateEditedError(RuntimeError):
    """Extraction would overwrite a template.yaml that has edits."""


def check_can_extract(out_dir: Path, reextract: bool) -> None:
    """Raises TemplateEditedError when extracting into `out_dir` would
    overwrite an edited template.yaml -- unless `reextract` opts in."""
    yaml_path, extracted = out_dir / _TEMPLATE, out_dir / _EXTRACTED
    if reextract or not yaml_path.exists() or not extracted.exists():
        return
    if yaml_path.read_bytes() != extracted.read_bytes():
        raise TemplateEditedError(
            f"{yaml_path} has edits (it differs from the extraction saved in {extracted}); extracting again "
            f"would discard them. Rebuild from it with --template {yaml_path}, or pass --reextract to "
            "throw the edits away and extract from scratch."
        )


def record_extraction(yaml_path: Path) -> None:
    if yaml_path.exists():
        shutil.copyfile(yaml_path, yaml_path.parent / _EXTRACTED)


def track_best(
    out_dir: Path, yaml_path: Path, score: float, fresh: bool, removed_blocks: int = 0, text_lost: bool = False
) -> str:
    """Updates the best-so-far template/score with this run and returns a
    one-line report. `fresh` (a new extraction) starts the record over.
    `removed_blocks` (see removed_block_hints) is called out on a new best,
    since dropping content can raise the score by saving a page.
    `text_lost` (see lost_text_hints) keeps a higher score from becoming the
    best at all: less text is less ink, which the page-image score rewards."""
    best_path, score_path = out_dir / _BEST, out_dir / _BEST_SCORE
    best = None if fresh or not score_path.exists() else json.loads(score_path.read_text(encoding="utf-8"))["score"]
    if text_lost and best is not None and score > best:
        return (
            f"BEST: {best:.3f} (this run {score:.3f} is NOT counted: text of the extraction is missing from the "
            f"template, see DIAGNOSIS) -- restore that text, or go back with: cp {best_path} {yaml_path}"
        )
    if best is None or score > best:
        if yaml_path.exists() and yaml_path.resolve() != best_path.resolve():
            shutil.copyfile(yaml_path, best_path)
        score_path.write_text(json.dumps({"score": score}), encoding="utf-8")
        caveat = (
            f" -- but {removed_blocks} block(s) removed vs the extraction, see DIAGNOSIS" if removed_blocks else ""
        )
        return f"BEST: {score:.3f} -- new best, saved as {best_path}{caveat}"
    if score < best:
        return (
            f"BEST: {best:.3f} (this run {score:.3f} is worse) -- to undo this edit, restore the best "
            f"template: cp {best_path} {yaml_path}"
        )
    return f"BEST: {best:.3f} (this run is equal)"


def _block_key(block: dict) -> Tuple[int, str]:
    text = (block.get("text") or "").strip()
    return block.get("page_index", 0), f"{block.get('type')}:{text}"


def _describe(key: str) -> str:
    kind, _, text = key.partition(":")
    if not text:
        return "a blank line" if kind in ("paragraph", "heading", "list") else f"an empty {kind}"
    return f"{kind} {text[:40]!r}"


def removed_block_hints(out_dir: Path, yaml_path: Path) -> List[str]:
    """Pages whose template now has fewer blocks than the extraction had --
    one hint per page naming the removed blocks. Deleting a block that is
    in the source loses content and shifts everything below it, yet can
    still raise the score by saving a page, so it must never go unnoticed."""
    extracted = out_dir / _EXTRACTED
    if not extracted.exists() or not yaml_path.exists():
        return []
    before_blocks = yaml.safe_load(extracted.read_text(encoding="utf-8")).get("blocks") or []
    after_blocks = yaml.safe_load(yaml_path.read_text(encoding="utf-8")).get("blocks") or []
    # Counted per (page, type), so an edited text isn't a removal; the
    # text-level difference only names which blocks those probably were.
    missing = Counter((b.get("page_index", 0), b.get("type")) for b in before_blocks) - Counter(
        (b.get("page_index", 0), b.get("type")) for b in after_blocks
    )
    gone = Counter(_block_key(b) for b in before_blocks) - Counter(_block_key(b) for b in after_blocks)
    by_page: Dict[int, List[str]] = {}
    for (page, kind), count in sorted(missing.items()):
        names = [_describe(key) for (p, key), n in gone.items() if p == page and key.startswith(f"{kind}:") for _ in range(n)]
        by_page.setdefault(page, []).extend((names + [f"a {kind}"] * count)[:count])
    return [
        f"page {page}: {len(removed)} block(s) of the extraction are gone from the template ("
        f"{', '.join(removed[:3])}{', ...' if len(removed) > 3 else ''}) -- if they are in the source, deleting "
        f"them loses content and shifts everything below; restore them from {extracted} unless they are junk"
        for page, removed in sorted(by_page.items())
    ]


_WORD_RE = re.compile(r"\w+")
# Share of the extraction's words a template may drop (junk the extractor
# misread, a typo fixed) before it counts as losing the document's text.
_LOST_WORDS_TOLERANCE = 0.03
_LOST_LINES_SHOWN = 4


def _template_texts(path: Path) -> List[str]:
    """Every text in a template: block texts and table cell texts."""
    texts: List[str] = []
    for block in yaml.safe_load(path.read_text(encoding="utf-8")).get("blocks") or []:
        texts.append(block.get("text") or "")
        for row in block.get("table_rows") or []:
            texts.extend(cell.get("text") or "" for cell in row)
    return texts


def _words(text: str) -> List[str]:
    return [word.lower() for word in _WORD_RE.findall(text)]


def lost_text_hints(out_dir: Path, yaml_path: Path) -> List[str]:
    """One hint when the template has lost text the extraction had --
    counted by words, so rewording a block, merging or splitting blocks,
    or joining lines is not a loss, but deleting a line is (removed_block_hints
    only sees whole blocks). Names the lost lines of the extraction."""
    extracted = out_dir / _EXTRACTED
    if not extracted.exists() or not yaml_path.exists():
        return []
    before_texts, after_texts = _template_texts(extracted), _template_texts(yaml_path)
    before = Counter(word for text in before_texts for word in _words(text))
    after = Counter(word for text in after_texts for word in _words(text))
    n_lost, n_total = sum((before - after).values()), sum(before.values())
    if not n_total or n_lost <= _LOST_WORDS_TOLERANCE * n_total:
        return []
    # A line survives when its words still appear in that order somewhere,
    # even joined onto another line or moved into another block.
    after_joined = " " + " ".join(" ".join(_words(text)) for text in after_texts) + " "
    lines = [line.strip() for text in before_texts for line in text.splitlines() if _words(line)]
    lost_lines = [line for line in lines if f" {' '.join(_words(line))} " not in after_joined]
    shown = "; ".join(repr(line[:50]) for line in lost_lines[:_LOST_LINES_SHOWN])
    more = f" and {len(lost_lines) - _LOST_LINES_SHOWN} more line(s)" if len(lost_lines) > _LOST_LINES_SHOWN else ""
    return [
        f"document: {n_lost} of {n_total} words of the extracted text are gone from the template -- lost lines: "
        f"{shown}{more}. Put them back (see {extracted}): less text scores higher on the page images but "
        "loses the document's content, so this run can't become the best"
    ]


# Words on one source line: their tops differ by less than this (pt).
_SAME_LINE_PT = 3.0


def missing_source_text_hints(source_pdf: Path, yaml_path: Path) -> List[str]:
    """One hint when the template lacks words of the SOURCE PDF's own text
    layer -- text the extraction never had (lost_text_hints only sees what
    an edit dropped since the extraction). Names the source lines they are
    on. Needs a text layer: a scan or image source has none to check."""
    import pdfplumber  # heavy, and only needed for a PDF source

    if not yaml_path.exists():
        return []
    lines: Dict[Tuple[int, float], List[str]] = {}
    with pdfplumber.open(str(source_pdf)) as pdf:
        for page_index, page in enumerate(pdf.pages):
            for word in page.extract_words():
                if not word["text"].replace("_", ""):
                    continue  # a typed fill-in line, not text
                key = next(
                    (k for k in lines if k[0] == page_index and abs(k[1] - word["top"]) < _SAME_LINE_PT),
                    (page_index, word["top"]),
                )
                lines.setdefault(key, []).append(word["text"])
    source = Counter(word for texts in lines.values() for text in texts for word in _words(text))
    template = Counter(word for text in _template_texts(yaml_path) for word in _words(text))
    # No tolerance: the text layer is the ground truth, every word of it
    # belongs in the document -- 3 words is a whole missing label.
    missing = source - template
    n_missing, n_total = sum(missing.values()), sum(source.values())
    if not n_missing:
        return []
    # A line is missing when its words, in order, appear nowhere in the
    # template (a word shared with another line doesn't make it present).
    template_joined = " " + " ".join(" ".join(_words(text)) for text in _template_texts(yaml_path)) + " "
    missing_lines = [
        " ".join(texts) for texts in lines.values()
        if f" {' '.join(_words(' '.join(texts)))} " not in template_joined
    ]
    shown = "; ".join(repr(line[:50]) for line in missing_lines[:_LOST_LINES_SHOWN])
    more = f" and {len(missing_lines) - _LOST_LINES_SHOWN} more" if len(missing_lines) > _LOST_LINES_SHOWN else ""
    return [
        f"document: {n_missing} of {n_total} words of the source PDF's text are missing from the template -- "
        f"on source lines: {shown}{more}. Add them to the blocks where they belong (a label left out, a block "
        "with empty text): the document must contain every word of the source"
    ]


def removed_block_count(hints: List[str]) -> int:
    return sum(int(h.split(": ", 1)[1].split(" ", 1)[0]) for h in hints)
