from pathlib import Path

import pytest

from docgen.config import load_config

REPO_CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


def test_repo_config_yaml_loads():
    # The shipped config.yaml is the documented entry point for
    # `python -m docgen.generate --config config.yaml`; a key left behind
    # after its field was removed from style.py made every run fail.
    config = load_config(REPO_CONFIG)

    assert config.generation.content_source in ("wikipedia", "fake")


def test_empty_config_uses_defaults(tmp_path):
    # Per-side margin ranges default to None (fall back to margin_cm_range);
    # validation must accept that, or no config at all could load.
    config_path = tmp_path / "config.yaml"
    config_path.write_text("", encoding="utf-8")

    config = load_config(config_path)

    assert config.style.page.margin_top_cm_range is None


def test_invalid_range_is_still_rejected(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text("style:\n  page:\n    margin_top_cm_range: [3.0, 1.0]\n", encoding="utf-8")

    with pytest.raises(ValueError, match="margin_top_cm_range min must be <= max"):
        load_config(config_path)


def test_unknown_config_key_is_rejected(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text("style:\n  table:\n    no_such_key: 1\n", encoding="utf-8")

    with pytest.raises(ValueError, match="no_such_key"):
        load_config(config_path)
