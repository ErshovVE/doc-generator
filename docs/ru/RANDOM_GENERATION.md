# Генерация случайных документов с нуля (`docgen.generate`)

<p align="center">
  <strong>Язык:</strong>
  <a href="../RANDOM_GENERATION.md">English</a> |
  <b>🇷🇺 Русский</b>
</p>

Режим без исходного документа: docgen сам набирает контент (статьи Википедии или Faker/Mimesis),
вставляет синтетические таблицы и картинки и собирает `.docx` с **намеренно широкой
рандомизацией** оформления. Цель — разнообразный корпус для обучения и тестов разбора
документов: разные шрифты, кегли, цвета, выравнивание, ориентация, колонки, колонтитулы, секции.

Этим он противоположен режиму «по реальному документу» ([TEMPLATE_PIPELINE.md](TEMPLATE_PIPELINE.md)):
там задача — повторить вёрстку одного документа, а здесь — чтобы все документы и даже блоки
внутри одного документа отличались.

```bash
python -m docgen.generate --config config.yaml
```

```bash
python -m docgen.generate --config config.yaml --source fake --n-documents 100 --seed 7 --parallel 4 --out out/random
```

Содержание:

1. [Общая схема](#1-общая-схема)
2. [Сборка контента одного документа](#2-сборка-контента-одного-документа)
3. [Источники контента](#3-источники-контента)
4. [Модули таблиц и картинок](#4-модули-таблиц-и-картинок)
5. [Оценка числа страниц](#5-оценка-числа-страниц)
6. [Случайное оформление при сборке `.docx`](#6-случайное-оформление-при-сборке-docx)
7. [Отчёт по корпусу `stats_report.yaml`](#7-отчёт-по-корпусу-stats_reportyaml)
8. [Воспроизводимость и параллельность](#8-воспроизводимость-и-параллельность)
9. [Справочник `config.yaml`](#9-справочник-configyaml)
10. [Ограничения](#10-ограничения)

---

## 1. Общая схема

```mermaid
flowchart TD
    CFG["config.yaml<br/>+ флаги CLI"] --> LC["config.load_config<br/>наложение на дефолты dataclass-ов<br/>+ validate_config"]
    LC --> TASKS["задачи: документ i, seed_i = seed + i<br/>(seed: null → случайно)"]

    TASKS --> W{"--parallel N > 1?"}
    W -- нет --> ONE["по очереди"]
    W -- да --> POOL["multiprocessing.Pool(N)"]
    ONE & POOL --> DOC

    subgraph DOC["_generate_one_document (на каждый документ)"]
        direction TB
        A["assemble_document_blocks<br/>контент + таблицы + картинки<br/>до целевого числа страниц"] --> S["StyleSampler(config.style, seed_i)"]
        S --> B["builder.build_docx(blocks, sampler)<br/>каждое решение об оформлении — случайное"]
        B --> SAVE["{i:04d}_{source}_seed{seed_i}.docx"]
        B --> DS["compute_document_stats<br/>(блоки + журнал решений sampler)"]
    end

    DS --> CS["CorpusStats.merge"]
    CS --> REP["stats_report.yaml<br/>+ снимок config"]
    SAVE --> OUT[("out/…/*.docx")]
```

В консоль для каждого документа печатаются число блоков по типам и оценка страниц. Для первого
документа дополнительно выводится `sampler.summarize()` — сводка всех случайных решений
(шрифты, цвета, поля, колонтитулы и т. д.).

---

## 2. Сборка контента одного документа

`docgen/generate.py::assemble_document_blocks(config, seed)`:

```mermaid
flowchart TD
    START["rng = Random(seed)<br/>target = uniform(pages_range)<br/>max_batches = clamp(3 × target, 12, 300)"] --> LOOP{"батчи не кончились<br/>и оценка ещё не достигла target?"}
    LOOP -- нет --> DONE["вернуть blocks, target"]
    LOOP -- да --> FETCH["_fetch_batch: одна «статья»<br/>(seed батча = seed + batch_index)"]
    FETCH --> EACH{"для каждого блока батча"}
    EACH --> STOP{"оценка ≥ target?"}
    STOP -- да --> LOOP
    STOP -- нет --> IMG{"блок — картинка?"}
    IMG -- "да, images.enabled = false" --> EACH
    IMG -- "да, random ≥ probability_per_page" --> EACH
    IMG -- "нет / оставить" --> ADD["blocks.append(block)"]
    ADD --> CP{"пересекли границу<br/>очередной страницы?"}
    CP -- нет --> EACH
    CP -- да --> T["с вероятностью tables.probability_per_page:<br/>синтетическая таблица"]
    T --> LI["с вероятностью images.probability_per_page<br/>(если заданы local_dirs): локальная картинка"]
    LI --> CP
```

Ключевые детали:

* **Цель по страницам** выбирается один раз на документ: `uniform(pages_range)`, дробное число.
* **Остановка посреди батча.** Один батч может занимать несколько страниц (до 60 блоков), поэтому
  оценка проверяется перед каждым блоком, а не только между батчами.
* **Контрольные точки** — целые оценочные страницы (1, 2, 3, …). На каждой независимо бросаются
  таблица и локальная картинка. Если один блок перешагнул сразу несколько границ, бросок делается
  за каждую.
* **Лимит батчей** растёт с целью (`3 × target`, не меньше 12 и не больше 300). Если контент
  кончился раньше, печатается `WARNING: only reached X of Y targeted pages`.

---

## 3. Источники контента

`content/__init__.get_content_source(name)` → функция, возвращающая `List[ContentBlock]`.

| | `wikipedia` | `fake` |
|---|---|---|
| Модуль | `content/wikipedia.py::fetch_random_article` | `content/fake.py::generate_fake_article` |
| Откуда | случайная статья через Wikimedia REST (`/page/random/summary` → заголовок, затем `/page/html/<title>`) | Faker по каждой локали из `locales` |
| Язык | один на статью: `random.choice(locales)` → `ru`, `en`, … | случайный на каждый блок (смешанные страницы) |
| Блоки | заголовок статьи (h1), h1–h6, абзацы ≥ 20 символов, списки `ul`/`ol`, картинки ≥ 80px (скачиваются) | h1 (`catch_phrase`) + 5 секций: h2, 1–3 абзаца, с вероятностью 0.35 абзац «реквизитов», 0.4 список, 0.5 картинка-плейсхолдер; последний абзац |
| Длина абзаца | реальный абзац обрезается до `paragraph_sentences_range` предложений, более короткие отбрасываются | `nb_sentences` из `paragraph_sentences_range` |
| Пропускается | инфобоксы, навбоксы, сноски, цитаты, оглавление, **таблицы** (их размер не управляется конфигом) | — |
| Сбой | после ретраев (с учётом `Retry-After`) — откат на `fake` для этого батча, одно предупреждение на процесс | — |

У каждого блока выставляется `ContentBlock.language`, по нему строится разбивка статистики по языкам.

---

## 4. Модули таблиц и картинок

**Таблицы** (`content/synthetic_table.py::generate_synthetic_table`) не зависят от источника контента:

```
локаль таблицы  = random.choice(locales)
n_cols          = randint(cols_range);  n_rows = randint(rows_range)
колонки         = случайная выборка «видов» из content/kinds.py::column_kinds
                  (Name, Company, Date, Amount, City, Address, Phone, IBAN, ИНН, ОГРН, КПП,
                   СНИЛС, VIN, Card Number, Passport, …)
строка 0        = заголовки видов (is_header)
строки 1..n     = значения генераторов Faker/Mimesis
```

Те же генераторы используются при заполнении слотов в `docgen.fill`: «дата» или «ИНН» выглядят
одинаково в обоих режимах. Смысл модуля — насытить страницы цифровыми реквизитами, которых нет
в обычной прозе.

**Картинки** приходят двумя путями:

1. **От источника контента** (Википедия или плейсхолдер Faker). Каждая такая картинка
   сохраняется с вероятностью `images.probability_per_page`; при `enabled: false` выкидываются все.
2. **Из `images.local_dirs`**. Папки сканируются рекурсивно, картинка вставляется на контрольных
   точках страниц с той же вероятностью, в дополнение к картинкам источника.

При сборке билдер ещё раз бросает `style.image.insertion_probability` и выбирает ширину
(`width_cm_range`) и выравнивание (`alignment_weights`).

---

## 5. Оценка числа страниц

`docgen/estimate.py::estimate_pages` — грубая эвристика без рендера:

```
pages = слов в абзацах и заголовках / 500
      + строк таблиц / 25
      + картинок × 0.15
      + заголовков × 0.05
```

Константы рассчитаны на кегль 9–13pt, интервал 1.0–1.5 и поля по умолчанию. Реальное число
страниц после рендера может заметно отличаться: ландшафт, две колонки и крупный кегль его сдвигают.
Точное число даёт только конвертация: `python -m docgen.convert` и подсчёт страниц PDF.

---

## 6. Случайное оформление при сборке `.docx`

`StyleSampler` — один сидированный RNG на документ. Каждое решение записывается в журнал
(`sampler.log`), из журнала строятся `summarize()` и статистика. Билдер тот же, что и в режиме по
документу (`builder.build_docx`), но у блоков нет извлечённых стилей, поэтому **все** оси берутся
из сэмплера.

```
build_docx
├─ секция 1: _configure_section_page
│    ├─ page_size          ← page_size_weights            (A4 / Letter)
│    ├─ orientation        ← landscape_probability
│    ├─ 4 поля             ← margin_cm_range (каждое отдельно; margin_*_cm_range, если заданы)
│    ├─ рамка страницы     ← page_border_probability (+ стиль/толщина/цвет из table.border_*)
│    └─ колонки            ← column_count_weights         (1 / 2 / 3)
├─ колонтитулы: _configure_header_footer
│    ├─ header             ← header_probability → title | title_and_date | date
│    └─ footer             ← footer_probability → page_number | page_of_total | page_and_date (поля PAGE/NUMPAGES)
│       дата: при заданном seed детерминирована (2015–2024), без seed — сегодняшняя
├─ оглавление             ← toc_probability, только если ≥ 2 заголовков уровня ≤ 3;
│                            статический список с оценочными номерами страниц + разрыв страницы
└─ для каждого блока
     ├─ heading level 1 (кроме первого):
     │     new_section_before_heading1_probability → новая секция с НОВОЙ геометрией и колонтитулами
     │     иначе page_break_before_heading1_probability → разрыв страницы
     ├─ heading   : named_heading_style_probability → стиль Word «Heading N» (даёт уровень в структуре
     │              документа, внешний вид всё равно задаётся прямым форматированием) или без стиля;
     │              шрифт heading_font_choices / font_choices,
     │              кегль heading_font_size_pt_range, уменьшается на 2pt за уровень
     ├─ paragraph : шрифт, кегль body_font_size_pt_range, цвет (палитра или полностью случайный),
     │              bold/italic/underline, alignment_weights, first_line_indent,
     │              space_before/after, line_spacing, редкая рамка абзаца — всё независимо ДЛЯ КАЖДОГО абзаца
     ├─ list      : маркированный или нумерованный (решает источник), стиль run как у абзаца
     ├─ table     : named_style_probability → стиль Word из style_names,
     │              иначе ручные рамки (border_probability, style/width/color),
     │              заливка ячеек и шапки, отступы ячеек, выравнивание, header_row_bold
     └─ image     : insertion_probability, width_cm_range, alignment_weights
```

---

## 7. Отчёт по корпусу `stats_report.yaml`

Пишется в `<output_dir>/stats_report.yaml` (или по `--stats-report`). Нужен, чтобы **до обучения**
проверить, что корпус сбалансирован, а не, например, на 90 % из Arial или с десятикратным
перекосом по языкам.

| Раздел | Содержимое |
|---|---|
| `config` | дословный снимок YAML-конфига, по которому собран корпус |
| `summary` | документы, оценочные страницы (total/mean/min/max), таблицы, строки таблиц, картинки, слова, символы, отдельные числа |
| `by_language` | то же в разбивке по `ContentBlock.language` |
| `by_font`, `by_font_size_pt` | сколько run-ов каким шрифтом и кеглем |
| `text_style` | bold / italic / underline от общего числа run-ов |
| `layout` | документы с header/footer/рамкой/оглавлением, секции на документ, разрывы перед h1, колонки, ориентация по секциям **и** по оценочным страницам, размер бумаги, стиль таблиц (named/manual) |

Статистика считается в воркере (`compute_document_stats`), а в родительский процесс уходит
только маленький `DocumentStats`, без картинок.

---

## 8. Воспроизводимость и параллельность

* `generation.seed` (или `--seed`) задаёт `seed_i = seed + i` для документа `i`. От него зависят
  структура (цель по страницам, таблицы, картинки), значения Faker/Mimesis, все решения
  `StyleSampler` и дата в колонтитулах. С `fake` одинаковый seed даёт одинаковые документы.
* **С `wikipedia` полной воспроизводимости нет:** какую статью вернёт `/random`, решает сервер.
  Для воспроизводимого корпуса нужен локальный кэш статей (сейчас не реализован).
* `seed: null` — каждый запуск полностью случайный.
* `--parallel N` запускает `multiprocessing.Pool`. Воркер — функция уровня модуля, поэтому работает
  и на Windows (spawn). У каждого документа свой `StyleSampler`, RNG между документами не общий.

---

## 9. Справочник `config.yaml`

Ключи накладываются на значения по умолчанию из dataclass-ов (`docgen/config.py`, `docgen/style.py`).
Если ключ не указан, берётся значение по умолчанию; **неизвестный ключ — ошибка**. После загрузки
`validate_config` проверяет:
- `*probability*` лежит в диапазоне 0..1;
- `*_range` — пара `[min, max]` из неотрицательных чисел, `min ≤ max` (или `null` там, где поле
  необязательное);
- `*_weights` — непустой словарь с неотрицательными весами и ненулевой суммой.

### `generation`

| Ключ | По умолчанию | Смысл |
|---|---|---|
| `n_documents` | 10 | сколько документов (`--n-documents`) |
| `pages_range` | [1, 10] | целевые страницы на документ (по оценке) |
| `content_source` | wikipedia | `wikipedia` \| `fake` (`--source`) |
| `locales` | [ru_RU, en_US] | языки: для `fake` на каждый блок, для `wikipedia` на статью, для таблиц на таблицу |
| `output_dir` | out | куда писать (`--out`) |
| `seed` | null | база сидов (`--seed`) |
| `paragraph_sentences_range` | [3, 7] | предложений в абзаце |

### `modules`

| Ключ | По умолчанию | Смысл |
|---|---|---|
| `tables.enabled` | true | вставлять синтетические таблицы |
| `tables.probability_per_page` | 0.35 | шанс таблицы на каждой оценочной границе страницы |
| `tables.rows_range` / `cols_range` | [3, 12] / [2, 5] | размер таблицы (строки без шапки) |
| `images.enabled` | true | false — выкинуть все картинки |
| `images.probability_per_page` | 0.25 | шанс сохранить картинку источника и шанс вставить локальную на границе страницы |
| `images.local_dirs` | [] | папки с картинками (рекурсивно) |

### `style.paragraph`

| Ключ | Смысл |
|---|---|
| `font_choices`, `heading_font_choices` | шрифты текста и заголовков (заголовки по умолчанию из `font_choices`) |
| `body_font_size_pt_range`, `heading_font_size_pt_range`, `font_size_step_pt` | кегли и шаг выборки (по умолчанию `1.0` pt) |
| `color_palette`, `random_color_probability` | цвета текста; шанс полностью случайного RGB |
| `bold_probability`, `italic_probability`, `underline_probability` | начертание на run |
| `alignment_weights` | LEFT / JUSTIFY / CENTER |
| `first_line_indent_cm_range`, `space_before_pt_range`, `space_after_pt_range`, `line_spacing_range` | абзацные отступы и интервалы |
| `border_probability` | рамка вокруг абзаца |
| `named_heading_style_probability` | шанс назначить заголовку стиль «Heading N» (нет в `config.yaml`, задаётся при необходимости) |

### `style.table`

| Ключ | Смысл |
|---|---|
| `named_style_probability`, `style_names` | шанс взять встроенный стиль таблицы Word и список стилей |
| `border_probability`, `border_style_choices`, `border_width_pt_range`, `border_color_palette`, `random_border_color_probability` | ручные рамки (если стиль не именованный) |
| `cell_shading_probability`, `cell_shading_palette`, `header_row_shading_probability`, `header_row_bold` | заливка и шапка |
| `cell_padding_cm_range`, `cell_alignment_weights` | внутренние отступы и выравнивание ячеек |

### `style.page`

| Ключ | Смысл |
|---|---|
| `landscape_probability`, `page_size_weights` | ориентация и бумага (на секцию) |
| `margin_cm_range` | поля; `margin_{top,bottom,left,right}_cm_range` (не заданы) переопределяют отдельную сторону |
| `header_probability`, `header_content_weights` | верхний колонтитул |
| `footer_probability`, `footer_content_weights` | нижний колонтитул |
| `page_border_probability`, `column_count_weights` | рамка страницы и колонки |
| `toc_probability` | оглавление |
| `new_section_before_heading1_probability`, `page_break_before_heading1_probability` | новая секция или разрыв перед каждым h1, кроме первого |

### `style.image`

| Ключ | Смысл |
|---|---|
| `insertion_probability` | вставлять ли картинку при сборке |
| `width_cm_range`, `alignment_weights` | ширина и выравнивание |

---

## 10. Ограничения

* Число страниц — эвристическая оценка, не результат рендера.
* С источником `wikipedia` нужна сеть, и какую статью вернёт `/random`, не воспроизводится.
  Таблицы из статей не берутся.
* Оглавление статическое, номера страниц в нём оценочные.
* Фон, штампы, подписи, сканированный вид, поворот страниц этот режим не генерирует — только
  «чистый» `.docx`. Растрирование и искажения делаются отдельным шагом (`docgen.convert` → PDF и дальше).
