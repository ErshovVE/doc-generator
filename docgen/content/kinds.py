"""
Shared FieldSlot.kind / synthetic-table-column-kind -> value generator
registry.

This is the single place that maps a "kind" string (from
docgen/extract/classify.py's FieldSlot.kind, or from a synthetic table
column) to a Faker/Mimesis-backed generator callable. Used by both
docgen/content/synthetic_table.py (building brand-new tables) and
docgen/fill/pipeline.py (refilling a real extracted template) so the two
never drift into two different ideas of what a "date" or "tax_id" looks
like.
"""
from __future__ import annotations

from typing import Callable, Dict, Optional, Tuple

from faker import Faker
from mimesis import Address, Datetime, Finance, Numeric, Person
from mimesis.locales import Locale

_MIMESIS_LOCALE_BY_PREFIX = {"ru": Locale.RU, "en": Locale.EN, "de": Locale.DE, "fr": Locale.FR}


def mimesis_locale(locale: str) -> Locale:
    return _MIMESIS_LOCALE_BY_PREFIX.get(locale.split("_")[0].lower(), Locale.EN)


class Providers:
    def __init__(self, locale: str, seed: Optional[int]):
        mlocale = mimesis_locale(locale)
        self.finance = Finance(locale=mlocale, seed=seed)
        self.person = Person(locale=mlocale, seed=seed)
        self.address = Address(locale=mlocale, seed=seed)
        self.dt = Datetime(seed=seed)
        self.numeric = Numeric(seed=seed)
        self.faker = Faker(locale)
        if seed is not None:
            Faker.seed(seed)
        self.is_ru = locale.split("_")[0].lower() == "ru"


def column_kinds(is_ru: bool) -> Dict[str, Tuple[str, Callable[[Providers], str]]]:
    """Header label and generator per column/slot kind. Tax/registration-
    number labels and providers switch with locale (Faker's ru_RU has real
    INN/OGRN generators with correct-looking checksums; other locales get
    SSN/EIN instead) -- everything else is locale-invariant by name even
    though the underlying provider is locale-aware internally.

    "email", "bank_account", "card_number", "passport", "snils", "kpp",
    "vin", "ip_address", "url", and "percent" have no counterpart in
    synthetic_table.py's original column set -- they exist because
    docgen/extract/classify.py classifies these in prose, but
    synthetic_table.py never had those column kinds before docgen.fill
    needed them. Without "bank_account"/"card_number"/"snils", each of
    those fell through to the catch-all "phone" pattern (any long digit
    run), so a real account/card/SNILS number was replaced by a
    plausible-looking but semantically wrong phone number."""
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
        "email": ("Email", lambda p: p.faker.email()),
        "bank_account": (
            "Расчетный счет" if is_ru else "Bank Account",
            (lambda p: p.faker.checking_account()) if is_ru else (lambda p: p.faker.bban()),
        ),
        "card_number": ("Card Number", lambda p: p.faker.credit_card_number()),
        "passport": ("Passport", lambda p: p.faker.passport_number()),
        "snils": (
            "СНИЛС" if is_ru else "National ID",
            (lambda p: p.faker.snils()) if is_ru else (lambda p: p.faker.numerify("###########")),
        ),
        "kpp": ("КПП", lambda p: p.faker.numerify("#########")),  # no real Faker/Mimesis KPP generator exists
        "vin": ("VIN", lambda p: p.faker.vin()),
        "ip_address": ("IP Address", lambda p: p.faker.ipv4()),
        "url": ("URL", lambda p: p.faker.url()),
        "percent": ("Percent", lambda p: f"{p.numeric.integer_number(0, 100)}%"),
        "tax_id": (
            "INN" if is_ru else "SSN",
            (lambda p: p.faker.businesses_inn()) if is_ru else (lambda p: p.faker.ssn()),
        ),
        "reg_number": (
            "OGRN" if is_ru else "EIN",
            (lambda p: p.faker.businesses_ogrn()) if is_ru else (lambda p: p.faker.ein()),
        ),
    }
