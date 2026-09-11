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

    return AppConfig(generation=generation, modules=ModulesConfig(tables=tables, images=images), style=style)
