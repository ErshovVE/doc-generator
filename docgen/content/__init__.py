from __future__ import annotations

from collections.abc import Callable

from .base import (
    ContentBlock,
    ImageContent,
    ListContent,
    TableCellContent,
    TableContent,
)

__all__ = [
    "ContentBlock",
    "ImageContent",
    "ListContent",
    "TableCellContent",
    "TableContent",
    "get_content_source",
]


def get_content_source(name: str) -> Callable[..., list]:
    """Look up a content-source function by name.

    Both sources share the same return type (list[ContentBlock]), so the
    builder never needs to know which one produced its input. Add a new
    source by writing a module with a `generate(...) -> list[ContentBlock]`
    function and registering it here.
    """
    if name == "wikipedia":
        from .wikipedia import fetch_random_article

        return fetch_random_article
    if name == "fake":
        from .fake import generate_fake_article

        return generate_fake_article
    raise ValueError(f"unknown content source: {name!r} (expected 'wikipedia' or 'fake')")
