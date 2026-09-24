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
from pathlib import Path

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


def track_best(out_dir: Path, yaml_path: Path, score: float, fresh: bool) -> str:
    """Updates the best-so-far template/score with this run and returns a
    one-line report. `fresh` (a new extraction) starts the record over."""
    best_path, score_path = out_dir / _BEST, out_dir / _BEST_SCORE
    best = None if fresh or not score_path.exists() else json.loads(score_path.read_text(encoding="utf-8"))["score"]
    if best is None or score > best:
        if yaml_path.exists() and yaml_path.resolve() != best_path.resolve():
            shutil.copyfile(yaml_path, best_path)
        score_path.write_text(json.dumps({"score": score}), encoding="utf-8")
        return f"BEST: {score:.3f} -- new best, saved as {best_path}"
    if score < best:
        return (
            f"BEST: {best:.3f} (this run {score:.3f} is worse) -- to undo this edit, restore the best "
            f"template: cp {best_path} {yaml_path}"
        )
    return f"BEST: {best:.3f} (this run is equal)"
