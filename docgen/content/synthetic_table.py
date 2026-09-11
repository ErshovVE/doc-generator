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
"""
from __future__ import annotations

import random
from typing import Callable, Dict, List, Optional, Tuple

from faker import Faker
from mimesis import Address, Datetime, Finance, Numeric, Person
from mimesis.locales import Locale

from .base import TableCellContent, TableContent

_MIMESIS_LOCALE_BY_PREFIX = {"ru": Locale.RU, "en": Locale.EN, "de": Locale.DE, "fr": Locale.FR}


def _mimesis_locale(locale: str) -> Locale:
    return _MIMESIS_LOCALE_BY_PREFIX.get(locale.split("_")[0].lower(), Locale.EN)


class _Providers:
    def __init__(self, locale: str, seed: Optional[int]):
        mlocale = _mimesis_locale(locale)
        self.finance = Finance(locale=mlocale, seed=seed)
        self.person = Person(locale=mlocale, seed=seed)
        self.address = Address(locale=mlocale, seed=seed)
        self.dt = Datetime(seed=seed)
        self.numeric = Numeric(seed=seed)
        self.faker = Faker(locale)
        if seed is not None:
            Faker.seed(seed)
        self.is_ru = locale.split("_")[0].lower() == "ru"


def _column_kinds(is_ru: bool) -> Dict[str, Tuple[str, Callable[[_Providers], str]]]:
    """Header label and generator per column kind. Tax/registration-number
    labels and providers switch with locale (Faker's ru_RU has real INN/
    OGRN generators with correct-looking checksums; other locales get
    SSN/EIN instead) -- everything else is locale-invariant by name even
    though the underlying provider is locale-aware internally."""
    return {
        "name": ("Name", lambda p: p.person.full_name()),
        "occupation": ("Occupation", lambda p: p.person.occupation()),
        "company": ("Company", lambda p: p.finance.company()),
        "item": ("Item", lambda p: p.finance.stock_name()),
        "date": ("Date", lambda p: p.dt.date().isoformat()),
        "amount": ("Amount", lambda p: f"{p.numeric.float_number(10.0, 5000.0):.2f} {p.finance.currency_symbol()}"),
        "city": ("City", lambda p: p.address.city()),
        "address": ("Address", lambda p: p.address.address()),
        "phone": ("Phone", lambda p: p.faker.phone_number()),
        "postal_code": ("Postal Code", lambda p: p.faker.postcode()),
        "iban": ("IBAN", lambda p: p.faker.iban()),
        "tax_id": (
            "INN" if is_ru else "SSN",
            (lambda p: p.faker.businesses_inn()) if is_ru else (lambda p: p.faker.ssn()),
        ),
        "reg_number": (
            "OGRN" if is_ru else "EIN",
            (lambda p: p.faker.businesses_ogrn()) if is_ru else (lambda p: p.faker.ein()),
        ),
    }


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
    providers = _Providers(locale, seed)
    column_kinds = _column_kinds(providers.is_ru)

    n_cols = rng.randint(*cols_range)
    kind_names = list(column_kinds)
    chosen_kinds = rng.sample(kind_names, k=min(n_cols, len(kind_names)))
    while len(chosen_kinds) < n_cols:
        chosen_kinds.append(rng.choice(kind_names))

    headers = [column_kinds[k][0] for k in chosen_kinds]
    generators = [column_kinds[k][1] for k in chosen_kinds]

    n_rows = rng.randint(*rows_range)
    rows: List[List[TableCellContent]] = [[TableCellContent(text=h, is_header=True) for h in headers]]
    for _ in range(n_rows):
        rows.append([TableCellContent(text=gen(providers)) for gen in generators])

    caption = f"Table: {', '.join(headers)} ({n_rows} rows)"
    return TableContent(rows=rows, caption=caption)
