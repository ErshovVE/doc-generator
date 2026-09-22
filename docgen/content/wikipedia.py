"""
Wikipedia content source: pulls a random article's headings, paragraphs,
and images via Wikimedia's public REST API and turns them into
ContentBlocks the builder can render.

This is a best-effort HTML scrape, not a faithful MediaWiki parser --
infoboxes, navboxes, citations, and math markup are deliberately skipped
rather than handled correctly, since the goal here is varied, realistic-
looking prose for synthetic training data, not article fidelity.

Tables are deliberately NOT scraped here: a real `<table class="wikitable">`
has whatever size the article happens to have, which conflicts with the
`modules.tables.rows_range`/`cols_range` config -- see
docgen/content/synthetic_table.py for the size-controllable table module
used instead, regardless of content source.
"""
from __future__ import annotations

import re
import time
from email.utils import parsedate_to_datetime
from typing import List, Optional, Tuple
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup, Tag

from .base import ContentBlock, ImageContent, ListContent

_USER_AGENT = "doc-generator/0.1 (synthetic training-data generator; no contact configured)"
_API_ROOT = "https://{lang}.wikipedia.org/api/rest_v1/page"

# Wrapper/box classes that are structurally present but aren't "content" in
# the sense we want (infoboxes, navboxes, citation lists, edit-section
# links, ...). Matched as a substring against each element's class list.
_SKIP_CLASS_TOKENS = (
    "infobox", "navbox", "metadata", "ambox", "hatnote", "reflist",
    "reference", "citation", "noprint", "mw-editsection", "sistersitebox",
    "navigation-not-searchable", "thumbcaption", "mw-empty-elt", "toc",
)

_MIN_PARAGRAPH_CHARS = 20
_THUMB_WIDTH_RE = re.compile(r"/(\d+)px-")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _clamp_to_sentence_range(text: str, sentences_range: Tuple[int, int]) -> Optional[str]:
    """Real Wikipedia paragraphs come in whatever length the article has --
    this makes `paragraph_sentences_range` meaningful for the wikipedia
    source too: too-short paragraphs are dropped, too-long ones truncated
    to the max (kept, not discarded, so a long lead paragraph doesn't just
    vanish)."""
    lo, hi = sentences_range
    sentences = [s for s in _SENTENCE_SPLIT_RE.split(text) if s]
    if len(sentences) < lo:
        return None
    return " ".join(sentences[:hi])


def _has_skip_class(tag: Tag) -> bool:
    classes = tag.get("class") or []
    return any(any(token in c for token in _SKIP_CLASS_TOKENS) for c in classes)


# Upper bound on one Retry-After wait -- a misbehaving/hostile header must
# not be able to park a generation run for hours.
_MAX_RETRY_AFTER_S = 60.0


def _retry_after_seconds(header_value: Optional[str], fallback: float) -> float:
    """Retry-After is either delta-seconds or an HTTP-date (RFC 9110) --
    float() alone raised ValueError on the date form."""
    if not header_value:
        return fallback
    try:
        seconds = float(header_value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(header_value)
        except (TypeError, ValueError):
            return fallback
        seconds = retry_at.timestamp() - time.time()
    return min(max(0.0, seconds), _MAX_RETRY_AFTER_S)


def _get_with_retry(url: str, max_retries: int = 4, base_delay: float = 1.5) -> requests.Response:
    """Wikimedia's public API rate-limits generic User-Agents fairly
    aggressively -- a corpus generator hitting it in a tight loop *will*
    see 429s in practice, not just in theory. Retry with backoff, honoring
    Retry-After when the server sends one."""
    last_exc: Optional[Exception] = None
    for attempt in range(max_retries):
        try:
            resp = requests.get(url, headers={"User-Agent": _USER_AGENT}, timeout=20)
        except requests.RequestException as exc:
            last_exc = exc
            time.sleep(base_delay * (2**attempt))
            continue
        if resp.status_code == 429 or resp.status_code >= 500:
            delay = _retry_after_seconds(resp.headers.get("Retry-After"), base_delay * (2**attempt))
            time.sleep(delay)
            continue
        resp.raise_for_status()
        return resp
    raise RuntimeError(f"Wikipedia request failed after {max_retries} retries: {url}") from last_exc


def _pick_random_title(lang: str) -> str:
    resp = _get_with_retry(f"{_API_ROOT.format(lang=lang)}/random/summary")
    return resp.json()["title"]


def _fetch_article_html(lang: str, title: str) -> str:
    # Percent-encoded as one path segment: a title like "AC/DC" or "C#"
    # otherwise turns into a different path or a URL fragment.
    resp = _get_with_retry(f"{_API_ROOT.format(lang=lang)}/html/{quote(title, safe='')}")
    return resp.text


def _upscale_thumb_url(url: str, target_px: int = 640) -> str:
    """Wikipedia thumbnail URLs embed the requested width as /NNNpx-; ask
    for a larger render than the article's inline thumbnail so the image
    isn't blurry once it's placed at document scale. Best-effort: if the
    URL doesn't follow this convention, it's returned unchanged."""
    return _THUMB_WIDTH_RE.sub(f"/{target_px}px-", url, count=1)


def _download_image(url: str) -> Optional[bytes]:
    try:
        resp = _get_with_retry(url, max_retries=2)
    except (requests.RequestException, RuntimeError):
        return None
    if not resp.headers.get("Content-Type", "").startswith("image/"):
        return None
    return resp.content


def _download_image_with_fallback(upscaled_url: str, original_url: str) -> Optional[bytes]:
    """Wikimedia's thumbnail server only serves a fixed whitelist of widths
    and returns 400 Bad Request for anything else -- _upscale_thumb_url's
    fixed target_px lands outside that whitelist often enough that, before
    this fallback existed, effectively 0% of images downloaded (confirmed:
    240 candidates across 8 articles, 0 downloaded). `original_url` is the
    width Wikipedia itself rendered inline, so it's guaranteed valid."""
    data = _download_image(upscaled_url)
    if data is not None:
        return data
    if upscaled_url == original_url:
        return None
    return _download_image(original_url)


def _iter_content_tags(root: Tag):
    """Yield h1-h6/p/img tags in document order, descending through
    structural wrappers (section/div) but skipping non-prose containers."""
    for child in root.find_all(recursive=False):
        if not isinstance(child, Tag):
            continue
        if _has_skip_class(child):
            continue
        if child.name in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol"):
            yield child
        elif child.name == "img":
            yield child
        elif child.name == "figure":
            img = child.find("img")
            if img is not None:
                yield img
        else:
            yield from _iter_content_tags(child)


def _parse_list(list_tag: Tag) -> Optional[ListContent]:
    items = [li.get_text(" ", strip=True) for li in list_tag.find_all("li", recursive=False)]
    items = [item for item in items if item]
    if not items:
        return None
    return ListContent(items=items, ordered=list_tag.name == "ol")


def fetch_random_article(
    lang: str = "en",
    seed: Optional[int] = None,
    max_blocks: int = 40,
    include_images: bool = True,
    sentences_range: Tuple[int, int] = (3, 7),
) -> List[ContentBlock]:
    """Fetch a random Wikipedia article and turn it into ContentBlocks.

    Note on reproducibility: Wikipedia's own /random endpoint decides which
    article you get server-side -- `seed` cannot make that choice
    reproducible. For a fully reproducible corpus, fetch and cache a pool
    of articles once, then have a seeded RNG pick from that local cache
    instead of hitting /random per generated document.
    """
    title = _pick_random_title(lang)
    html = _fetch_article_html(lang, title)
    soup = BeautifulSoup(html, "lxml")
    body = soup.body
    if body is None:
        return []

    blocks: List[ContentBlock] = [ContentBlock(type="heading", text=title, level=1)]
    heading_levels = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}

    for tag in _iter_content_tags(body):
        if len(blocks) >= max_blocks:
            break

        if tag.name in heading_levels:
            text = tag.get_text(" ", strip=True)
            if text:
                blocks.append(ContentBlock(type="heading", text=text, level=heading_levels[tag.name]))

        elif tag.name == "p":
            text = tag.get_text(" ", strip=True)
            if len(text) >= _MIN_PARAGRAPH_CHARS:
                clamped = _clamp_to_sentence_range(text, sentences_range)
                if clamped:
                    blocks.append(ContentBlock(type="paragraph", text=clamped))

        elif tag.name in ("ul", "ol"):
            list_content = _parse_list(tag)
            if list_content:
                blocks.append(ContentBlock(type="list", list=list_content))

        elif tag.name == "img" and include_images:
            src = tag.get("src")
            if not src:
                continue
            if src.startswith("//"):
                src = "https:" + src
            width = int(tag.get("data-file-width", 0) or 0)
            if width and width < 80:
                continue  # skip icons/decorative glyphs, keep real figures
            data = _download_image_with_fallback(_upscale_thumb_url(src), src)
            if data:
                blocks.append(
                    ContentBlock(
                        type="image",
                        image=ImageContent(source_url=src, alt_text=tag.get("alt", "") or "", data=data),
                    )
                )

    for block in blocks:
        block.language = lang

    return blocks
