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


def test_card_number_is_recognized_grouped():
    slots = classify_text("номер карты 4276 1234 5678 9012 указан на обороте")
    assert [s.kind for s in slots] == ["card_number"]
    assert slots[0].raw_text == "4276 1234 5678 9012"


def test_card_number_is_recognized_ungrouped():
    slots = classify_text("карта 4276123456789012")
    assert [s.kind for s in slots] == ["card_number"]


def test_card_number_does_not_steal_phone_digits():
    # phone's pattern is a broad catch-all for any long digit run --
    # card_number must win a 16-digit card number's whole span, not leave
    # it to be mislabeled as a phone number.
    slots = classify_text("тел. +7 495 123-45-67 для связи")
    assert [s.kind for s in slots] == ["phone"]


def test_passport_is_recognized():
    slots = classify_text("Паспорт: 4510 123456 выдан отделом УФМС")
    assert [s.kind for s in slots] == ["passport"]
    assert slots[0].raw_text == "4510 123456"


def test_passport_does_not_get_stolen_by_postal_code():
    # Without passport listed before postal_code, postal_code's bare
    # 6-digit pattern would claim just the number half ("123456"),
    # leaving the 4-digit series unclassified.
    slots = classify_text("Паспорт: 4510 123456 выдан отделом УФМС")
    assert slots[0].kind == "passport"
    assert "postal_code" not in [s.kind for s in slots]


def test_snils_is_recognized():
    slots = classify_text("СНИЛС 123-456-789 00 указан в анкете")
    assert [s.kind for s in slots] == ["snils"]
    assert slots[0].raw_text == "123-456-789 00"


def test_kpp_is_recognized():
    slots = classify_text("КПП 770701001 организации")
    assert [s.kind for s in slots] == ["kpp"]
    assert slots[0].raw_text == "770701001"


def test_vin_is_recognized():
    slots = classify_text("VIN: XTA210990Y1234567")
    assert [s.kind for s in slots] == ["vin"]


def test_url_is_recognized():
    slots = classify_text("см. сайт https://example.com/page для деталей")
    assert [s.kind for s in slots] == ["url"]
    assert slots[0].raw_text == "https://example.com/page"


def test_url_wins_over_embedded_ip_address():
    slots = classify_text("см. http://192.168.1.1/page для деталей")
    assert [s.kind for s in slots] == ["url"]


def test_ip_address_is_recognized():
    slots = classify_text("IP-адрес сервера: 192.168.1.1, порт 8080")
    assert "ip_address" in [s.kind for s in slots]
    ip_slot = next(s for s in slots if s.kind == "ip_address")
    assert ip_slot.raw_text == "192.168.1.1"


def test_percent_is_recognized():
    slots = classify_text("скидка 15% от суммы")
    assert [s.kind for s in slots] == ["percent"]
    assert slots[0].raw_text == "15%"


def test_percent_with_decimal_is_recognized():
    slots = classify_text("ставка 15.5% годовых")
    assert [s.kind for s in slots] == ["percent"]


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


def test_law_citation_date_is_not_classified():
    # "Федеральным законом № 152 от 27.07.2006 г." names a specific,
    # already-enacted law -- its date must stay static text, not become a
    # randomizable "date" slot (which would make a filled document cite a
    # law dated some other day).
    slots = classify_text(
        'в соответствии с Федеральным законом № 152 от 27.07.2006 г. «О персональных данных»'
    )
    assert slots == []


def test_date_after_citation_is_still_classified():
    # Only the citation's own date is excluded -- an unrelated date
    # elsewhere in the same text must still be classified normally.
    slots = classify_text('Федеральным законом № 152 от 27.07.2006 г., дата обращения 12.05.2024')
    assert [s.kind for s in slots] == ["date"]
    assert slots[0].raw_text == "12.05.2024"


def test_document_own_reference_date_is_still_classified():
    # "№ <N> от <date>" alone (no "закон*" stem before it) is NOT a law
    # citation -- it's exactly how a real document's own reference number
    # reads ("Счет-фактура №972 от 31.07.2024", "Товарная накладная № 48 от
    # 23.03.2020" -- see templates/schet_faktura.yaml and
    # templates/torg12_v1.yaml, which rely on this date staying a variable
    # "date" slot so every generated document gets its own invoice date).
    # The law-citation exclusion must not be so broad it freezes these too.
    slots = classify_text("Счет-фактура №972 от 31.07.2024")
    assert [s.kind for s in slots] == ["date"]
    assert slots[0].raw_text == "31.07.2024"


def test_no_match_returns_empty_list_not_an_exception():
    assert classify_text("Просто текст без полей.") == []


def test_empty_text_returns_empty_list():
    assert classify_text("") == []


def test_tab_is_a_hard_boundary_between_slots():
    from docgen.extract.classify import classify_text

    text = "Хлеб пшеничный 2\t1625.93 ₽ .\t762.74 ₽ ."
    slots = classify_text(text)
    assert [(s.kind, s.raw_text) for s in slots] == [("amount", "1625.93 ₽"), ("amount", "762.74 ₽")]
    assert all(text[s.start:s.end] == s.raw_text for s in slots)
    assert all("\t" not in s.raw_text for s in slots)
