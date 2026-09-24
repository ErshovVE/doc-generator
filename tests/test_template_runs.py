from __future__ import annotations

from pathlib import Path

import pytest

from docgen.samples.template_runs import (
    TemplateEditedError,
    check_can_extract,
    record_extraction,
    track_best,
)


def _extracted(out_dir: Path, text: str = "blocks: []\n") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    yaml_path = out_dir / "template.yaml"
    yaml_path.write_text(text, encoding="utf-8")
    record_extraction(yaml_path)
    return yaml_path


def test_extraction_is_allowed_into_a_fresh_or_unedited_out_dir(tmp_path: Path):
    check_can_extract(tmp_path / "new", reextract=False)
    out_dir = tmp_path / "out"
    _extracted(out_dir)
    check_can_extract(out_dir, reextract=False)  # template.yaml never edited


def test_extraction_refuses_to_overwrite_an_edited_template(tmp_path: Path):
    out_dir = tmp_path / "out"
    yaml_path = _extracted(out_dir)
    yaml_path.write_text("blocks: [edited]\n", encoding="utf-8")

    with pytest.raises(TemplateEditedError, match="--template"):
        check_can_extract(out_dir, reextract=False)
    check_can_extract(out_dir, reextract=True)  # explicit opt-in discards the edits


def test_track_best_keeps_the_best_template_and_says_how_to_restore_it(tmp_path: Path):
    out_dir = tmp_path / "out"
    yaml_path = _extracted(out_dir, "v: 1\n")
    track_best(out_dir, yaml_path, 0.25, fresh=True)

    yaml_path.write_text("v: 2\n", encoding="utf-8")
    better = track_best(out_dir, yaml_path, 0.40, fresh=False)
    assert "new best" in better
    assert (out_dir / "template.best.yaml").read_text(encoding="utf-8") == "v: 2\n"

    yaml_path.write_text("v: 3\n", encoding="utf-8")
    worse = track_best(out_dir, yaml_path, 0.15, fresh=False)
    assert "0.400" in worse and "template.best.yaml" in worse  # restore hint
    assert (out_dir / "template.best.yaml").read_text(encoding="utf-8") == "v: 2\n"


def test_a_fresh_extraction_resets_the_best(tmp_path: Path):
    out_dir = tmp_path / "out"
    yaml_path = _extracted(out_dir, "v: 1\n")
    track_best(out_dir, yaml_path, 0.9, fresh=False)

    track_best(out_dir, yaml_path, 0.2, fresh=True)

    assert "0.200" in track_best(out_dir, yaml_path, 0.2, fresh=False)
