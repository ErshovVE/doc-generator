"""
Ready-made TemplateBlock sets for common Russian business documents --
letters, bank statements, receipts, delivery notes, contracts, service
acts, rental agreements. Exists so docgen.fill can be exercised/demoed
without needing a real extracted PDF: every FieldSlot below is produced by
running the real classify_text() classifier over hand-written prose, the
same as a real docgen.extract run would, so `python -m docgen.samples`
exercises the exact same fill path a real template does.

    from docgen.samples.templates import SAMPLE_KINDS, build_sample_blocks
    blocks = build_sample_blocks("letter")

Add a new document type by writing one more `_build_*` function below and
registering it in SAMPLE_KINDS -- nothing else needs to change.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..extract.classify import classify_text
from ..extract.schema import TableBorderStyle, TemplateBlock, TemplateTableCell


def _block(
    type_: str,
    text: Optional[str] = None,
    level: int = 1,
    table_rows: Optional[List[List[TemplateTableCell]]] = None,
    table_border_style: Optional[TableBorderStyle] = None,
    image_alt: Optional[str] = None,
) -> TemplateBlock:
    slots = classify_text(text) if text else []
    return TemplateBlock(
        type=type_, page_index=0, text=text, level=level, slots=slots,
        table_rows=table_rows, table_border_style=table_border_style, image_alt=image_alt,
    )


def _cell(text: str, header: bool = False) -> TemplateTableCell:
    return TemplateTableCell(text=text, is_header=header, slots=[] if header else classify_text(text))


def _build_letter() -> List[TemplateBlock]:
    return [
        # Letterhead logo -- only actually renders a picture when
        # docgen.fill is given a local image directory (see
        # DEFAULT_LOGO_DIR below and __main__.py's --local-image-dir
        # default); without one, this block is a safe no-op image
        # (docgen/builder.py::_add_image_block skips an ImageContent
        # with no data), same as any other extracted-but-byte-less image.
        _block("image", image_alt="Логотип компании"),
        _block("heading", "Уведомление об оплате", 1),
        _block("paragraph", "г. Москва, 15.03.2024"),
        _block("paragraph", "Уважаемый Иван Петров,"),
        _block("paragraph",
               "Настоящим уведомляем Вас о необходимости произвести оплату по договору "
               "№ 1027700132195 от 12.05.2024. Сумма к оплате составляет 15400.00 руб."),
        _block("paragraph",
               "Реквизиты организации: ИНН 7707083893, телефон +7 495 123-45-67, "
               "электронная почта billing@example.com, индекс 101000."),
        _block("paragraph", "Просим произвести оплату не позднее 30.05.2024."),
        _block("paragraph", "С уважением, Анна Смирнова"),
    ]


def _build_bank_statement() -> List[TemplateBlock]:
    return [
        _block("heading", "Выписка по счету № 40702810900000012345", 1),
        _block("paragraph", "Период: с 01.03.2024 по 31.03.2024"),
        _block("paragraph", "Владелец счета: ООО «Ромашка», ИНН 7707083893, ОГРН 1027700132195"),
        _block("table", table_rows=[
            [_cell("Дата", header=True), _cell("Операция", header=True), _cell("Сумма", header=True), _cell("Остаток", header=True)],
            [_cell("05.03.2024"), _cell("Поступление от ООО «Вектор»"), _cell("120000.00 руб."), _cell("374300.00 руб.")],
            [_cell("12.03.2024"), _cell("Оплата поставщику"), _cell("45600.00 руб."), _cell("328700.00 руб.")],
            [_cell("20.03.2024"), _cell("Комиссия банка"), _cell("300.00 руб."), _cell("328400.00 руб.")],
            [_cell("28.03.2024"), _cell("Списание по договору № 1027700132195"), _cell("74100.00 руб."), _cell("254300.00 руб.")],
        ], table_border_style="full"),
        _block("paragraph", "Остаток на конец периода: 254300.00 руб."),
    ]


def _build_receipt() -> List[TemplateBlock]:
    return [
        _block("heading", "Кассовый чек", 1),
        _block("paragraph", "ООО «Продукты Плюс», ИНН 7707083893"),
        _block("paragraph", "Дата: 15.03.2024, время 12:34"),
        _block("table", table_rows=[
            [_cell("Наименование", header=True), _cell("Кол-во", header=True), _cell("Цена", header=True), _cell("Сумма", header=True)],
            [_cell("Хлеб пшеничный"), _cell("2"), _cell("45.00 руб."), _cell("90.00 руб.")],
            [_cell("Молоко 1л"), _cell("1"), _cell("89.00 руб."), _cell("89.00 руб.")],
            [_cell("Яблоки, кг"), _cell("1.5"), _cell("120.00 руб."), _cell("180.00 руб.")],
        ], table_border_style="none"),
        _block("paragraph", "Итого: 359.00 руб."),
        _block("paragraph", "Способ оплаты: карта, тел. +7 495 123-45-67"),
    ]


def _build_delivery_note() -> List[TemplateBlock]:
    return [
        _block("heading", "Товарная накладная № 458 от 20.03.2024", 1),
        _block("paragraph", "Поставщик: ООО «Стройматериалы», ИНН 7707083893, ОГРН 1027700132195"),
        _block("paragraph", "Покупатель: ООО «СтройГрад», индекс 101000"),
        _block("table", table_rows=[
            [_cell("№", header=True), _cell("Наименование", header=True), _cell("Ед.изм", header=True),
             _cell("Кол-во", header=True), _cell("Цена", header=True), _cell("Сумма", header=True)],
            [_cell("1"), _cell("Цемент М500, мешок"), _cell("шт"), _cell("50"), _cell("450.00 руб."), _cell("22500.00 руб.")],
            [_cell("2"), _cell("Кирпич керамический"), _cell("шт"), _cell("2000"), _cell("18.00 руб."), _cell("36000.00 руб.")],
            [_cell("3"), _cell("Арматура 12мм"), _cell("м"), _cell("300"), _cell("65.00 руб."), _cell("19500.00 руб.")],
        ], table_border_style="horizontal_only"),
        _block("paragraph", "Итого к оплате: 78000.00 руб., в т.ч. НДС 20% — 13000.00 руб."),
        _block("paragraph", "Отпуск разрешил: Петров П.П.  Груз принял: Сидоров С.С., дата 20.03.2024"),
    ]


def _build_contract() -> List[TemplateBlock]:
    return [
        _block("heading", "Договор оказания услуг № 12/2024", 1),
        _block("paragraph", "г. Москва, 01.04.2024"),
        _block("paragraph",
               "ООО «Альфа», именуемое в дальнейшем «Исполнитель», ИНН 7707083893, ОГРН 1027700132195, "
               "в лице генерального директора Иванова И.И., действующего на основании Устава, с одной стороны, "
               "и ООО «Бета», именуемое в дальнейшем «Заказчик», с другой стороны, заключили настоящий договор "
               "о нижеследующем:"),
        _block("heading", "1. Предмет договора", 2),
        _block("paragraph",
               "Исполнитель обязуется оказать услуги по договору, а Заказчик — принять и оплатить их "
               "в порядке, предусмотренном настоящим договором."),
        _block("heading", "2. Стоимость услуг и порядок расчетов", 2),
        _block("paragraph",
               "Общая стоимость услуг по договору составляет 350000.00 руб. Оплата производится "
               "в течение 10 рабочих дней с даты подписания акта."),
        _block("heading", "3. Реквизиты сторон", 2),
        _block("table", table_rows=[
            [_cell("Исполнитель", header=True), _cell("Заказчик", header=True)],
            [_cell("ООО «Альфа», ИНН 7707083893, ОГРН 1027700132195"), _cell("ООО «Бета», ИНН 7707083893, ОГРН 1027700132195")],
            [_cell("тел. +7 495 123-45-67"), _cell("тел. +7 495 765-43-21")],
            [_cell("email: alpha@example.com"), _cell("email: beta@example.com")],
        ], table_border_style="full"),
    ]


def _build_service_act() -> List[TemplateBlock]:
    return [
        _block("heading", "Акт № 45 об оказании услуг от 30.04.2024", 1),
        _block("paragraph", "Исполнитель: ООО «Альфа», ИНН 7707083893. Заказчик: ООО «Бета», ИНН 7707083893."),
        _block("paragraph", "Настоящий акт составлен о том, что Исполнитель оказал, а Заказчик принял следующие услуги:"),
        _block("table", table_rows=[
            [_cell("№", header=True), _cell("Наименование услуги", header=True), _cell("Кол-во", header=True),
             _cell("Цена", header=True), _cell("Сумма", header=True)],
            [_cell("1"), _cell("Консультационные услуги"), _cell("10 ч"), _cell("3000.00 руб."), _cell("30000.00 руб.")],
            [_cell("2"), _cell("Техническая поддержка"), _cell("1 мес"), _cell("15000.00 руб."), _cell("15000.00 руб.")],
        ], table_border_style="none"),
        _block("paragraph", "Итого оказано услуг на сумму 45000.00 руб., в т.ч. НДС 20% — 7500.00 руб."),
        _block("paragraph",
               "Услуги оказаны в полном объеме и в срок. Заказчик претензий по объему, качеству "
               "и срокам оказания услуг не имеет."),
        _block("paragraph", "Исполнитель: _________________  Заказчик: _________________"),
    ]


def _build_rental_agreement() -> List[TemplateBlock]:
    return [
        _block("heading", "Договор аренды жилого помещения № 7/2024", 1),
        _block("paragraph", "г. Москва, 10.06.2024"),
        _block("paragraph",
               "Иванов Иван Иванович, именуемый в дальнейшем «Арендодатель», с одной стороны, и "
               "Петрова Мария Сергеевна, именуемая в дальнейшем «Арендатор», с другой стороны, "
               "заключили настоящий договор о нижеследующем:"),
        _block("heading", "1. Предмет договора", 2),
        _block("paragraph",
               "Арендодатель предоставляет, а Арендатор принимает во временное пользование жилое "
               "помещение общей площадью 45 кв.м, расположенное по адресу: г. Москва, ул. Ленина, д. 10, кв. 5."),
        _block("heading", "2. Порядок расчетов", 2),
        _block("paragraph",
               "Арендная плата составляет 45000.00 руб. в месяц и вносится не позднее 05 числа "
               "каждого месяца на расчетный счет Арендодателя. Сумма обеспечительного платежа — 45000.00 руб."),
        _block("heading", "3. Реквизиты и подписи сторон", 2),
        _block("table", table_rows=[
            [_cell("Арендодатель", header=True), _cell("Арендатор", header=True)],
            [_cell("ФИО: Иванов Иван Иванович"), _cell("ФИО: Петрова Мария Сергеевна")],
            [_cell("Паспорт: 4510 123456"), _cell("Паспорт: 4511 654321")],
            [_cell("Адрес: г. Москва, ул. Ленина, д. 10, кв. 5"), _cell("Адрес: г. Москва, ул. Садовая, д. 22, кв. 8")],
            [_cell("Телефон: +7 495 123-45-67"), _cell("Телефон: +7 495 765-43-21")],
            [_cell("Расчетный счет: 40817810900000012345"), _cell("Расчетный счет: 40817810900000067890")],
            [_cell("ИНН: 770708389312"), _cell("ИНН: 770512345612")],
            [_cell("Email: ivanov@example.com"), _cell("Email: petrova@example.com")],
            [_cell("Подпись: _______________"), _cell("Подпись: _______________")],
        ], table_border_style="horizontal_only"),
    ]


# Registry -- CLI/--kind choices and test discovery both walk this dict, so
# adding a new document type here is the only step needed to expose it.
SAMPLE_KINDS: Dict[str, Callable[[], List[TemplateBlock]]] = {
    "letter": _build_letter,
    "bank_statement": _build_bank_statement,
    "receipt": _build_receipt,
    "delivery_note": _build_delivery_note,
    "contract": _build_contract,
    "service_act": _build_service_act,
    "rental_agreement": _build_rental_agreement,
}


def build_sample_blocks(kind: str) -> List[TemplateBlock]:
    try:
        builder = SAMPLE_KINDS[kind]
    except KeyError:
        raise ValueError(f"unknown sample kind {kind!r}; choices: {sorted(SAMPLE_KINDS)}") from None
    return builder()


# Bundled placeholder logo (docgen/samples/assets/logo.png), used as the
# default --local-image-dir in docgen/samples/__main__.py so `letter`'s
# image block renders an actual picture with zero setup -- point at your
# own directory instead to see real images in the generated letterhead.
DEFAULT_LOGO_DIR = str(Path(__file__).parent / "assets")
