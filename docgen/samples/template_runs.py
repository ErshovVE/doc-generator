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


def track_best(out_dir: Path, yaml_path: Path, score: float, fresh: bool, removed_blocks: int = 0) -> str:
    """Updates the best-so-far template/score with this run and returns a
    one-line report. `fresh` (a new extraction) starts the record over.
    `removed_blocks` (see removed_block_hints) is called out on a new best,
    since dropping content can raise the score by saving a page."""
    best_path, score_path = out_dir / _BEST, out_dir / _BEST_SCORE
    best = None if fresh or not score_path.exists() else json.loads(score_path.read_text(encoding="utf-8"))["score"]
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


def removed_block_count(hints: List[str]) -> int:
    return sum(int(h.split(": ", 1)[1].split(" ", 1)[0]) for h in hints)
