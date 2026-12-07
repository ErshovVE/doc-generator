# Документ → шаблон → итеративное улучшение → генерация

<p align="center">
  <strong>Язык:</strong>
  <a href="../TEMPLATE_PIPELINE.md">English</a> |
  <b>🇷🇺 Русский</b>
</p>

> **Статус (экспериментальный режим):** однократное извлечение (`docgen.extract` → `docgen.fill`)
> работает на чистых PDF с текстовым слоем, но **агентный цикл итеративного улучшения через skill
> (`.coddy/skills/compare-fill/SKILL.md`) пока работает нестабильно** — слабые/бесплатные
> vision-модели часто останавливаются посреди цикла, ошибаются в сдвигах или упираются в лимиты,
> а сложные таблицы и сканы редко сходятся без ручной правки YAML. Подробнее — в [§11](#11-известные-ограничения).

Подробная схема того, как docgen превращает реальный документ (PDF или картинку) в YAML-шаблон,
как этот шаблон итеративно доводится до визуального совпадения с источником и как потом из него
массово генерируются синтетические `.docx`.

> Главная идея проекта: **не писать код под каждый новый документ.** Код docgen — готовый
> инструмент. Под конкретный документ меняется только его `template.yaml`, и меняет его агент
> (модель), глядя на сравнение «источник ↔ результат». Правка кода docgen — это отдельный,
> разработческий цикл (см. [§7](#7-два-цикла-агентный-и-разработческий)).

Содержание:

1. [Общая картина](#1-общая-картина)
2. [Этап A — извлечение шаблона (`docgen.extract`)](#2-этап-a--извлечение-шаблона-docgenextract)
3. [Формат `template.yaml`](#3-формат-templateyaml)
4. [Этап B — заполнение фейковыми данными (`docgen.fill`)](#4-этап-b--заполнение-docgenfill)
5. [Этап C — сборка `.docx` (`docgen.builder`)](#5-этап-c--сборка-docx-docgenbuilder)
6. [Этап D — рендер и сравнение с источником (`compare_to_source`)](#6-этап-d--рендер-и-сравнение-compare_to_source)
7. [Два цикла: агентный и разработческий](#7-два-цикла-агентный-и-разработческий)
8. [Агентный цикл по шагам (Coddy `/compare-fill`)](#8-агентный-цикл-по-шагам)
9. [Этап E — массовая генерация из готового шаблона](#9-этап-e--массовая-генерация)
10. [Файлы в выходной папке](#10-файлы-в-выходной-папке)
11. [Известные ограничения](#11-известные-ограничения)

---

## 1. Общая картина

```mermaid
flowchart TD
    SRC["Источник<br/>form.pdf / scan.jpg"] --> E2

    subgraph EX["A. docgen.extract — один раз"]
        direction TB
        E2{"у страницы PDF есть<br/>нормальный текстовый слой?"}
        E2 -- "да" --> E3["pdfplumber читает сам PDF:<br/>слова + координаты + шрифты,<br/>линии, таблицы → pdf_layout"]
        E2 -- "нет / мусор / это картинка" --> E1["растр страницы (PIL, 200 dpi)"]
        E1 --> E4["vision backend llm_vision<br/>(модель смотрит на картинку)"]
        E3 --> E5[classify: FieldSlot-ы]
        E4 --> E5
        E5 --> E6[геометрия страниц]
    end

    E6 --> T[("template.yaml<br/>+ template.extracted.yaml")]

    T --> FILL["B. docgen.fill<br/>слоты → фейковые значения"]
    FILL --> BUILD["C. docgen.builder<br/>ContentBlock → filled.docx"]
    BUILD --> C1

    subgraph CMP["D. compare_to_source"]
        direction TB
        C1[LibreOffice: docx → filled.pdf] --> C2[растеризация обеих сторон<br/>постранично]
        C2 --> C3[side_by_side / diff PNG]
        C2 --> C4[layout score 0..1]
        C4 --> C5[DIAGNOSIS + рецепты]
        C4 --> C6[BEST: трекинг лучшего шаблона]
    end

    C3 & C5 & C6 --> AG{"агент смотрит<br/>цифры и картинки"}
    AG -. "есть разрыв → правка ОДНОГО места в YAML<br/>(стало хуже → cp template.best.yaml)" .-> T
    AG -- "сходится / дальше нельзя" --> BEST[("template.best.yaml")]

    BEST --> GEN["E. docgen.fill --n-documents N<br/>синтетический корпус .docx"]
```

Три ключевых свойства конвейера:

| Свойство | Где обеспечено |
|---|---|
| Извлечение делается **один раз**, дальше правится YAML | `template_runs.check_can_extract` отказывается перезаписывать отредактированный `template.yaml` без `--reextract` |
| Каждый прогон **измерим** одним числом | `layout_metric.measure_layout_fidelity` → `layout score` |
| Плохая правка **не теряет** лучший результат | `template_runs.track_best` → `template.best.yaml` + строка `BEST:` с готовой командой `cp` для отката |

---

## 2. Этап A — извлечение шаблона (`docgen.extract`)

Точка входа: `docgen/extract/pipeline.py::extract_template` (CLI — `python -m docgen.extract`,
в цикле сравнения — `compare_to_source._extract`).

### 2.1 Маршрутизация страниц

Откуда что берётся:

* **Текстовые блоки** берутся не из картинки. `pdfplumber` читает содержимое самого PDF: слова
  с координатами, шрифтом, кеглем и цветом (`extract_words`), векторные прямоугольники и линии
  (`page.rects`/`page.lines`, из них получаются пропуски `____` и чекбоксы), таблицы (`find_tables`),
  встроенные картинки (`page.images`). Это точные данные, никакого распознавания здесь нет.
* **Растр страницы** (`render.render_pages`, pypdfium2) строится заранее для всех страниц, но нужен
  только vision-бэкенду, если у страницы нет текстового слоя или он мусорный. Кроме того, из
  рендера берутся размеры страницы для `TemplatePage`, а с `--save-renders` PNG сохраняются для
  ручной проверки.
* Для **картинки-источника** (`.jpg/.png`) текстового слоя нет в принципе, поэтому её всегда читает
  только vision-бэкенд.

```mermaid
flowchart TD
    IN{вход} -- ".pdf" --> R["render.render_pages(dpi=200)<br/>размеры страниц → TemplatePage<br/>+ растр страницы (в запасе для vision)"]
    IN -- ".pdf" --> PL["pdfplumber.open(pdf)<br/>объекты самого PDF постранично"]
    IN -- ".jpg/.png" --> SHOT["screenshot → TemplatePage<br/>(размер = пиксели × 72 / dpi)"]
    SHOT --> VB

    PL --> P{"для каждой страницы"}
    R -. "растр этой страницы" .-> VB
    P --> H{"has_text_layer?"}
    H -- нет --> VB["backend.analyze(image)"]
    H -- да --> G{"text_layer_is_garbled?<br/>(cid:N), U+FFFD, private-use,<br/>cp1251-как-Latin-1, OCR по буквам"}
    G -- нет --> NAT["pdf_layout.extract_page_blocks(page)"]
    G -- "да, backend = none" --> WARN["WARNING, извлекаем мусор как есть<br/>(позиции и шрифты всё равно верны)"] --> NAT
    G -- "да, backend = llm_vision" --> VB

    NAT --> GEO["compute_page_geometry(page, blocks)"]
    VB --> GEO
    GEO --> CL["classify_text на каждый text / ячейку<br/>→ block.slots"]
    CL --> DOC["TemplateDocument(source_pdf, pages, blocks, extracted_at)"]
    DOC --> W["write_template → YAML (safe_dump, sort_keys=False)"]
```

Vision-бэкенды (`vision_backends.get_vision_backend`):

| Имя | Состояние |
|---|---|
| `none` | по умолчанию; для страницы без текста возвращает 0 блоков |
| `llm_vision` | реальная работающая интеграция (Anthropic / OpenAI-совместимый / g4f) |
| `dots_ocr`, `paddleocr_vl` | зарегистрированные заглушки, бросают `NotImplementedError` |

### 2.2 Нативное извлечение страницы: `pdf_layout.extract_page_blocks`

Порядок шагов строго такой (каждый шаг — отдельная функция в `docgen/extract/pdf_layout.py`):

```
page (pdfplumber)
 │
 ├─ 1. page.find_tables()                          → bbox всех таблиц
 ├─ 2. extract_words(size, fontname, color)         → все слова со стилем
 ├─ 3. слова внутри таблиц отбрасываются            → body_words
 ├─ 4. _modal_body_size                             → «обычный» кегль страницы
 ├─ 5. _collect_checkbox_words                      → квадратики 5–16pt → псевдослова ☐ / ☒
 ├─ 6. _collect_blank_bars (минус бары в таблицах)  → линии «______» для заполнения
 ├─ 7. _group_words_into_lines(words, blank_bars)   → строки;
 │      └─ _split_line_by_column_gap: рвёт строку по широкому зазору,
 │         КРОМЕ зазора, который закрывает blank-bar (_gap_has_blank_bar)
 ├─ 8. _text_margins                                → левое поле, правый край текста
 ├─ 9. _detect_column_split                         → x колонки (≥3 строк справа + соседи слева)
 │      └─ _split_line_at_column                    → строки, залезающие в правую колонку
 ├─ 10. _line_to_block (на каждую строку)           → TemplateBlock:
 │        шрифт (_normalize_font_name), кегль, bold/italic, цвет,
 │        heading если кегль ≥ 1.3× модального или жирный,
 │        _detect_alignment (left/center/right), _detect_left_indent,
 │        \t + tab_stops_pt перед чекбоксами
 ├─ 11. _merge_same_row_right_aligned_pairs         → «метка … значение справа» = 1 блок + right_tab_stop_pt
 ├─ 12. привязка blank-bar к строке над ним         → trailing_blank_width_pt
 │        (несколько баров в одной строке суммируются;
 │         непривязанный бар → отдельный пустой paragraph с left_indent)
 ├─ 13. таблицы → _table_to_block:
 │        table_rows, table_border_style (none/full/horizontal_only),
 │        table_column_widths_pt, table_row_heights_pt, table_font_size_pt,
 │        table_header_bold, table_border_width_pt
 ├─ 14. картинки page.images → image-блоки (alignment / left_indent, байты НЕ хранятся)
 ├─ 15. сортировка всех блоков по top
 ├─ 16. _assign_side_by_side_columns                → column 0/1 + column_x0_pt
 ├─ 17. _merge_row_fragments                        → фрагменты одной строки → «a\tb\tc» + tab_stops_pt
 ├─ 18. _merge_wrapped_lines                        → переносы абзаца склеиваются обратно
 └─ 19. _assign_space_before                        → space_before_pt и line_pitch_pt:
          точная высота строки и точный зазор между боксами,
          модель LibreOffice: glyph_top = box_top + 0.03·size + 0.8·(line_h − size)
```

Геометрия страницы (`compute_page_geometry`): `orientation` из ширины/высоты, `page_size_name`
(A3/A4/A5/Letter/Legal с допуском), четыре поля по bbox контента (левое — по тексту, а не по
линиям таблицы; правое/нижнее ограничены 15 % страницы; отрицательные обрезаются в 0).

### 2.3 Vision-извлечение: `llm_vision` с самопроверкой

```mermaid
sequenceDiagram
    participant P as pipeline
    participant B as _LLMVisionBackend
    participant M as LLM (LLM_PROVIDER)
    participant R as refine.refine_blocks

    P->>B: analyze(page_image)
    B->>M: tool extract_blocks (принудительно) + картинка
    M-->>B: blocks[] (type, text, table_rows, …)
    B->>M: «транскрибируй весь текст» + картинка
    M-->>B: transcript (сырой OCR)
    B->>R: structured, transcript
    R->>R: similarity(block_text, transcript)
    alt score ≥ 0.90 или max_refine_iterations = 0
        R-->>B: structured как есть
    else расхождение
        R->>M: extract_blocks + correction_hint (diff_summary)
        M-->>R: corrected
        R-->>B: лучший из двух по similarity
    end
    B-->>P: TemplateBlock[] (+ запись в refine_log)
```

Каждый вызов `llm_vision` — реальный платный запрос к модели. `--max-refine-iterations 0`
отключает корректирующий повтор, `--refine-log path.json` сохраняет оценки до/после.

### 2.4 Классификация полей: `classify.classify_text`

Текст блока (и каждой ячейки таблицы) прогоняется через регулярки **в порядке приоритета**;
кто первым занял участок — тот и владеет им, пересекающиеся совпадения отбрасываются.
`\t` — жёсткая граница (ячейки строки не сливаются в одно значение).

```
checkbox → reg_number(ОГРН 13/15) → tax_id(ИНН 10/12) → kpp(9) → passport(4+6)
→ url → ip_address → year_range → date → amount → percent → iban → email
→ postal_code → bank_account(20) → card_number(16) → snils → vin → phone
```

Дата внутри ссылки на закон («законом № 152 от 27.07.2006») заранее исключается — это
не данные формы. Результат — `FieldSlot(start, end, kind, raw_text)`: именно эти участки
при заполнении заменяются фейком, **всё остальное копируется дословно**.

---

## 3. Формат `template.yaml`

```yaml
source_pdf: data/form.pdf
extracted_at: '2026-09-29T10:00:00+00:00'
pages:
  - index: 0
    width_pt: 595.3
    height_pt: 841.9
    dpi: 200
    orientation: portrait          # portrait | landscape
    page_size_name: A4             # A3 | A4 | A5 | Letter | Legal
    margin_top_pt: 56.7
    margin_bottom_pt: 73.8
    margin_left_pt: 85.0
    margin_right_pt: 42.5
blocks:
  - type: heading                  # heading | paragraph | list | table | image
    page_index: 0
    text: 'ЗАЯВЛЕНИЕ'
    bbox: [260.1, 56.7, 335.2, 70.1]   # где блок был в ИСТОЧНИКЕ (ничего не двигает)
    font_name: Times New Roman
    font_size_pt: 14
    bold: true
    alignment: center
    line_pitch_pt: 16.8
  - type: paragraph
    page_index: 0
    text: 'ИНН 7707083893'
    slots:
      - {start: 4, end: 14, kind: tax_id, raw_text: '7707083893'}
    space_before_pt: 12.4          # зазор над блоком — так блок двигается вниз/вверх
    left_indent_pt: 36.0
    trailing_blank_width_pt: 120.0 # линия «______» после текста
  - type: table
    page_index: 0
    table_rows:
      - [{text: '№', is_header: true}, {text: 'Сумма', is_header: true}]
      - [{text: '1'}, {text: '1625,93 руб.', slots: [{start: 0, end: 12, kind: amount, raw_text: '1625,93 руб.'}]}]
    table_column_widths_pt: [40.0, 120.0]
    table_row_heights_pt: [14.2, 14.2]
    table_border_style: full
    table_border_width_pt: 0.5
```

Какие поля на что влияют при сборке:

| Задача | Поле(я) |
|---|---|
| Сдвинуть блок по вертикали | `space_before_pt`, `line_pitch_pt` |
| Сдвинуть по горизонтали | `left_indent_pt`, `alignment`, `tab_stops_pt`, `right_tab_stop_pt` |
| Две колонки рядом | `column` (0/1) + `column_x0_pt` |
| Страница, на которой блок | `page_index` |
| Бумага и поля | `pages[i].orientation`, `page_size_name`, `margin_*_pt` |
| Шрифт | `font_name`, `font_size_pt`, `bold`, `italic`, `color_rgb` |
| Поле для заполнения | `trailing_blank_width_pt` |
| Что заменяется фейком | `slots` (при правке `text` поправить offsets!) |
| Таблица | `table_*` |

Значения по умолчанию в YAML опускаются (`to_dict` пишет только заданное); `load_template`
читает всё через `raw.get(key, default)`, поэтому отсутствующий ключ ≡ значение по умолчанию.

---

## 4. Этап B — заполнение (`docgen.fill`)

`docgen/fill/pipeline.py::fill_template(doc, seed, locale)` → `List[ContentBlock]`.

```mermaid
flowchart LR
    TB[TemplateBlock] --> K{type}
    K -- table --> TC["каждая ячейка:<br/>_substitute_slots"] --> CBt["ContentBlock(table=TableContent<br/>+ ширины/высоты/рамки)"]
    K -- image --> IM{"--local-image-dir?"}
    IM -- да --> LI[случайная локальная картинка]
    IM -- нет --> PH["пустой ImageContent →<br/>серый плейсхолдер размера bbox"]
    K -- "heading / paragraph / list" --> TX["_substitute_slots(text, slots)"] --> CB["ContentBlock + все<br/>извлечённые стили/позиции"]

    subgraph SUB["_substitute_slots (с конца строки к началу)"]
        S1{kind есть в<br/>kinds.py?} -- да --> S2["генератор Faker/Mimesis<br/>(year_range — с исходным разделителем)"]
        S1 -- нет --> S3["_scramble_like: цифра→цифра,<br/>буква→буква той же азбуки и регистра"]
    end
    TX -.-> SUB
    TC -.-> SUB
```

* Реестр генераторов: `docgen/content/kinds.py` (`column_kinds` + `slot_only_kinds`, напр. `checkbox`
  перебрасывает ☐/☒), провайдеры — `Providers(locale, seed)`.
* Один и тот же `seed` → те же фейковые значения, поэтому прогоны в цикле сравнимы.
* Замена идёт справа налево, чтобы offsets ещё не заменённых слотов оставались верными.

---

## 5. Этап C — сборка `.docx` (`docgen.builder`)

```
fill_style_config(                              ← docgen/style.py: НИЗКОвариативный стиль
   base_font = dominant_font(blocks),              (один шрифт/цвет/кегль на весь документ)
   landscape = is_landscape_page(doc),
   page_size = page_size_name(doc),
   margins_cm = page_margins_cm(doc))
        │
StyleSampler(config, seed)                      ← только ФОЛБЭК для не извлечённых осей
        │
build_docx(blocks, sampler, page_geometries(doc))
   ├─ первая секция: геометрия страницы 0
   ├─ для каждого блока:
   │    ├─ page_index вырос?
   │    │     ├─ другая бумага/ориентация → новая секция (_start_page_section)
   │    │     └─ иначе → разрыв страницы перед следующим отрисованным элементом
   │    ├─ column != None → вся подряд идущая группа на этой странице
   │    │     → безрамочная таблица-раскладка (_render_column_group)
   │    └─ _DISPATCH[type]:
   │          text  → _style_run (извлечённое > sampler, по каждой оси отдельно)
   │                  _style_paragraph_format (точные line_pitch / space_before / отступы / табы)
   │                  _add_trailing_blank_run (линия заполнения)
   │          rule  → абзац 1pt с нижней границей на свой x-диапазон
   │          table → _render_table (ширины, min-высоты минус толщина линии, рамки, кегль)
   │          image → картинка или плейсхолдер точного размера
   └─ Document (python-docx) → filled.docx
```

Правило, которому следуют все исправления: значение извлекается один раз в схему → проходит
через `fill_template` → применяется в `builder.py` как override с откатом на `StyleSampler`.
Полностью случайный режим `docgen.generate` этим не затрагивается.

---

## 6. Этап D — рендер и сравнение (`compare_to_source`)

`docgen/samples/compare_to_source.py::compare_fill_to_source`. Для цикла всегда используется
`--renderer libreoffice` (одинаковый растеризатор для обеих сторон).

```mermaid
flowchart TD
    D[filled.docx] --> LO["LibreOffice headless<br/>convert.convert_docx_to_pdf"] --> FP[filled.pdf]
    S[источник] --> RS["rasterize 150 dpi<br/>(картинка — как есть)"]
    FP --> RG[rasterize 150 dpi]

    RS & RG --> PP["_compare_page_by_page<br/>страница N ↔ страница N<br/>(недостающая сторона = белый лист)"]
    PP --> PAGES["pages/original|generated|side_by_side|diff_page_NNN.png"]
    PP --> TOP["original.png, side_by_side.png, diff.png<br/>(= пара --page-index)<br/>generated.png = все страницы стопкой"]
    TOP --> VIEW["side_by_side_view.png, diff_view.png<br/>≤1280px, 256 цветов — для агента"]

    S & FP --> LM["layout_metric<br/>(оба PDF через ТОТ ЖЕ extract_page_blocks)"]
    LM --> LJ[layout_metrics.json + summary]
    LM --> BEST["track_best → BEST: строка<br/>template.best.yaml, best.json"]
    LM --> OV{"сген. страниц ><br/>исходных?"}
    OV -- да --> OVH["overflow_hints:<br/>«lower pages[0].margin_bottom_pt<br/>from 73.8 to about 43.8pt»"]
    S --> CS["classify_source_pages<br/>text / scan_with_text_layer /<br/>image_only / unreadable_text_layer"]
    CS & LM --> DG["diagnose → DIAGNOSIS"]
    RB["removed_block_hints<br/>(только при --template)"] --> DG
    OVH --> DG
    DG --> DJ[diagnostics.json]
    TOP -. "--judge (платно)" .-> JV[judge_verdict.txt]
```

### 6.1 Как считается `layout score`

```
Для каждой исходной страницы:
  блоки обеих сторон → вид: text | blank | table | image
  кандидаты = пары одного вида с расстоянием < 36pt, где
      dx = max по модулю из: сдвиг левого края,
                             сдвиг правого края (если блок right-anchored),
                             сдвиги каждого таб-стопа (разное число стопов → 36pt)
      dy = сдвиг верхнего края
      distance = hypot(dx, dy)
  жадное сопоставление: ближайшие пары первыми, каждый блок — не более одного раза
  pair_score  = 1 − distance / 36
  page_score  = Σ pair_score / max(#src_blocks, #gen_blocks)   ← лишний и пропавший блок стоят одинаково

document_score = mean(page_score) × src_pages / max(src_pages, gen_pages)   ← лишняя страница штрафуется
```

Ширина и текст блока **не сравниваются** — фейковые данные по определению другие.
Страница-скан без пригодного текстового слоя оценивается по картинкам (`image_layout.py`):
сетка 50×70 клеток «есть чернила», F1 с допуском в одну клетку; боком отсканированная страница
сначала поворачивается.

### 6.2 DIAGNOSIS — порядок важности

1. `document:` число страниц не совпадает (сразу за ним — рецепт overflow и предупреждения об удалённых блоках).
2. Исходная страница — скан / нечитаемый текстовый слой (+ совет `--vision-backend llm_vision`).
3. Сгенерированная страница почти пуста (≤1 блок при ≥5 в источнике) или переполнена (>2× и ≥10 лишних).
4. Систематический сдвиг: средний dx/dy ≥ 6pt при ≥3 сопоставленных блоках.
5. Низкий балл (<0.5) без иной причины → смотреть `pages/side_by_side_page_NNN.png`.

### 6.3 Как читать `diff.png`

Обе картинки размываются (Gaussian, 4px) перед вычитанием. Мягкая бесформенная красная дымка
по строкам — это просто другие фейковые слова, норма. **Резкая красная область, у которой
угадывается форма** (блок, контур таблицы, строка) — реальный структурный разрыв.

---

## 7. Два цикла: агентный и разработческий

| | **Агентный цикл** (основной) | **Разработческий цикл** |
|---|---|---|
| Что правится | только `out/<doc>/template.yaml` | код `docgen/` + тесты |
| Кто | Coddy Agent + модель из `.env` | разработчик / Claude Code |
| Инструкция | `.coddy/skills/compare-fill/SKILL.md` | локальный разработческий цикл |
| Запуск | `docker compose run --rm agent run_compare_fill_coddy.sh /app/data/form.pdf` | локально в IDE / CLI |
| Изоляция | сервис `agent`: репо смонтирован **read-only**, писать можно только в `out/` | обычная рабочая копия |
| Код docgen читать? | запрещено — всё нужное есть в выводе прогона | да, это и есть цель |
| Критерий «хуже/лучше» | строка `BEST:` одного документа | `layout score` + регрессия `tests/test_layout_metric.py` и `layout_metric --corpus --baseline` по всем документам |
| Результат | `template.best.yaml` для ЭТОГО документа | исправление, которое улучшает ВСЕ документы |

Когда агент упирается в то, что «не выражается в шаблоне» (у схемы нет нужного поля,
билдер не применяет поле), — это сигнал для разработческого цикла.

---

## 8. Агентный цикл по шагам

```mermaid
stateDiagram-v2
    state "1. Извлечь один раз<br/>compare_to_source --pdf P --out O --renderer libreoffice" as Extract
    state "повторить ОДИН раз<br/>с --vision-backend llm_vision" as ReExtractVision
    state "2. Цифры<br/>layout score, dx/dy, DIAGNOSIS,<br/>layout_metric --details" as Numbers
    state "3. Картинки<br/>read side_by_side_view.png, diff_view.png" as Images
    state "4. Исправить ОДИН разрыв в template.yaml<br/>(рецепт из DIAGNOSIS — первым)" as Edit
    state "пересобрать без переизвлечения<br/>compare_to_source ... --template O/template.yaml" as Rebuild
    state "5. Строка BEST" as Judge
    state "cp template.best.yaml template.yaml<br/>(или отменить правку)" as Revert
    state "6. Итог — балл до и после,<br/>что изменено и почему, что осталось" as Summary

    [*] --> Extract
    Extract --> ReExtractVision: DIAGNOSIS — скан / нечитаемый слой
    ReExtractVision --> Numbers
    Extract --> Numbers
    Numbers --> Images
    Images --> Edit
    Edit --> Rebuild
    Rebuild --> Judge
    Judge --> Numbers: new best / equal
    Judge --> Revert: worse или YAML не загрузился
    Revert --> Edit: другая правка
    Numbers --> Summary: балл не растёт и картинки близки / разрыв не выразить в шаблоне
    Summary --> [*]
```

### 8.1 Приоритет правок

```
1. число страниц  →  2. пропавшие / лишние / не по порядку блоки
→ 3. позиция (поля, отступы, space_before)  →  4. шрифт / кегль / жирность  →  5. тонкая раскладка
```

### 8.2 Типовые правки

| Симптом в выводе | Правка в YAML |
|---|---|
| `page 0: its content overflows onto generated page 1 … lower pages[0].margin_bottom_pt from 73.8 to about 43.8pt` | ровно это: `pages[0].margin_bottom_pt: 43.8` |
| overflow, а поле уже нельзя уменьшить | уменьшить `space_before_pt` блоков страницы суммарно на нужные pt (или завышенные `font_size_pt` / `line_pitch_pt`) |
| `matched blocks are shifted 12pt down` | уменьшить `pages[i].margin_top_pt` или `space_before_pt` первого блока |
| `shifted 18pt to the right` | уменьшить `margin_left_pt` или `left_indent_pt` |
| блок на чужой странице | исправить `page_index` |
| мусорный блок, которого нет в источнике | удалить блок |
| таблица «разъехалась» | `table_column_widths_pt`, `table_font_size_pt` |
| боком отсканированный лист | `pages[i].orientation: landscape` |

### 8.3 Защитные механизмы

* **Нельзя удалять блоки, которые есть в источнике**, чтобы «влезло»: это теряет контент и сдвигает
  всё ниже, хотя балл может и вырасти за счёт сэкономленной страницы. `removed_block_hints`
  сравнивает шаблон с `template.extracted.yaml` по (страница, тип) и пишет в DIAGNOSIS, какие
  блоки пропали; строка `BEST:` в этом случае помечается предупреждением.
* **Переизвлечение запрещено** после правок (`TemplateEditedError`); `--reextract` — не для агента.
* **Один и тот же `--seed`/`--locale`** на всех прогонах, иначе баллы несравнимы.
* **Только `_view.png`**: каждое прочитанное изображение остаётся в истории и оплачивается
  снова на каждом следующем ходе; для другой страницы — перезапуск с `--page-index N`.

---

## 9. Этап E — массовая генерация

Когда шаблон доведён, из него генерируется корпус:

```bash
python -m docgen.fill --template out/compare-fill/template.best.yaml --out out/corpus --n-documents 500 --seed 1 --locale ru_RU
```

```
для i in 0..N-1:
    seed_i = seed + i                        (без --seed — случайно)
    load_template → fill_template(seed_i) → fill_style_config(... из шаблона) → build_docx
    → out/corpus/{i:04d}_{stem}_seed{seed_i}.docx
```

Каждый документ — та же вёрстка, что у источника, но с новыми значениями во всех слотах.
При желании `.docx` → PDF: `python -m docgen.convert --input out/corpus --output out/corpus_pdf` (LibreOffice).

Отдельно от этого конвейера существует **генерация с нуля** (`python -m docgen.generate --config config.yaml`):
контент из Википедии или Faker, намеренно широкая рандомизация стилей, таблиц, секций — для
разнообразного корпуса, без исходного документа (подробно: [RANDOM_GENERATION.md](RANDOM_GENERATION.md)). И **встроенные образцы**
(`python -m docgen.samples --kind letter|bank_statement|receipt|delivery_note|contract|service_act|rental_agreement`) —
шаблоны, собранные в коде (`docgen/samples/templates.py`).

---

## 10. Файлы в выходной папке

```
out/<doc>/
├── template.yaml              шаблон, который правится
├── template.extracted.yaml    ровно то, что записало последнее извлечение (эталон «правок нет»)
├── template.best.yaml         лучший по баллу шаблон
├── best.json                  {"score": …} лучшего прогона
├── filled.docx / filled.pdf   результат сборки и его PDF от LibreOffice
├── layout_metrics.json        балл документа и страниц, dx/dy
├── diagnostics.json           {"hints": [...]} — то же, что DIAGNOSIS
├── original.png  generated.png  side_by_side.png  diff.png
├── side_by_side_view.png  diff_view.png      ← для агента
├── judge_verdict.txt          только с --judge
└── pages/{original,generated,side_by_side,diff}_page_NNN.png
```

---

## 11. Известные ограничения

* Строка с несколькими отдельными пропусками («___» ________ 20__ г.) получает один суммарный
  пропуск, а не каждый на своём месте.
* `find_tables()` не видит таблицы с нестандартными рамками (тонкие/цветные, только заливка) —
  они извлекаются как текст + линии.
* Verdana/Tahoma не имеют метрически совместимой свободной замены (используется DejaVu Sans).
* Текст вне слотов копируется дословно: имя человека регулярки не ловят. Перед тем как делиться
  результатом по реальному документу — проверить `template.yaml` и добавить слоты.
* `postal_code` может съесть целую часть суммы «18225,83»; 9 цифр неоднозначны между КПП и БИК.
* Слабая бесплатная модель может «замолчать» в длинной цепочке «правка → проверка»; держать шаги
  мелкими, всегда заканчивать итоговой сводкой.
