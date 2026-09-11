"""
Randomization configuration and a seeded sampler.

RandomStyleConfig holds ranges/palettes/probabilities for every axis the
builder can vary. StyleSampler wraps a single seeded `random.Random`
instance so a given seed always reproduces the same document -- important
for regenerating or debugging one example out of a large synthetic corpus,
and for keeping parallel generation workers independent (each worker gets
its own seed, never touches the global `random` module state).

Tune generation by editing a RandomStyleConfig instance, not this module's
code -- e.g. `RandomStyleConfig(table=TableStyleConfig(border_probability=1.0))`
for an "always bordered tables" run.
"""
from __future__ import annotations

import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

RGB = Tuple[int, int, int]

# Fonts assumed to be present -- or safely metric-substituted -- on both a
# Word install and a LibreOffice conversion host. Verify against your own
# rendering host before trusting this list at scale: see the "font
# substitution is silent" note in docs/research-synthetic-document-generation.html
# (section 03) -- an unavailable font degrades layout without any error.
DEFAULT_FONTS = [
    "Arial", "Times New Roman", "Calibri", "Cambria", "Georgia", "Verdana", "Tahoma", "Courier New",
]

DEFAULT_TEXT_COLORS: List[RGB] = [
    (0, 0, 0), (20, 20, 20), (35, 35, 55), (10, 40, 90), (60, 15, 15),
]

DEFAULT_FILL_COLORS: List[RGB] = [
    (255, 255, 255), (240, 240, 240), (222, 235, 245), (255, 246, 221),
    (232, 245, 226), (250, 231, 236),
]

DEFAULT_BORDER_COLORS: List[RGB] = [(0, 0, 0), (90, 90, 90), (30, 60, 120), (120, 40, 40)]

BORDER_STYLES = ["single", "double", "dashed", "dotted", "thick"]


def rgb_to_hex(rgb: RGB) -> str:
    return "%02X%02X%02X" % rgb


@dataclass
class ParagraphStyleConfig:
    font_choices: List[str] = field(default_factory=lambda: list(DEFAULT_FONTS))
    heading_font_choices: Optional[List[str]] = None  # falls back to font_choices if None
    body_font_size_pt_range: Tuple[int, int] = (9, 13)
    heading_font_size_pt_range: Tuple[int, int] = (14, 24)
    color_palette: List[RGB] = field(default_factory=lambda: list(DEFAULT_TEXT_COLORS))
    bold_probability: float = 0.04
    italic_probability: float = 0.04
    underline_probability: float = 0.02
    alignment_weights: Dict[str, float] = field(
        default_factory=lambda: {"LEFT": 0.6, "JUSTIFY": 0.25, "CENTER": 0.15}
    )
    first_line_indent_cm_range: Tuple[float, float] = (0.0, 1.25)
    space_before_pt_range: Tuple[float, float] = (0.0, 10.0)
    space_after_pt_range: Tuple[float, float] = (0.0, 10.0)
    line_spacing_range: Tuple[float, float] = (1.0, 1.5)
    border_probability: float = 0.03  # rare decorative box around a paragraph


@dataclass
class TableStyleConfig:
    border_probability: float = 0.85
    border_style_choices: List[str] = field(default_factory=lambda: list(BORDER_STYLES))
    border_width_pt_range: Tuple[float, float] = (0.5, 2.0)
    border_color_palette: List[RGB] = field(default_factory=lambda: list(DEFAULT_BORDER_COLORS))
    cell_shading_probability: float = 0.3
    cell_shading_palette: List[RGB] = field(default_factory=lambda: list(DEFAULT_FILL_COLORS))
    header_row_shading_probability: float = 0.6
    header_row_bold: bool = True
    cell_padding_cm_range: Tuple[float, float] = (0.05, 0.2)
    nested_table_probability: float = 0.05  # chance a non-header cell holds a tiny table instead of text


@dataclass
class PageStyleConfig:
    landscape_probability: float = 0.25
    margin_cm_range: Tuple[float, float] = (1.5, 3.0)
    page_size_weights: Dict[str, float] = field(default_factory=lambda: {"A4": 0.7, "Letter": 0.3})
    header_probability: float = 0.3
    footer_probability: float = 0.5
    page_border_probability: float = 0.08
    column_count_weights: Dict[int, float] = field(default_factory=lambda: {1: 0.8, 2: 0.15, 3: 0.05})


@dataclass
class ImageStyleConfig:
    insertion_probability: float = 0.4
    width_cm_range: Tuple[float, float] = (4.0, 14.0)
    alignment_weights: Dict[str, float] = field(
        default_factory=lambda: {"CENTER": 0.5, "LEFT": 0.3, "RIGHT": 0.2}
    )


@dataclass
class RandomStyleConfig:
    paragraph: ParagraphStyleConfig = field(default_factory=ParagraphStyleConfig)
    table: TableStyleConfig = field(default_factory=TableStyleConfig)
    page: PageStyleConfig = field(default_factory=PageStyleConfig)
    image: ImageStyleConfig = field(default_factory=ImageStyleConfig)


class StyleSampler:
    """A single seeded RNG behind every random style decision the builder
    makes. Reuse one instance per document, never share it across
    documents generated in parallel (each needs its own seed)."""

    def __init__(self, config: RandomStyleConfig, seed: Optional[int] = None):
        self.config = config
        self.rng = random.Random(seed)
        self.seed = seed
        # every sampled decision, in call order: (name, value) -- see
        # summarize() for a human-readable "what varied" report built from
        # this log. Recorded here, not in the builder, so nothing that
        # calls StyleSampler needs to remember to log anything itself.
        self.log: List[Tuple[str, Any]] = []

    def _record(self, name: str, value: Any) -> Any:
        self.log.append((name, value))
        return value

    def flip(self, probability: float) -> bool:
        return self.rng.random() < probability

    def choice(self, options: Sequence):
        return self.rng.choice(list(options))

    def weighted_choice(self, weights: Dict[Any, float]) -> Any:
        values = list(weights.keys())
        return self.rng.choices(values, weights=list(weights.values()), k=1)[0]

    def uniform(self, value_range: Tuple[float, float]) -> float:
        lo, hi = value_range
        return self.rng.uniform(lo, hi)

    def randint(self, value_range: Tuple[int, int]) -> int:
        lo, hi = value_range
        return self.rng.randint(int(lo), int(hi))

    # -- paragraph-level ---------------------------------------------------

    def body_font(self) -> str:
        return self._record("body_font", self.choice(self.config.paragraph.font_choices))

    def heading_font(self) -> str:
        choices = self.config.paragraph.heading_font_choices or self.config.paragraph.font_choices
        return self._record("heading_font", self.choice(choices))

    def body_font_size(self) -> int:
        return self._record("body_font_size_pt", self.randint(self.config.paragraph.body_font_size_pt_range))

    def heading_font_size(self, level: int) -> int:
        lo, hi = self.config.paragraph.heading_font_size_pt_range
        # deeper heading levels get progressively smaller, still randomized
        shrink = max(0, (level - 1) * 2)
        value = max(lo, self.randint((max(lo, lo), max(lo, hi - shrink))))
        return self._record("heading_font_size_pt", value)

    def text_color(self) -> RGB:
        return self._record("text_color", self.choice(self.config.paragraph.color_palette))

    def alignment(self) -> str:
        return self._record("alignment", self.weighted_choice(self.config.paragraph.alignment_weights))

    def is_bold(self) -> bool:
        return self._record("bold", self.flip(self.config.paragraph.bold_probability))

    def is_italic(self) -> bool:
        return self._record("italic", self.flip(self.config.paragraph.italic_probability))

    def is_underline(self) -> bool:
        return self._record("underline", self.flip(self.config.paragraph.underline_probability))

    def first_line_indent_cm(self) -> float:
        return self._record("first_line_indent_cm", self.uniform(self.config.paragraph.first_line_indent_cm_range))

    def space_before_pt(self) -> float:
        return self._record("space_before_pt", self.uniform(self.config.paragraph.space_before_pt_range))

    def space_after_pt(self) -> float:
        return self._record("space_after_pt", self.uniform(self.config.paragraph.space_after_pt_range))

    def line_spacing(self) -> float:
        return self._record("line_spacing", self.uniform(self.config.paragraph.line_spacing_range))

    def should_have_paragraph_border(self) -> bool:
        return self._record("paragraph_bordered", self.flip(self.config.paragraph.border_probability))

    # -- table-level ---------------------------------------------------

    def table_has_borders(self) -> bool:
        return self._record("table_has_borders", self.flip(self.config.table.border_probability))

    def border_style(self) -> str:
        return self._record("border_style", self.choice(self.config.table.border_style_choices))

    def border_width_pt(self) -> float:
        return self._record("border_width_pt", self.uniform(self.config.table.border_width_pt_range))

    def border_color(self) -> RGB:
        return self._record("border_color", self.choice(self.config.table.border_color_palette))

    def cell_should_shade(self) -> bool:
        return self._record("cell_shaded", self.flip(self.config.table.cell_shading_probability))

    def cell_shading_color(self) -> RGB:
        return self._record("cell_shading_color", self.choice(self.config.table.cell_shading_palette))

    def header_row_should_shade(self) -> bool:
        return self._record("header_row_shaded", self.flip(self.config.table.header_row_shading_probability))

    def cell_padding_cm(self) -> float:
        return self._record("cell_padding_cm", self.uniform(self.config.table.cell_padding_cm_range))

    def cell_should_nest_table(self) -> bool:
        return self._record("cell_nested_table", self.flip(self.config.table.nested_table_probability))

    # -- page-level ---------------------------------------------------

    def page_orientation(self) -> str:
        is_landscape = self.flip(self.config.page.landscape_probability)
        return self._record("page_orientation", "landscape" if is_landscape else "portrait")

    def page_size(self) -> str:
        return self._record("page_size", self.weighted_choice(self.config.page.page_size_weights))

    def margin_cm(self) -> float:
        return self._record("margin_cm", self.uniform(self.config.page.margin_cm_range))

    def should_have_header(self) -> bool:
        return self._record("has_header", self.flip(self.config.page.header_probability))

    def should_have_footer(self) -> bool:
        return self._record("has_footer", self.flip(self.config.page.footer_probability))

    def should_have_page_border(self) -> bool:
        return self._record("has_page_border", self.flip(self.config.page.page_border_probability))

    def column_count(self) -> int:
        return self._record("column_count", self.weighted_choice(self.config.page.column_count_weights))

    # -- image-level ---------------------------------------------------

    def should_insert_image(self) -> bool:
        return self._record("image_inserted", self.flip(self.config.image.insertion_probability))

    def image_width_cm(self) -> float:
        return self._record("image_width_cm", self.uniform(self.config.image.width_cm_range))

    def image_alignment(self) -> str:
        return self._record("image_alignment", self.weighted_choice(self.config.image.alignment_weights))

    # -- reporting ---------------------------------------------------

    def summarize(self) -> str:
        """A human-readable "what varied in this document" report, built
        from the same log the builder produced it from -- not a
        re-inspection of the .docx, so it reflects intent even for
        decisions (like a hidden border) that are hard to eyeball later."""
        grouped: Dict[str, List[Any]] = defaultdict(list)
        for name, value in self.log:
            grouped[name].append(value)

        lines = [f"seed={self.seed!r}  ({len(self.log)} sampled decisions)"]
        for name, values in grouped.items():
            if all(isinstance(v, bool) for v in values):
                n_true = sum(values)
                lines.append(f"  {name}: {n_true}/{len(values)} true")
            elif all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
                lo, hi = min(values), max(values)
                mean = sum(values) / len(values)
                lines.append(f"  {name}: min={lo:.2f} max={hi:.2f} mean={mean:.2f} (n={len(values)})")
            else:
                counts = Counter(values)
                # plain ASCII "x", not the multiplication sign -- Windows
                # consoles are frequently on a non-UTF-8 codepage (cp1251,
                # cp866, ...) and will crash printing non-ASCII otherwise
                top = ", ".join(f"{v} x{c}" for v, c in counts.most_common())
                lines.append(f"  {name}: {top}")
        return "\n".join(lines)
