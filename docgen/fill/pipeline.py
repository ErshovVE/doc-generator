"""
Refills an extracted docgen.extract.TemplateDocument with synthetic
content, producing a List[ContentBlock] ready for docgen.builder.build_docx.

    from docgen.fill.pipeline import fill_template, load_template
    doc = load_template(Path("templates/contract_v1.yaml"))
    blocks = fill_template(doc, seed=1, locale="ru_RU")
    docx = build_docx(blocks, StyleSampler(RandomStyleConfig(), seed=1))

Every TemplateBlock becomes one ContentBlock of the same `type`/`level`;
text outside a FieldSlot is copied verbatim (it's structural/template
text, not PII -- see docgen/extract/schema.py's module docstring), while
each FieldSlot span is replaced with a freshly generated value of the
same `kind`, via the same registry docgen/content/synthetic_table.py uses
(docgen/content/kinds.py) so a "date" or "tax_id" here looks exactly like
one in a from-scratch synthetic table.

A FieldSlot.kind that has no generator in the registry is NOT copied
through as its original raw_text (that would leak a real document's value
into every generated copy): it's replaced by a same-shape scramble --
digits for digits, letters for letters of the same script and case,
punctuation/whitespace kept (see _scramble_like). KNOWN LIMITATION that
remains: text outside any FieldSlot is still copied verbatim, so a real
value the classifier never flagged at all (e.g. a person's name, which no
regex here detects) reaches the output unchanged -- review template.yaml
before filling a template extracted from a real, non-anonymized document.

docgen.extract never actually emits `type == "list"` blocks today (only
docgen/extract/schema.py's BlockType Literal allows for it), so the list
branch below is a thin, best-effort placeholder: it splits the
(slot-substituted) block text on newlines rather than implementing any
real list-item extraction.
"""
from __future__ import annotations

import random
import re
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from ..content.base import (
    ContentBlock,
    ImageContent,
    ListContent,
    PageGeometry,
    TableCellContent,
    TableContent,
)
from ..content.kinds import Providers, column_kinds, slot_only_kinds
from ..content.local_images import list_local_images, pick_local_image
from ..extract.schema import (
    BBox,
    FieldSlot,
    TemplateBlock,
    TemplateDocument,
    TemplatePage,
    TemplateTableCell,
)

_unknown_kind_warned: set = set()

_LATIN_LOWER = "abcdefghijklmnopqrstuvwxyz"
_CYRILLIC_LOWER = "абвгдежзийклмнопрстуфхцчшщъыьэюя"


def _scramble_like(raw_text: str, rng: random.Random) -> str:
    """A random string with raw_text's exact shape: each digit becomes a
    random digit, each letter a random letter of the same script (Latin/
    Cyrillic) and case, everything else (separators, spaces) is kept --
    so a slot of an unknown kind still looks like the same kind of value
    and keeps its width, without reproducing the real one."""
    out = []
    for ch in raw_text:
        if ch.isdigit():
            out.append(rng.choice("0123456789"))
        elif ch.isalpha():
            alphabet = _CYRILLIC_LOWER if ch.lower() in _CYRILLIC_LOWER else _LATIN_LOWER
            picked = rng.choice(alphabet)
            out.append(picked.upper() if ch.isupper() else picked)
        else:
            out.append(ch)
    return "".join(out)


def _fill_value(providers: Providers, kinds: dict[str, Any], slot: FieldSlot) -> str:
    entry = kinds.get(slot.kind)
    if entry is None:
        # Unknown kind (e.g. classify.py grew a new one this registry
        # hasn't caught up with yet) -- scramble the original span into a
        # same-shape random value rather than crash a whole fill run over
        # one unmapped slot, and never copy the real value through; warn
        # once per kind per process so the gap is visible without being noisy.
        if slot.kind not in _unknown_kind_warned:
            print(f"WARNING: no generator for FieldSlot.kind={slot.kind!r}; using a same-shape random value")
            _unknown_kind_warned.add(slot.kind)
        return _scramble_like(slot.raw_text, providers.faker.random)
    _, generator = entry
    value = generator(providers)
    if slot.kind == "year_range":
        value = _with_source_year_separator(value, slot.raw_text)
    return value


_YEAR_SEPARATOR_RE = re.compile(r"\d{4}(\s*[-\u2013\u2014]\s*)\d{4}")


def _with_source_year_separator(value: str, raw_text: str) -> str:
    """Re-join a generated "YYYY - YYYY" with the source's own separator
    ("2015-2018", "2019 – 2023") so the filled span looks like the original."""
    source = _YEAR_SEPARATOR_RE.search(raw_text)
    generated = _YEAR_SEPARATOR_RE.search(value)
    if not source or not generated:
        return value
    return value[: generated.start(1)] + source.group(1) + value[generated.end(1):]


def _substitute_slots(text: str, slots: list[FieldSlot], providers: Providers, kinds: dict[str, Any]) -> str:
    if not slots:
        return text
    # Replace from the end of the string backwards so earlier (start, end)
    # offsets stay valid after a replacement whose length differs from the
    # original span's length -- replacing left-to-right would silently
    # corrupt every later slot's offsets the moment one substitution
    # changes the string's length.
    result = text
    for slot in sorted(slots, key=lambda s: s.start, reverse=True):
        value = _fill_value(providers, kinds, slot)
        result = result[: slot.start] + value + result[slot.end :]
    return result


def _fill_table_cell(cell: TemplateTableCell, providers: Providers, kinds: dict[str, Any]) -> TableCellContent:
    return TableCellContent(
        text=_substitute_slots(cell.text, cell.slots, providers, kinds),
        row_span=cell.row_span,
        col_span=cell.col_span,
        is_header=cell.is_header,
    )


def _fill_block(
    block: TemplateBlock,
    providers: Providers,
    kinds: dict[str, Any],
    local_image_paths: list[Path],
    rng: random.Random,
) -> ContentBlock:
    if block.type == "table":
        rows = [[_fill_table_cell(cell, providers, kinds) for cell in row] for row in (block.table_rows or [])]
        return ContentBlock(
            type="table",
            table=TableContent(
                rows=rows, border_style=block.table_border_style, column_widths_pt=block.table_column_widths_pt,
                font_size_pt=block.table_font_size_pt, row_heights_pt=block.table_row_heights_pt,
                header_bold=block.table_header_bold, border_width_pt=block.table_border_width_pt,
            ),
            level=block.level,
            column=block.column, column_x0_pt=block.column_x0_pt,
            page_index=block.page_index, space_before_pt=block.space_before_pt,
        )

    if block.type == "image":
        image_content = pick_local_image(local_image_paths, rng) if local_image_paths else None
        if image_content is None:
            # No bytes were ever captured by docgen.extract for this block
            # (schema.py's TemplateBlock.image_alt: "for image (no bytes
            # stored)") -- builder.py's _add_image_block renders a neutral
            # placeholder of the source picture's size (image_size_pt) in
            # its place, or skips it when the size isn't known either.
            image_content = ImageContent(source_url="", alt_text=block.image_alt or "")
        image_size_pt = (
            (round(block.bbox[2] - block.bbox[0], 1), round(block.bbox[3] - block.bbox[1], 1))
            if block.bbox is not None else None
        )
        return ContentBlock(
            type="image", image=image_content, level=block.level,
            column=block.column, column_x0_pt=block.column_x0_pt, page_index=block.page_index,
            image_size_pt=image_size_pt, alignment=block.alignment, left_indent_pt=block.left_indent_pt,
            space_before_pt=block.space_before_pt,
        )

    # heading / paragraph / list all key off block.text the same way, and
    # all three carry over whatever real styling docgen.extract recovered
    # (see docgen/extract/schema.py's TemplateBlock.font_name et al.) --
    # docgen/builder.py::_style_run prefers these over StyleSampler when set.
    text = _substitute_slots(block.text or "", block.slots, providers, kinds)
    if block.type == "list":
        items = text.split("\n") if text else []
        return ContentBlock(
            type="list", list=ListContent(items=items), level=block.level,
            font_name=block.font_name, font_size_pt=block.font_size_pt,
            bold=block.bold, italic=block.italic, color_rgb=block.color_rgb,
            alignment=block.alignment, trailing_blank_width_pt=block.trailing_blank_width_pt,
            left_indent_pt=block.left_indent_pt, space_before_pt=block.space_before_pt,
            column=block.column, column_x0_pt=block.column_x0_pt, page_index=block.page_index,
        )
    return ContentBlock(
        type=block.type, text=text, level=block.level,
        font_name=block.font_name, font_size_pt=block.font_size_pt,
        bold=block.bold, italic=block.italic, color_rgb=block.color_rgb,
        alignment=block.alignment, trailing_blank_width_pt=block.trailing_blank_width_pt,
        left_indent_pt=block.left_indent_pt, space_before_pt=block.space_before_pt,
        column=block.column, column_x0_pt=block.column_x0_pt, page_index=block.page_index, right_tab_stop_pt=block.right_tab_stop_pt,
        tab_stops_pt=block.tab_stops_pt, line_pitch_pt=block.line_pitch_pt,
    )


def fill_template(
    doc: TemplateDocument,
    seed: int | None = None,
    locale: str = "en_US",
    local_image_dirs: list[str] | None = None,
) -> list[ContentBlock]:
    """Turn every TemplateBlock in `doc` into a ContentBlock, replacing each
    FieldSlot with a synthetic value of the same kind. `seed` drives both
    which values are generated and (when local_image_dirs is given) which
    local image file is picked per image block."""
    providers = Providers(locale, seed)
    kinds = {**column_kinds(providers.is_ru), **slot_only_kinds(providers.is_ru)}
    rng = random.Random(seed)
    local_image_paths = list_local_images(local_image_dirs) if local_image_dirs else []

    return [_fill_block(block, providers, kinds, local_image_paths, rng) for block in doc.blocks]


def dominant_font(blocks: list[ContentBlock], default: str = "Times New Roman") -> str:
    """The most common extracted font_name across `blocks`, for use as the
    fallback base font (docgen/style.py::fill_style_config's `base_font`)
    on whichever blocks/cells didn't get their own extracted style -- e.g.
    table cells, or a heading whose font_name normalization came back None.
    Falls back to `default` when no block carries an extracted font at all
    (a template with no PDF style info, or a docgen.samples build)."""
    counts = Counter(b.font_name for b in blocks if b.font_name)
    return counts.most_common(1)[0][0] if counts else default


def is_landscape_page(doc: TemplateDocument) -> bool:
    """Whether the source PDF's first page is landscape -- drives
    fill_style_config's `landscape` param so a filled document keeps the
    source's actual orientation instead of a random one. Reads
    TemplatePage.orientation (computed once by docgen/extract/pdf_layout.py
    ::compute_page_geometry, or backfilled from width/height for an older
    YAML by _page_from_dict) rather than re-deriving it from width/height
    here -- one source of truth."""
    if not doc.pages:
        return False
    return doc.pages[0].orientation == "landscape"


def page_size_name(doc: TemplateDocument, default: str = "A4") -> str:
    """The source PDF's own paper size (A4/A3/A5/Letter/Legal), for
    fill_style_config's `page_size` param -- falls back to `default` when
    the page didn't match a known size closely enough (see
    docgen/extract/pdf_layout.py::_match_page_size_name) or there's no
    page info at all."""
    if not doc.pages:
        return default
    return doc.pages[0].page_size_name or default


def page_margins_cm(doc: TemplateDocument, default_cm: float = 2.0) -> tuple[float, float, float, float]:
    """(top, bottom, left, right) margins in cm, from the source PDF's own
    extracted content bounding box (docgen/extract/pdf_layout.py::
    compute_page_geometry) -- falls back to `default_cm` per side that
    wasn't recovered (no pages, or a page with no extracted content at
    all, e.g. blank)."""
    if not doc.pages:
        return (default_cm, default_cm, default_cm, default_cm)
    return _margins_cm(doc.pages[0], default_cm)


_PT_PER_CM = 28.3465


def _margins_cm(page: TemplatePage, default_cm: float) -> tuple[float, float, float, float]:
    return tuple(  # type: ignore[return-value]
        (pt / _PT_PER_CM) if pt is not None else default_cm
        for pt in (page.margin_top_pt, page.margin_bottom_pt, page.margin_left_pt, page.margin_right_pt)
    )


def page_geometries(
    doc: TemplateDocument, default_size: str = "A4", default_margin_cm: float = 2.0
) -> dict[int, PageGeometry]:
    """Each template page's paper, by page index, for build_docx's
    `page_geometries` -- so a page whose orientation or size differs from
    the one before it (TemplatePage.orientation, editable in the YAML)
    gets its own .docx section instead of inheriting the first page's."""
    return {
        page.index: PageGeometry(
            orientation=page.orientation,
            size_name=page.page_size_name or default_size,
            margins_cm=_margins_cm(page, default_margin_cm),
        )
        for page in doc.pages
    }


def _bbox_from_list(raw: list[float] | None) -> BBox | None:
    return tuple(raw) if raw is not None else None  # type: ignore[return-value]


def _slot_from_dict(raw: dict[str, Any]) -> FieldSlot:
    return FieldSlot(
        start=raw["start"],
        end=raw["end"],
        kind=raw["kind"],
        raw_text=raw["raw_text"],
        confidence=raw.get("confidence", 1.0),
        bbox=_bbox_from_list(raw.get("bbox")),
    )


def _cell_from_dict(raw: dict[str, Any]) -> TemplateTableCell:
    return TemplateTableCell(
        text=raw["text"],
        row_span=raw.get("row_span", 1),
        col_span=raw.get("col_span", 1),
        is_header=raw.get("is_header", False),
        slots=[_slot_from_dict(s) for s in raw.get("slots", [])],
    )


def _block_from_dict(raw: dict[str, Any]) -> TemplateBlock:
    table_rows = raw.get("table_rows")
    return TemplateBlock(
        type=raw["type"],
        page_index=raw["page_index"],
        text=raw.get("text"),
        level=raw.get("level", 1),
        bbox=_bbox_from_list(raw.get("bbox")),
        slots=[_slot_from_dict(s) for s in raw.get("slots", [])],
        table_rows=(
            [[_cell_from_dict(cell) for cell in row] for row in table_rows] if table_rows is not None else None
        ),
        image_alt=raw.get("image_alt"),
        table_border_style=raw.get("table_border_style"),
        table_column_widths_pt=raw.get("table_column_widths_pt"),
        table_font_size_pt=raw.get("table_font_size_pt"),
        table_row_heights_pt=raw.get("table_row_heights_pt"),
        table_header_bold=raw.get("table_header_bold"),
        table_border_width_pt=raw.get("table_border_width_pt"),
        font_name=raw.get("font_name"),
        font_size_pt=raw.get("font_size_pt"),
        bold=raw.get("bold"),
        italic=raw.get("italic"),
        color_rgb=(tuple(raw["color_rgb"]) if raw.get("color_rgb") is not None else None),
        alignment=raw.get("alignment"),
        trailing_blank_width_pt=raw.get("trailing_blank_width_pt"),
        left_indent_pt=raw.get("left_indent_pt"),
        space_before_pt=raw.get("space_before_pt"),
        column=raw.get("column"),
        right_tab_stop_pt=raw.get("right_tab_stop_pt"),
        column_x0_pt=raw.get("column_x0_pt"),
        tab_stops_pt=raw.get("tab_stops_pt"),
        line_pitch_pt=raw.get("line_pitch_pt"),
    )


def _page_from_dict(raw: dict[str, Any]) -> TemplatePage:
    width_pt = raw["width_pt"]
    height_pt = raw["height_pt"]
    # "orientation" is absent in a YAML written before this field existed --
    # derive it from width/height rather than defaulting blindly to
    # "portrait" (TemplatePage's own dataclass default), which would be
    # silently wrong for an old landscape-page template.
    orientation = raw.get("orientation") or ("landscape" if width_pt > height_pt else "portrait")
    return TemplatePage(
        index=raw["index"],
        width_pt=width_pt,
        height_pt=height_pt,
        dpi=raw["dpi"],
        render_path=raw.get("render_path"),
        orientation=orientation,
        page_size_name=raw.get("page_size_name"),
        margin_top_pt=raw.get("margin_top_pt"),
        margin_bottom_pt=raw.get("margin_bottom_pt"),
        margin_left_pt=raw.get("margin_left_pt"),
        margin_right_pt=raw.get("margin_right_pt"),
    )


def load_template(path: Path) -> TemplateDocument:
    """Inverse of docgen.extract.pipeline.write_template -- reads the plain-
    dict YAML shape TemplateDocument.to_dict() produces back into the
    TemplateDocument/TemplateBlock/FieldSlot/TemplateTableCell dataclasses.
    Written as explicit per-class construction (not a generic reflection-
    based loader), matching docgen/config.py's own stated preference for
    spelling out which YAML key maps to which field rather than deriving it
    by walking the dataclass tree."""
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return TemplateDocument(
        source_pdf=raw["source_pdf"],
        extracted_at=raw["extracted_at"],
        pages=[_page_from_dict(p) for p in raw["pages"]],
        blocks=[_block_from_dict(b) for b in raw["blocks"]],
    )
