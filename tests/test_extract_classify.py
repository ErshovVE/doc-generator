from __future__ import annotations

from docgen.extract.classify import classify_text


def test_tax_id_is_recognized():
    slots = classify_text("ИНН 7707083893 указан в договоре")
    kinds = [s.kind for s in slots]
    assert "tax_id" in kinds
    tax_slot = next(s for s in slots if s.kind == "tax_id")
    assert tax_slot.raw_text == "7707083893"


def test_reg_number_is_recognized():
    slots = classify_text("ОГРН 1027700132195 организации")
    kinds = [s.kind for s in slots]
    assert kinds == ["reg_number"]
    assert slots[0].raw_text == "1027700132195"


def test_date_is_recognized_both_formats():
    slots = classify_text("даты: 12.05.2024 и 2024-05-12")
    kinds = [s.kind for s in slots]
    assert kinds == ["date", "date"]


def test_amount_is_recognized():
    slots = classify_text("сумма 1500.00 руб. к оплате")
    assert [s.kind for s in slots] == ["amount"]
    assert "1500.00" in slots[0].raw_text


def test_phone_is_recognized():
    slots = classify_text("тел. +7 495 123-45-67 для связи")
    assert "phone" in [s.kind for s in slots]


def test_iban_is_recognized():
    slots = classify_text("IBAN DE89370400440532013000 указан выше")
    assert [s.kind for s in slots] == ["iban"]


def test_bank_account_is_recognized():
    slots = classify_text("Расчетный счет: 40817810900000012345 в банке")
    assert [s.kind for s in slots] == ["bank_account"]
    assert slots[0].raw_text == "40817810900000012345"


def test_bank_account_does_not_steal_iban_digits():
    # An IBAN's digit run alone can be exactly 20 digits long (as here) --
    # iban is the more specific pattern and must win the whole span, not
    # have bank_account carve the digits back out from under it.
    slots = classify_text("IBAN DE89370400440532013000 указан выше")
    assert [s.kind for s in slots] == ["iban"]


def test_postal_code_is_recognized():
    slots = classify_text("индекс 101000 г. Москва")
    assert "postal_code" in [s.kind for s in slots]


def test_email_is_recognized():
    slots = classify_text("Contact: john.doe@example.com for details")
    assert [s.kind for s in slots] == ["email"]


def test_overlapping_reg_number_does_not_also_match_as_tax_id():
    # 13 digits, OGRN-shaped -- must win the whole span, not split into an
    # overlapping 10/12-digit tax_id match plus leftover digits.
    slots = classify_text("7707083893123")
    assert len(slots) == 1
    assert slots[0].kind == "reg_number"
    assert slots[0].raw_text == "7707083893123"


def test_no_match_returns_empty_list_not_an_exception():
    assert classify_text("Просто текст без полей.") == []


def test_empty_text_returns_empty_list():
    assert classify_text("") == []
