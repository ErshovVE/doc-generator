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

from collections.abc import Callable
from datetime import datetime, timezone

from faker import Faker
from mimesis import Address, Datetime, Finance, Numeric, Person
from mimesis.locales import Locale

_MIMESIS_LOCALE_BY_PREFIX = {"ru": Locale.RU, "en": Locale.EN, "de": Locale.DE, "fr": Locale.FR}


def mimesis_locale(locale: str) -> Locale:
    return _MIMESIS_LOCALE_BY_PREFIX.get(locale.split("_")[0].lower(), Locale.EN)


class Providers:
    def __init__(self, locale: str, seed: int | None):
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


def column_kinds(is_ru: bool) -> dict[str, tuple[str, Callable[[Providers], str]]]:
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
        # A subscriber/account number ("Лицевой счет") on a utility bill --
        # personally identifying (it's how the biller looks up this one
        # customer) but not any of the other numeric-ID kinds above. No
        # real generator for this exists in Faker/Mimesis either; a plain
        # 8-digit run is a reasonable stand-in for the common case (e.g.
        # "99439296"), same approach as "kpp" above.
        "account_number": ("Лицевой счет" if is_ru else "Account Number", lambda p: p.faker.numerify("########")),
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
        # Faker has no built-in vehicle-make/model provider (that's the
        # separate, unlisted `faker_vehicle` package) -- a small curated
        # list of real make+model pairs is enough for a plausible-looking
        # "Марка (модель)" field on a vehicle-related application, without
        # adding a dependency for one field. p.faker.random_element (not
        # Python's own `random`) so the choice stays reproducible under
        # Faker.seed() the same way every other kind here is.
        "car_model": (
            "Марка (модель)" if is_ru else "Make/Model",
            lambda p: p.faker.random_element(
                elements=(
                    "Lada Vesta", "Lada Granta", "Kia Rio", "Hyundai Solaris", "Toyota Camry",
                    "Volkswagen Polo", "Renault Duster", "Skoda Octavia", "Nissan Qashqai",
                    "Chevrolet Niva", "Mazda 6", "Ford Focus", "BMW 3-Series", "Mercedes-Benz E-Class",
                )
            ),
        ),
        "license_plate": ("Гос. рег. знак" if is_ru else "License Plate", lambda p: p.faker.license_plate()),
        # A plausible vehicle manufacture year -- distinct from the "date"
        # kind's full ISO date, since a "Год выпуска" field only ever holds
        # a bare 4-digit year. Capped at the current year so a filled form
        # never claims a vehicle was made in the future.
        "year": (
            "Год выпуска" if is_ru else "Year",
            lambda p: str(p.numeric.integer_number(1995, datetime.now(tz=timezone.utc).date().year)),
        ),
    }


CHECKBOX_UNCHECKED = "\u2610"  # ☐
CHECKBOX_CHECKED = "\u2612"  # ☒


def _year_range(p: Providers) -> str:
    start = p.faker.random_int(1995, 2020)
    return f"{start} - {start + p.faker.random_int(1, 5)}"


def slot_only_kinds(is_ru: bool) -> dict[str, tuple[str, Callable[[Providers], str]]]:
    """FieldSlot kinds that only make sense inside an extracted document's
    text, never as a whole column of docgen.generate's synthetic tables --
    kept out of column_kinds() so adding one doesn't change which columns
    an existing seed's synthetic table picks. docgen/fill/pipeline.py
    merges both registries.

    "year_range": a span of years ("2021 - 2024") -- as a table column it
    would just duplicate "date"/"year".
    "checkbox": a form's tick box (docgen/extract/pdf_layout.py turns a
    small square vector rect into a ☐/☒ glyph) -- its checked state is
    form data, so it's re-rolled per filled document like any other slot."""
    return {
        # A plausible period of 1-5 years ending no later than 2025 (fixed,
        # not today's year, so a seed always gives the same document).
        "year_range": (
            "Период" if is_ru else "Period",
            lambda p: _year_range(p),
        ),
        "checkbox": (
            "Отметка" if is_ru else "Checkbox",
            lambda p: p.faker.random_element(elements=(CHECKBOX_UNCHECKED, CHECKBOX_CHECKED)),
        ),
    }
