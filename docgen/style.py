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

# Named base palette -- blue/grey/black/red -- used for both text and
# border color by default. `*_random_color_probability` knobs (below) let a
# fully random RGB triple stand in for one of these on a given roll, for
# variety this fixed list alone can't give you.
NAMED_BLUE = (0, 51, 153)
NAMED_GREY = (89, 89, 89)
NAMED_BLACK = (0, 0, 0)
NAMED_RED = (192, 0, 0)
NAMED_COLORS: List[RGB] = [NAMED_BLUE, NAMED_GREY, NAMED_BLACK, NAMED_RED]

DEFAULT_TEXT_COLORS: List[RGB] = list(NAMED_COLORS)

DEFAULT_FILL_COLORS: List[RGB] = [
    (255, 255, 255), (240, 240, 240), (222, 235, 245), (255, 246, 221),
    (232, 245, 226), (250, 231, 236),
]

DEFAULT_BORDER_COLORS: List[RGB] = list(NAMED_COLORS)

BORDER_STYLES = ["single", "double", "dashed", "dotted", "thick"]

# A representative slice of python-docx's ~100 built-in table styles
# (verified against Document().styles at WD_STYLE_TYPE.TABLE) -- covers
# grid/list/shading looks across light/medium/colorful weight so tables
# don't all default to the same one or two styles.
DEFAULT_TABLE_STYLE_NAMES: List[str] = [
    "Table Grid",
    "Light Shading", "Light Shading Accent 1", "Light Shading Accent 4",
    "Light List", "Light List Accent 2", "Light List Accent 5",
    "Light Grid", "Light Grid Accent 3", "Light Grid Accent 6",
    "Medium Shading 1 Accent 1", "Medium Shading 2 Accent 2",
    "Medium List 1 Accent 3", "Medium Grid 1 Accent 4",
    "Colorful List Accent 1", "Colorful Grid Accent 5",
]


def rgb_to_hex(rgb: RGB) -> str:
    return "%02X%02X%02X" % rgb


@dataclass
class ParagraphStyleConfig:
    font_choices: List[str] = field(default_factory=lambda: list(DEFAULT_FONTS))
    heading_font_choices: Optional[List[str]] = None  # falls back to font_choices if None
    body_font_size_pt_range: Tuple[float, float] = (9, 13)
    heading_font_size_pt_range: Tuple[float, float] = (14, 24)
    # Step between sampled body/heading sizes: 1.0 keeps whole points (and the
    # exact same random draws as before this knob existed); 0.5 also gives
    # 10.5, 11.5... -- the OCR line balancer (docgen/balance) needs those.
    font_size_step_pt: float = 1.0
    color_palette: List[RGB] = field(default_factory=lambda: list(DEFAULT_TEXT_COLORS))
    random_color_probability: float = 0.08  # chance of a fully random RGB instead of the named palette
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
    # Chance a heading paragraph also gets python-docx's built-in "Heading N"
    # paragraph style (direct run formatting -- size/color/bold/etc -- is
    # applied on top regardless, so this never changes how a heading looks;
    # it only changes whether the paragraph carries real semantic "this is
    # a heading" metadata). Not 1.0 by design: plenty of real business
    # documents have headings that are only manually bolded/enlarged text,
    # never touched the Word Styles gallery -- that "manual" look is
    # deliberately kept as part of the variety, not treated as a defect.
    named_heading_style_probability: float = 0.5


@dataclass
class TableStyleConfig:
    # Default look: a named Word table style (border/shading baked into
    # the style itself, like picking from Word's Table Styles gallery).
    # The manual per-side border logic below only kicks in on the
    # remaining (1 - named_style_probability) roll, as a distinct look.
    named_style_probability: float = 0.8
    style_names: List[str] = field(default_factory=lambda: list(DEFAULT_TABLE_STYLE_NAMES))

    border_probability: float = 0.85
    border_style_choices: List[str] = field(default_factory=lambda: list(BORDER_STYLES))
    border_width_pt_range: Tuple[float, float] = (0.5, 2.0)
    border_color_palette: List[RGB] = field(default_factory=lambda: list(DEFAULT_BORDER_COLORS))
    random_border_color_probability: float = 0.08

    # Manual per-cell background fill -- opt-in, off by default now that a
    # named table style is the default look and already carries its own
    # shading; turn this on for the older "hand-painted cells" look.
    cell_shading_probability: float = 0.0
    cell_shading_palette: List[RGB] = field(default_factory=lambda: list(DEFAULT_FILL_COLORS))
    header_row_shading_probability: float = 0.0

    header_row_bold: bool = True
    cell_padding_cm_range: Tuple[float, float] = (0.05, 0.2)
    # Sampled once per cell (header and data alike) -- without this, every
    # table cell renders left-aligned regardless of what the paragraph-level
    # `alignment_weights` config says, since a cell's paragraph is created
    # fresh by python-docx and never goes through _style_paragraph_format.
    cell_alignment_weights: Dict[str, float] = field(
        default_factory=lambda: {"LEFT": 0.45, "CENTER": 0.4, "JUSTIFY": 0.15}
    )


@dataclass
class PageStyleConfig:
    landscape_probability: float = 0.25
    margin_cm_range: Tuple[float, float] = (1.5, 3.0)
    # Each side falls back to margin_cm_range when left None (the default,
    # and docgen.generate's behavior is unchanged: 4 independent samples of
    # the same shared range) -- set all four explicitly to reproduce a real
    # document's own actual per-side margins instead (see
    # docgen/style.py::fill_style_config).
    margin_top_cm_range: Optional[Tuple[float, float]] = None
    margin_bottom_cm_range: Optional[Tuple[float, float]] = None
    margin_left_cm_range: Optional[Tuple[float, float]] = None
    margin_right_cm_range: Optional[Tuple[float, float]] = None
    page_size_weights: Dict[str, float] = field(default_factory=lambda: {"A4": 0.7, "Letter": 0.3})
    header_probability: float = 0.3
    header_content_weights: Dict[str, float] = field(
        default_factory=lambda: {"title": 0.55, "title_and_date": 0.25, "date": 0.2}
    )
    footer_probability: float = 0.5
    footer_content_weights: Dict[str, float] = field(
        default_factory=lambda: {"page_number": 0.5, "page_of_total": 0.3, "page_and_date": 0.2}
    )
    page_border_probability: float = 0.08
    column_count_weights: Dict[int, float] = field(default_factory=lambda: {1: 0.8, 2: 0.15, 3: 0.05})
    toc_probability: float = 0.2  # only ever added when the document has >=2 headings to list

    # Structural breaks, rolled at every level-1 heading after the first
    # (never the very first -- that would just be a pointless leading
    # blank page). Mutually exclusive per heading: new_section is tried
    # first since it implies a page break too; page_break_before only
    # fires on the roll where a new section didn't.
    new_section_before_heading1_probability: float = 0.1
    page_break_before_heading1_probability: float = 0.25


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


def fill_style_config(
    base_font: str = "Times New Roman",
    landscape: bool = False,
    page_size: str = "A4",
    margins_cm: Optional[Tuple[float, float, float, float]] = None,
) -> RandomStyleConfig:
    """A low-variance style config for docgen.fill/docgen.samples, as
    opposed to the wide-open randomization RandomStyleConfig()'s defaults
    give docgen.generate's from-scratch corpus.

    docgen.generate wants every document -- and every block within one
    document -- to vary, since the goal is a diverse training corpus.
    docgen.fill's whole point is the opposite: reproduce ONE real
    document's look with fake data swapped in, so every block should come
    out in the SAME font/color/size/orientation, not a fresh random pick
    per paragraph and per cell. Confirmed by actually opening filled
    output: a real one-page form came out as multi-page A4 landscape with
    7-9 different fonts and 6-9 different colors scattered across it --
    every axis below collapses that same randomization down to one fixed
    choice (or, where a knob is a probability rather than a choice, to 0.0
    or 1.0) so the *pattern* of variation this file always used (still
    driven by the same seeded StyleSampler, so nothing here is hardcoded
    into the builder) degenerates to "always the same, safe choice."

    This is only ever the FALLBACK now, not the whole story: a heading/
    paragraph/list block that carries its own extracted font_name/size/
    bold/italic/color_rgb (docgen/extract/pdf_layout.py read those off the
    source PDF's real glyphs; see docgen/content/base.py::ContentBlock)
    overrides these paragraph.* settings entirely in docgen/builder.py's
    _style_run -- base_font/color here only apply where extraction didn't
    recover a value for that particular block (e.g. an unrecognized font,
    or a table cell, which isn't extracted per-cell at all yet).
    `landscape`/`page_size`/`margins_cm` should reflect the source PDF's
    own page (see docgen/fill/pipeline.py::is_landscape_page,
    page_size_name, page_margins_cm) for the same reason: page geometry
    isn't a per-block thing extraction can override later, so it has to be
    decided here, up front. margins_cm is (top, bottom, left, right); left
    None (the default) to use a uniform, generic 2cm on every side.

    Table border pattern is unaffected by this config for anything already
    carrying a real extracted table_border_style (docgen/builder.py's
    _render_table forces that regardless of table.* here) -- these table
    settings only govern a table with no forced style, e.g. one docgen.fill
    filled from a template whose extraction never classified a border."""
    return RandomStyleConfig(
        paragraph=ParagraphStyleConfig(
            font_choices=[base_font],
            heading_font_choices=[base_font],
            body_font_size_pt_range=(11, 11),
            heading_font_size_pt_range=(14, 14),
            color_palette=[(0, 0, 0)],
            random_color_probability=0.0,
            bold_probability=0.0,
            italic_probability=0.0,
            underline_probability=0.0,
            alignment_weights={"LEFT": 1.0},
            first_line_indent_cm_range=(0.0, 0.0),
            space_before_pt_range=(4.0, 4.0),
            space_after_pt_range=(4.0, 4.0),
            line_spacing_range=(1.15, 1.15),
            border_probability=0.0,
            named_heading_style_probability=1.0,
        ),
        table=TableStyleConfig(
            named_style_probability=0.0,
            border_probability=1.0,
            border_style_choices=["single"],
            border_width_pt_range=(1.0, 1.0),
            border_color_palette=[(0, 0, 0)],
            random_border_color_probability=0.0,
            cell_shading_probability=0.0,
            header_row_shading_probability=0.0,
            header_row_bold=True,
            cell_padding_cm_range=(0.1, 0.1),
            cell_alignment_weights={"LEFT": 1.0},
        ),
        page=PageStyleConfig(
            landscape_probability=1.0 if landscape else 0.0,
            margin_cm_range=(2.0, 2.0),
            margin_top_cm_range=(margins_cm[0], margins_cm[0]) if margins_cm else None,
            margin_bottom_cm_range=(margins_cm[1], margins_cm[1]) if margins_cm else None,
            margin_left_cm_range=(margins_cm[2], margins_cm[2]) if margins_cm else None,
            margin_right_cm_range=(margins_cm[3], margins_cm[3]) if margins_cm else None,
            page_size_weights={page_size: 1.0},
            header_probability=0.0,
            footer_probability=0.0,
            page_border_probability=0.0,
            column_count_weights={1: 1.0},
            toc_probability=0.0,
            new_section_before_heading1_probability=0.0,
            page_break_before_heading1_probability=0.0,
        ),
        image=ImageStyleConfig(
            insertion_probability=1.0,
            width_cm_range=(8.0, 8.0),
            alignment_weights={"CENTER": 1.0},
        ),
    )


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

    def note(self, name: str, value: Any) -> None:
        """Record a bookkeeping fact in the same log summarize()/stats.py
        read from -- for something the builder needs downstream analysis
        to know (e.g. which block index a section break landed on), not a
        sampled decision itself."""
        self.log.append((name, value))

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

    def _font_size(self, lo: float, hi: float) -> float:
        """Uniform over lo, lo + step, ..., hi. With step 1 this is exactly
        rng.randint(lo, hi) (same draw, int result)."""
        step = self.config.paragraph.font_size_step_pt
        if step == 1:
            return self.rng.randint(int(lo), int(hi))
        return lo + self.rng.randint(0, int(round((hi - lo) / step))) * step

    def body_font_size(self) -> float:
        lo, hi = self.config.paragraph.body_font_size_pt_range
        return self._record("body_font_size_pt", self._font_size(lo, hi))

    def heading_font_size(self, level: int) -> float:
        lo, hi = self.config.paragraph.heading_font_size_pt_range
        # deeper heading levels get progressively smaller, still randomized
        shrink = max(0, (level - 1) * 2)
        value = max(lo, self._font_size(lo, max(lo, hi - shrink)))
        return self._record("heading_font_size_pt", value)

    def _random_rgb(self) -> RGB:
        return (self.rng.randint(0, 255), self.rng.randint(0, 255), self.rng.randint(0, 255))

    def text_color(self) -> RGB:
        if self.flip(self.config.paragraph.random_color_probability):
            color = self._random_rgb()
        else:
            color = self.choice(self.config.paragraph.color_palette)
        return self._record("text_color", color)

    def alignment(self) -> str:
        return self._record("alignment", self.weighted_choice(self.config.paragraph.alignment_weights))

    def is_bold(self) -> bool:
        return self._record("bold", self.flip(self.config.paragraph.bold_probability))

    def is_italic(self) -> bool:
        return self._record("italic", self.flip(self.config.paragraph.italic_probability))

    def is_underline(self) -> bool:
        return self._record("underline", self.flip(self.config.paragraph.underline_probability))

    def should_use_named_heading_style(self) -> bool:
        return self._record(
            "named_heading_style_used", self.flip(self.config.paragraph.named_heading_style_probability)
        )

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
        if self.flip(self.config.table.random_border_color_probability):
            color = self._random_rgb()
        else:
            color = self.choice(self.config.table.border_color_palette)
        return self._record("border_color", color)

    def table_should_use_named_style(self) -> bool:
        return self._record("table_named_style_used", self.flip(self.config.table.named_style_probability))

    def table_style_name(self) -> str:
        return self._record("table_style_name", self.choice(self.config.table.style_names))

    def cell_should_shade(self) -> bool:
        return self._record("cell_shaded", self.flip(self.config.table.cell_shading_probability))

    def cell_shading_color(self) -> RGB:
        return self._record("cell_shading_color", self.choice(self.config.table.cell_shading_palette))

    def header_row_should_shade(self) -> bool:
        return self._record("header_row_shaded", self.flip(self.config.table.header_row_shading_probability))

    def cell_padding_cm(self) -> float:
        return self._record("cell_padding_cm", self.uniform(self.config.table.cell_padding_cm_range))

    def cell_alignment(self) -> str:
        return self._record("cell_alignment", self.weighted_choice(self.config.table.cell_alignment_weights))

    # -- page-level ---------------------------------------------------

    def page_orientation(self) -> str:
        is_landscape = self.flip(self.config.page.landscape_probability)
        return self._record("page_orientation", "landscape" if is_landscape else "portrait")

    def page_size(self) -> str:
        return self._record("page_size", self.weighted_choice(self.config.page.page_size_weights))

    def margin_cm(self) -> float:
        return self._record("margin_cm", self.uniform(self.config.page.margin_cm_range))

    def margin_top_cm(self) -> float:
        return self._record(
            "margin_top_cm", self.uniform(self.config.page.margin_top_cm_range or self.config.page.margin_cm_range)
        )

    def margin_bottom_cm(self) -> float:
        return self._record(
            "margin_bottom_cm",
            self.uniform(self.config.page.margin_bottom_cm_range or self.config.page.margin_cm_range),
        )

    def margin_left_cm(self) -> float:
        return self._record(
            "margin_left_cm", self.uniform(self.config.page.margin_left_cm_range or self.config.page.margin_cm_range)
        )

    def margin_right_cm(self) -> float:
        return self._record(
            "margin_right_cm",
            self.uniform(self.config.page.margin_right_cm_range or self.config.page.margin_cm_range),
        )

    def should_have_header(self) -> bool:
        return self._record("has_header", self.flip(self.config.page.header_probability))

    def header_content_kind(self) -> str:
        return self._record("header_content_kind", self.weighted_choice(self.config.page.header_content_weights))

    def should_have_footer(self) -> bool:
        return self._record("has_footer", self.flip(self.config.page.footer_probability))

    def footer_content_kind(self) -> str:
        return self._record("footer_content_kind", self.weighted_choice(self.config.page.footer_content_weights))

    def should_have_page_border(self) -> bool:
        return self._record("has_page_border", self.flip(self.config.page.page_border_probability))

    def column_count(self) -> int:
        return self._record("column_count", self.weighted_choice(self.config.page.column_count_weights))

    def should_have_toc(self) -> bool:
        return self._record("has_toc", self.flip(self.config.page.toc_probability))

    def should_start_new_section(self) -> bool:
        return self._record("new_section_started", self.flip(self.config.page.new_section_before_heading1_probability))

    def should_page_break_before_heading1(self) -> bool:
        return self._record(
            "page_break_before_heading1", self.flip(self.config.page.page_break_before_heading1_probability)
        )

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
