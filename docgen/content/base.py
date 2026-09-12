"""
Content-source-agnostic document model.

A ContentBlock knows nothing about python-docx, styling, or rendering -- it
is the "what" (this is a level-2 heading, this is a table with these cells)
that any content source (Wikipedia, Faker/Mimesis, later a real corpus)
produces, and that the builder later turns into a styled .docx. Keeping this
layer independent is what lets the ground-truth layer we add next describe
"paragraph #7 is a table caption" without caring how paragraph #7's text
was generated.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Literal, Optional

BlockType = Literal["heading", "paragraph", "table", "image", "list"]


@dataclass
class TableCellContent:
    text: str
    row_span: int = 1
    col_span: int = 1
    is_header: bool = False
    # a cell can hold a small table instead of text (nested_table set) --
    # when set, `text` is ignored by the builder.
    nested_table: Optional[TableContent] = None


@dataclass
class TableContent:
    rows: List[List[TableCellContent]]
    caption: Optional[str] = None
    # Forces docgen/builder.py::_render_table's border pattern to one of
    # "none"/"full"/"horizontal_only" instead of sampling one via
    # StyleSampler -- set by docgen/fill/pipeline.py when the table came
    # from an extracted TemplateBlock with a classified border style; left
    # None (the default) for every table docgen.generate/synthetic_table.py
    # builds from scratch, which keeps today's fully-random behavior.
    border_style: Optional[str] = None


@dataclass
class ImageContent:
    source_url: str
    alt_text: str = ""
    data: Optional[bytes] = None


@dataclass
class ListContent:
    items: List[str]
    ordered: bool = False


@dataclass
class ContentBlock:
    type: BlockType
    text: Optional[str] = None
    level: int = 1
    table: Optional[TableContent] = None
    image: Optional[ImageContent] = None
    list: Optional[ListContent] = None
    # short language code (e.g. "en", "ru") the block's text was generated
    # in -- set by the content source, consumed by docgen/stats.py to break
    # counts down per language. None when a source doesn't know/care (kept
    # optional rather than defaulting to a fake language so stats can
    # report it honestly as "unknown").
    language: Optional[str] = None
