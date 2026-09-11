"""
Synthetic (non-scraped) content source.

Faker generates the flowing text (headings, paragraph prose) -- its
providers are built for that. A Pillow-drawn placeholder stands in for a
real photo, so "insert an image" still exercises the same code path as the
Wikipedia source.

Tables are NOT produced here -- see docgen/content/synthetic_table.py and
the `modules.tables` config: table insertion is a page-assembly decision
(probability per page, controllable row/col range) independent of which
content source is producing the surrounding prose, not a fixed feature of
either source.
"""
from __future__ import annotations

import io
import random
from typing import List, Optional, Tuple

from faker import Faker
from PIL import Image, ImageDraw

from .base import ContentBlock, ImageContent, ListContent


def _make_details_text(faker: Faker, is_ru: bool) -> str:
    """A short "letterhead"-style line of real identifiers (phone, address,
    tax/registration numbers) -- Faker's own .paragraph()/.sentence() are
    lorem-ipsum word salad with no digits at all, which otherwise leaves
    generated pages conspicuously number-poor next to a real document."""
    phone = faker.phone_number()
    address = faker.address().replace("\n", ", ")
    if is_ru:
        ids = f"INN {faker.businesses_inn()}, OGRN {faker.businesses_ogrn()}"
    else:
        ids = f"SSN {faker.ssn()}, EIN {faker.ein()}"
    return f"Contact: {phone}. Address: {address}. {ids}."


def _make_placeholder_image(rng: random.Random, caption: str) -> bytes:
    width, height = rng.randint(500, 900), rng.randint(300, 600)
    color = tuple(rng.randint(120, 220) for _ in range(3))
    img = Image.new("RGB", (width, height), color=color)
    draw = ImageDraw.Draw(img)
    border = tuple(max(0, c - 60) for c in color)
    draw.rectangle([4, 4, width - 5, height - 5], outline=border, width=4)
    text = caption[:40]
    bbox = draw.textbbox((0, 0), text)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((width - tw) / 2, (height - th) / 2), text, fill=border)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def generate_fake_article(
    seed: Optional[int] = None,
    locales: Tuple[str, ...] = ("ru_RU", "en_US"),
    n_sections: int = 4,
    include_images: bool = True,
    sentences_range: Tuple[int, int] = (3, 7),
) -> List[ContentBlock]:
    """One Faker instance per configured locale, built once up front; every
    paragraph/table-adjacent block below picks a random locale and uses
    that instance -- mixed-language pages, not one language for the whole
    document (see GenerationConfig.locales)."""
    rng = random.Random(seed)
    if seed is not None:
        Faker.seed(seed)
    fakers = {loc: Faker(loc) for loc in locales}

    def pick():
        loc = rng.choice(locales)
        return loc, fakers[loc], loc.split("_")[0].lower() == "ru"

    def lang_code(loc: str) -> str:
        return loc.split("_")[0].lower()

    loc0, faker0, _ = pick()
    blocks: List[ContentBlock] = [
        ContentBlock(type="heading", text=faker0.catch_phrase(), level=1, language=lang_code(loc0))
    ]

    for _ in range(n_sections):
        h_loc, heading_faker, _ = pick()
        blocks.append(
            ContentBlock(type="heading", text=heading_faker.bs().capitalize(), level=2, language=lang_code(h_loc))
        )

        for _ in range(rng.randint(1, 3)):
            p_loc, p_faker, _ = pick()
            blocks.append(
                ContentBlock(
                    type="paragraph",
                    text=p_faker.paragraph(nb_sentences=rng.randint(*sentences_range)),
                    language=lang_code(p_loc),
                )
            )

        if rng.random() < 0.35:
            d_loc, d_faker, d_is_ru = pick()
            blocks.append(
                ContentBlock(type="paragraph", text=_make_details_text(d_faker, d_is_ru), language=lang_code(d_loc))
            )

        if rng.random() < 0.4:
            l_loc, l_faker, _ = pick()
            items = [l_faker.sentence(nb_words=rng.randint(3, 7)) for _ in range(rng.randint(3, 6))]
            blocks.append(
                ContentBlock(
                    type="list",
                    list=ListContent(items=items, ordered=rng.random() < 0.5),
                    language=lang_code(l_loc),
                )
            )

        if include_images and rng.random() < 0.5:
            i_loc, i_faker, _ = pick()
            caption = i_faker.catch_phrase()
            blocks.append(
                ContentBlock(
                    type="image",
                    image=ImageContent(source_url="placeholder://faker", alt_text=caption, data=_make_placeholder_image(rng, caption)),
                    language=lang_code(i_loc),
                )
            )

    last_loc, last_faker, _ = pick()
    blocks.append(
        ContentBlock(
            type="paragraph",
            text=last_faker.paragraph(nb_sentences=rng.randint(*sentences_range)),
            language=lang_code(last_loc),
        )
    )
    return blocks
