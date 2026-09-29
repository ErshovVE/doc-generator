"""
YAML config loading for a generation batch.

Reads `config.yaml` (or whatever path is passed) into AppConfig, overlaying
values onto the same Python dataclass defaults that already exist in
docgen/style.py -- so a config file that only sets a few keys still gets
sensible values for everything it doesn't mention. Overlay is one small
generic setattr loop applied per named section (see _overlay); which YAML
sub-dict maps to which dataclass is spelled out explicitly in load_config,
not derived by walking the dataclass tree, so a typo'd key raises instead
of silently doing nothing.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .style import ImageStyleConfig, ParagraphStyleConfig, PageStyleConfig, RandomStyleConfig, TableStyleConfig


def _as_rgb_tuples(colors: Any) -> List[Tuple[int, int, int]]:
    """YAML has no tuple syntax -- a color palette overlaid from config.yaml
    is a list of lists, not RandomStyleConfig's list-of-tuples default.
    Several downstream spots (rgb_to_hex's %-formatting, StyleSampler's
    Counter-based summary) need an actual tuple, not just something that
    looks like one."""
    return [tuple(c) for c in colors]


def _overlay(instance: Any, data: Optional[Dict[str, Any]]) -> Any:
    if not data:
        return instance
    for key, value in data.items():
        if not hasattr(instance, key):
            raise ValueError(f"unknown config key '{key}' for {type(instance).__name__}")
        setattr(instance, key, value)
    return instance


@dataclass
class GenerationConfig:
    n_documents: int = 10
    pages_range: Tuple[float, float] = (1, 10)
    content_source: str = "wikipedia"  # "wikipedia" | "fake"
    # Faker/Mimesis locale strings (e.g. "ru_RU", "en_US"). For `fake`, one
    # is picked at random per paragraph/table -- mixed-language pages, not
    # one language for the whole document. For `wikipedia`, one is picked
    # per fetched batch (i.e. per article): true per-paragraph language
    # switching isn't practical there, since each batch is one API fetch
    # of one whole article in one language.
    locales: List[str] = field(default_factory=lambda: ["ru_RU", "en_US"])
    output_dir: str = "out"
    seed: Optional[int] = None
    # sentences per paragraph -- for `fake`, drives Faker's nb_sentences
    # directly; for `wikipedia`, clamps real scraped paragraphs (truncated
    # if longer, dropped if shorter than the minimum).
    paragraph_sentences_range: Tuple[int, int] = (3, 7)


@dataclass
class TableModuleConfig:
    enabled: bool = True
    probability_per_page: float = 0.35
    rows_range: Tuple[int, int] = (3, 12)
    cols_range: Tuple[int, int] = (2, 5)


@dataclass
class ImageModuleConfig:
    enabled: bool = True
    probability_per_page: float = 0.25
    # extra image source, independent of content_source: folders scanned
    # (recursively) for image files, sampled from at the same page
    # checkpoints synthetic tables are inserted at. Empty by default --
    # nothing changes unless you point this at real directories.
    local_dirs: List[str] = field(default_factory=list)


@dataclass
class ModulesConfig:
    tables: TableModuleConfig = field(default_factory=TableModuleConfig)
    images: ImageModuleConfig = field(default_factory=ImageModuleConfig)


@dataclass
class AppConfig:
    generation: GenerationConfig = field(default_factory=GenerationConfig)
    modules: ModulesConfig = field(default_factory=ModulesConfig)
    style: RandomStyleConfig = field(default_factory=RandomStyleConfig)


def _validate_field(full_name: str, name: str, value: Any, errors: List[str]) -> None:
    """Convention-based checks: any field whose name contains "probability"
    (covers both "*_probability" and TableModuleConfig/ImageModuleConfig's
    "probability_per_page") must be a 0-1 fraction; any "*_range" field
    must be a (min, max) pair with min <= max and non-negative numbers;
    any "*_weights" field must be a non-empty mapping of non-negative
    numbers summing to more than zero. New fields that follow this naming
    get validated for free -- no per-field code to keep in sync."""
    if "probability" in name:
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not (0.0 <= value <= 1.0):
            errors.append(f"{full_name} must be a number between 0 and 1, got {value!r}")
    elif name.endswith("_range"):
        if value is None:
            # An Optional range left unset falls back to a shared one (e.g.
            # PageStyleConfig.margin_top_cm_range -> margin_cm_range).
            return
        if not (isinstance(value, (tuple, list)) and len(value) == 2):
            errors.append(f"{full_name} must be a [min, max] pair, got {value!r}")
        else:
            lo, hi = value
            if not (isinstance(lo, (int, float)) and isinstance(hi, (int, float))):
                errors.append(f"{full_name} values must be numbers, got {value!r}")
            elif lo > hi:
                errors.append(f"{full_name} min must be <= max, got {value!r}")
            elif lo < 0 or hi < 0:
                errors.append(f"{full_name} values must be non-negative, got {value!r}")
    elif name.endswith("_weights"):
        if not isinstance(value, dict) or not value:
            errors.append(f"{full_name} must be a non-empty mapping, got {value!r}")
        else:
            bad = [w for w in value.values() if not isinstance(w, (int, float)) or isinstance(w, bool) or w < 0]
            if bad:
                errors.append(f"{full_name} weights must be non-negative numbers, got {value!r}")
            elif sum(value.values()) <= 0:
                errors.append(f"{full_name} weights must sum to more than 0, got {value!r}")


def _validate_recursive(obj: Any, path: str, errors: List[str]) -> None:
    if not dataclasses.is_dataclass(obj):
        return
    for f in dataclasses.fields(obj):
        value = getattr(obj, f.name)
        full_name = f"{path}.{f.name}"
        if dataclasses.is_dataclass(value):
            _validate_recursive(value, full_name, errors)
        else:
            _validate_field(full_name, f.name, value, errors)


def validate_config(config: AppConfig) -> None:
    """Raises ValueError listing every problem found (not just the first),
    so fixing a config file is one pass, not one error at a time."""
    errors: List[str] = []
    _validate_recursive(config, "config", errors)

    gen = config.generation
    if gen.content_source not in ("wikipedia", "fake"):
        errors.append(f"config.generation.content_source must be 'wikipedia' or 'fake', got {gen.content_source!r}")
    if not isinstance(gen.n_documents, int) or gen.n_documents < 1:
        errors.append(f"config.generation.n_documents must be an integer >= 1, got {gen.n_documents!r}")
    if not gen.locales:
        errors.append("config.generation.locales must not be empty")

    tables = config.modules.tables
    if tables.rows_range[0] < 1:
        errors.append(f"config.modules.tables.rows_range must start at >= 1, got {tables.rows_range!r}")
    if tables.cols_range[0] < 1:
        errors.append(f"config.modules.tables.cols_range must start at >= 1, got {tables.cols_range!r}")

    if config.style.table.style_names and not all(isinstance(s, str) and s for s in config.style.table.style_names):
        errors.append("config.style.table.style_names must be a list of non-empty strings")

    if errors:
        raise ValueError("invalid config:\n" + "\n".join(f"  - {e}" for e in errors))


def load_config(path: Path) -> AppConfig:
    raw: Dict[str, Any] = {}
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

    generation = _overlay(GenerationConfig(), raw.get("generation"))
    generation.pages_range = tuple(generation.pages_range)
    generation.paragraph_sentences_range = tuple(generation.paragraph_sentences_range)

    modules_data = raw.get("modules") or {}
    tables = _overlay(TableModuleConfig(), modules_data.get("tables"))
    tables.rows_range = tuple(tables.rows_range)
    tables.cols_range = tuple(tables.cols_range)
    images = _overlay(ImageModuleConfig(), modules_data.get("images"))

    style_data = raw.get("style") or {}
    paragraph = _overlay(ParagraphStyleConfig(), style_data.get("paragraph"))
    paragraph.color_palette = _as_rgb_tuples(paragraph.color_palette)
    table = _overlay(TableStyleConfig(), style_data.get("table"))
    table.border_color_palette = _as_rgb_tuples(table.border_color_palette)
    table.cell_shading_palette = _as_rgb_tuples(table.cell_shading_palette)
    page = _overlay(PageStyleConfig(), style_data.get("page"))
    image = _overlay(ImageStyleConfig(), style_data.get("image"))
    style = RandomStyleConfig(paragraph=paragraph, table=table, page=page, image=image)

    app_config = AppConfig(generation=generation, modules=ModulesConfig(tables=tables, images=images), style=style)
    validate_config(app_config)
    return app_config
