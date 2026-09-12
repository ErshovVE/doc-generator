"""
Generic synthetic table generator, independent of content_source.

Used by the `modules.tables` config (see docgen/config.py): whenever the
page-assembly loop in generate.py rolls a table into existence, it calls
generate_synthetic_table() with the configured rows_range/cols_range,
rather than relying on whatever table (if any) a content source happened
to produce -- that's what makes table size actually controllable.

Column "kinds" mix Mimesis (name/company/date/amount/city/address -- the
original set) with Faker (phone/postal code/IBAN/tax and registration
IDs) -- the latter exist specifically because real business documents are
dense with digit-heavy identifiers (INN, OGRN, SSN, EIN, phone numbers,
postal codes) that plain lorem-ipsum-style prose never produces, which
otherwise leaves generated pages conspicuously number-poor.

The kind -> generator registry itself lives in docgen/content/kinds.py,
shared with docgen/fill/pipeline.py (which refills an extracted template's
FieldSlots using the same kinds).
"""
from __future__ import annotations

import random
from typing import List, Optional, Tuple

from .base import TableCellContent, TableContent
from .kinds import Providers, column_kinds


def generate_synthetic_table(
    rng: random.Random,
    rows_range: Tuple[int, int],
    cols_range: Tuple[int, int],
    locale: str = "en_US",
    seed: Optional[int] = None,
) -> TableContent:
    """Build a table with a random column composition and a random size
    within the given (rows, cols) ranges. `rng` drives structure (which
    columns, how many rows); `seed` seeds the Mimesis/Faker providers that
    fill cell content -- pass the same values you'd pass anywhere else in
    the pipeline for reproducibility."""
    providers = Providers(locale, seed)
    kinds = column_kinds(providers.is_ru)

    n_cols = rng.randint(*cols_range)
    kind_names = list(kinds)
    chosen_kinds = rng.sample(kind_names, k=min(n_cols, len(kind_names)))
    while len(chosen_kinds) < n_cols:
        chosen_kinds.append(rng.choice(kind_names))

    headers = [kinds[k][0] for k in chosen_kinds]
    generators = [kinds[k][1] for k in chosen_kinds]

    n_rows = rng.randint(*rows_range)
    rows: List[List[TableCellContent]] = [[TableCellContent(text=h, is_header=True) for h in headers]]
    for _ in range(n_rows):
        rows.append([TableCellContent(text=gen(providers)) for gen in generators])

    caption = f"Table: {', '.join(headers)} ({n_rows} rows)"
    return TableContent(rows=rows, caption=caption)
