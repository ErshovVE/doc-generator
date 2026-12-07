# docgen — генератор синтетических документов

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/python-3.12-blue">
  <img alt="LibreOffice" src="https://img.shields.io/badge/renderer-LibreOffice-18A303">
  <img alt="Docker" src="https://img.shields.io/badge/deploy-Docker%20Compose-2496ED">
  <a href="../../LICENSE"><img alt="License" src="https://img.shields.io/badge/license-Apache%202.0-blue.svg"></a>
</p>

<p align="center">
  <strong>Язык:</strong>
  <a href="../../README.md">English</a> |
  <b>🇷🇺 Русский</b>
</p>

`docgen` генерирует синтетические `.docx`-документы и сбалансированные датасеты строк для обучения
и оценки моделей разбора документов и распознавания текста (OCR).

## Режимы работы

В `docgen` есть **три отдельных режима** с разными задачами и степенью готовности:

| Режим | Точка входа | Статус | API-ключи? | Вход → Выход | Документация |
|---|---|---|---|---|---|
| **1. Балансировщик датасета строк для OCR** | `docgen.balance` | **Готов** | Нет | `config.yaml` (+ опционально готовый `dataset.tsv` / docx / PDF) → `dataset.tsv` + кропы WebP без потерь + `balance_report.html` | [BALANCER.md](BALANCER.md) |
| **2. Случайные документы с нуля** | `docgen.generate` | **Готов** | Нет (`--source fake`) | `config.yaml` (Википедия / Faker) → разнообразный корпус `.docx` + `stats_report.yaml` | [RANDOM_GENERATION.md](RANDOM_GENERATION.md) |
| **3. Генерация по шаблону и итеративное улучшение через skill** | `docgen.extract` → `docgen.fill` / `docgen.samples` / Coddy `/compare-fill` | **Экспериментальный** (протестирован на 7 встроенных шаблонах; агентный цикл через skill пока нестабилен) | Опционально (нужны для сканов и агента) | Встроенный шаблон или PDF/скан → `template.yaml` → N `.docx` той же вёрстки с фейковыми данными в слотах | [TEMPLATE_PIPELINE.md](TEMPLATE_PIPELINE.md) |

### Режим 1 — Балансировщик датасета строк для OCR (`docgen.balance`) — *готов*

Строит датасет кропов строк (`path\ttext` или `path\ttext\tw\th` для `MultiScaleDataSet` в PaddleOCR),
выровненный по заданным целям: **40 свободных шрифтов**, кегли `8–24 pt`, начертания
(`regular/italic/bold/bold_italic`), длины строк `1–250`, языки (`ru/en/none`), числа, знаки
препинания и полное покрытие алфавита модели. Умеет дополнять существующий датасет/PDF, генерируя
только дефицит, и накладывать порчу печати/скана на страницу через `ocr_markup` (`Augraphy`).

### Режим 2 — Случайные документы с нуля (`docgen.generate`) — *готов*

Собирает корпус `.docx` с **намеренно широкой рандомизацией оформления** (шрифты, кегли, цвета,
поля, книжная/альбомная ориентация, колонки, колонтитулы, оглавление, синтетические таблицы с
реквизитами Faker/Mimesis, картинки). Нужен для разнообразных корпусов разбора документов; пишет
`stats_report.yaml` для проверки баланса до обучения.

### Режим 3 — Генерация по шаблону и итеративное улучшение через skill (`docgen.extract` / `docgen.fill` / `docgen.samples` / `/compare-fill`) — *экспериментальный*

Генерирует структурированные `.docx` по шаблону с подстановкой фейковых значений в слоты.
Сейчас режим экспериментальный и протестирован на **7 встроенных синтетических шаблонах**
(`docgen.samples`: `letter`, `bank_statement`, `receipt`, `delivery_note`, `contract`,
`service_act`, `rental_agreement`) и небольшом наборе реальных PDF:

- **Встроенные шаблоны (`docgen.samples`, без PDF и API-ключей):** проверяет и демонстрирует путь
  `fill → build` на 7 шаблонах деловых документов из кода; поддерживает `--preview` (PNG) и
  `--local-image-dir` (логотипы/картинки).
- **Однократное клонирование реального PDF (`docgen.extract` → `docgen.fill` → `compare_to_source`):**
  извлекает геометрию страниц, блоки текста, таблицы, пропуски (`____`) и слоты полей в
  `template.yaml`, после чего генерирует N документов с фейковыми значениями в слотах. Неплохо
  работает на чистых PDF с текстовым слоем; сложные таблицы и сканы требуют ручной правки YAML.
- **Итеративное улучшение через skill (`.coddy/skills/compare-fill/SKILL.md`, `docker compose run --rm agent …`) — *в разработке / пока работает нестабильно***:
  запускает автономного vision-LLM агента в песочнице Docker (репозиторий смонтирован read-only).
  На каждом шаге агент читает `layout score`, подсказки `DIAGNOSIS` и картинки
  `side_by_side_view.png` / `diff_view.png`, правит **только** `template.yaml` и пересобирает
  документ, стараясь приблизить рендер к источнику.
  **Текущие ограничения:** слабые/бесплатные vision-модели часто «замолкают» посреди цикла,
  ошибаются в оценке сдвигов или упираются в лимиты API; таблицы без явных рамок, плотные
  многоколоночные формы и сканы без чистого текстового слоя часто не сходятся без участия человека.
  Сейчас это экспериментальный R&D-режим, а не готовый продакшен-конвейер.

```
источник.pdf ──extract──▶ template.yaml ──fill──▶ ContentBlock[] ──build──▶ filled.docx
                              ▲                                               │
                              │      правка YAML агентом          LibreOffice → PDF → PNG
                              └──── (layout score, DIAGNOSIS, ◀── сравнение с источником
                                     side_by_side / diff)
```

## Быстрый старт (Docker, рекомендуется)

В образе уже есть LibreOffice, нужные шрифты, Python-зависимости и Coddy Agent.

```bash
docker compose build
```

**Режим 1 — Балансировщик датасета строк для OCR** (нужен соседний репозиторий `../ocr_markup`):

```bash
docker compose --profile balancer run --rm balancer --n-lines 20000 --parallel 4 --append-crop-size --seed 1
```

**Режим 2 — Случайные документы с нуля** (API-ключи не нужны):

```bash
docker compose run --rm sandbox python -m docgen.generate --config config.yaml --source fake --n-documents 20 --seed 1
```

**Режим 3 — Генерация по шаблону и экспериментальный агентный цикл:**

```bash
# Демо на встроенных шаблонах (без PDF и API-ключей; типы: letter, bank_statement, receipt,
# delivery_note, contract, service_act, rental_agreement)
docker compose run --rm sandbox python -m docgen.samples --kind letter --out out/samples --n-documents 5 --seed 1
```

Для реальных PDF положите файлы в `./data/` (папка в `.gitignore`), скопируйте `.env.example` в
`.env` и заполните ключи, если используете `llm_vision` или агента (см.
[переменные окружения](#переменные-окружения) и [docker/README.md](../../docker/README.md)):

```bash
# Однократный прогон конвейера (extract -> fill -> build -> сравнение), без агента
docker compose run --rm sandbox run_compare_fill.sh /app/data/form.pdf

# Экспериментальный итеративный агентный цикл (Coddy /compare-fill skill, правит только template.yaml)
docker compose run --rm agent run_compare_fill_coddy.sh /app/data/form.pdf
```

Результаты сохраняются в `./out/` на хосте.

## Локальная установка

Нужны Python 3.12 и LibreOffice (для `--renderer libreoffice` и `docgen.convert`; путь можно
задать через `SOFFICE_PATH`).

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt   # Linux/macOS: .venv/bin/pip
```

`requirements-dev.txt` включает `requirements.txt`, а также pytest, pdfminer.six и опциональные
mammoth + playwright (они нужны только для HTML-превью `--preview` / `--renderer mammoth`).

Балансировщику (`docgen.balance`) локально дополнительно нужны LibreOffice Writer, шрифты из
`balancer.fonts` и соседний репозиторий `ocr_markup`; в Docker всё это уже есть.

## Команды

| Команда | Что делает |
|---|---|
| `python -m docgen.balance --config config.yaml --n-lines 20000 --parallel 4 --seed 1` | Балансировщик датасета строк для OCR: `dataset.tsv` + кропы с заданным распределением по шрифту, кеглю, стилю, длине, языку, числам, знакам и символам алфавита ([подробно](BALANCER.md)). Флаги: `--source` (повторяемый), `--n-lines`, `--out`, `--parallel N`, `--seed`, `--append-crop-size` (`path\ttext\tw\th`), `--dry-run`, `--report-only`, `--no-snapshot`. Порча страниц до нарезки — `balancer.degrade` (`ocr_markup/backend/degrade.py`) |
| `docker compose --profile balancer run --rm balancer --n-lines 20000 --parallel 4` | Балансировщик в песочнице: `ocr_markup` монтируется из `../ocr_markup` (только чтение), результат в `./out/balance` |
| `python -m docgen.generate --config config.yaml` | Генерация случайных документов с нуля ([подробно](RANDOM_GENERATION.md)). Переопределения: `--seed`, `--n-documents`, `--source wikipedia\|fake`, `--out`, `--parallel N`, `--stats-report` |
| `python -m docgen.samples --kind letter --out out --n-documents 3 --seed 1` | Встроенные образцы: `letter`, `bank_statement`, `receipt`, `delivery_note`, `contract`, `service_act`, `rental_agreement`. `--preview` рисует PNG, `--local-image-dir` подставляет реальные картинки |
| `python -m docgen.convert --input out --output out_pdf` | Конвертирует `.docx` → PDF через LibreOffice |
| `python -m backend.degrade --input out_pdf --out out_pages --page-share 1` (в репозитории `ocr_markup`) | Страницы PDF с порчей печати/скана (Augraphy) в WebP без потерь + `pages.jsonl` |
| `python -m docgen.extract --input form.pdf --output templates/form.yaml` | Извлекает шаблон из PDF или картинки ([подробно](TEMPLATE_PIPELINE.md)). Флаги: `--vision-backend none\|llm_vision\|dots_ocr\|paddleocr_vl`, `--screenshot` (повторяемый), `--dpi 200`, `--save-renders`, `--max-refine-iterations 1`, `--refine-log` |
| `python -m docgen.fill --template templates/form.yaml --out out --n-documents 5 --seed 1 --locale ru_RU` | Генерирует N `.docx` из шаблона. `--local-image-dir` (повторяемый) подставляет реальные картинки |
| `python -m docgen.samples.compare_to_source --pdf form.pdf --out out/compare --renderer libreoffice` | Один шаг сравнения: extract (или `--template`) → fill → build → рендер → балл → DIAGNOSIS. Флаги: `--renderer libreoffice\|mammoth`, `--seed 42`, `--locale ru_RU`, `--page-index 0`, `--vision-backend`, `--template`, `--reextract`, `--judge` (платный вызов LLM) |
| `python -m docgen.samples.layout_metric --source form.pdf --generated out/compare/filled.pdf --details` | Блоки обеих сторон постранично (`kind/x0/top/x1/text`) |
| `python -m docgen.samples.layout_metric --corpus data/ --out out/layout --baseline data/baseline.json` | Проверка регрессии по папке реальных PDF (падает, если балл снизился больше чем на `--tolerance`, по умолчанию `0.02`; `--update-baseline` перезаписывает базу) |
| `docker compose run --rm agent run_compare_fill_coddy.sh <pdf> [out] [seed] [locale]` | Экспериментальный агентный цикл Coddy `/compare-fill` (репозиторий смонтирован read-only, запись только в `out/`) |
| `docker compose run --rm sandbox run_compare_fill.sh <pdf> [out] [seed] [locale] [vision-backend]` | Однократный `compare_to_source` в песочнице |
| `docker compose --profile g4f up -d g4f` | Опциональный локальный OpenAI-совместимый сервер gpt4free на `127.0.0.1:1337` |
| `python -m pytest -q` | Тесты |

## Переменные окружения

Скопируйте [`.env.example`](../../.env.example) в `.env` рядом с `docker-compose.yml` (файл `.env` в `.gitignore`). Все переменные,
кроме `SOFFICE_PATH` и `OCR_MARKUP_PATH`, нужны только для `--vision-backend llm_vision`, `--judge` и
экспериментального агентного цикла. Режимы 1–2, встроенные образцы и обычное извлечение PDF с
текстовым слоем работают без них.

| Переменная | Обязательна | Описание |
|---|---|---|
| `LLM_PROVIDER` | нет | `anthropic` (по умолчанию), `openai` (любой OpenAI-совместимый) или `g4f` |
| `LLM_MODEL` | нет | Модель для любого провайдера (проверяется раньше провайдерских) |
| `ANTHROPIC_API_KEY` | при `anthropic` | Ключ Anthropic |
| `ANTHROPIC_BASE_URL` | нет | Свой endpoint или прокси |
| `ANTHROPIC_MODEL` | нет | По умолчанию `claude-sonnet-5` |
| `OPENAI_API_KEY` | при `openai` и для агента | Ключ OpenAI-совместимого API |
| `OPENAI_BASE_URL` | нет | Например, `https://api.groq.com/openai/v1` |
| `OPENAI_MODEL` | нет / для агента — да | По умолчанию `gpt-4o`. **Coddy использует ту же модель, она должна принимать картинки** |
| `LLM_REASONING_EFFORT` | нет | Передаётся в `reasoning_effort` (например, `none`), только для `openai` |
| `LLM_MAX_TOKENS` | нет | Бюджет выходных токенов на вызов LLM (по умолчанию `4096` для `llm_vision`, `16384` для `LLMTextBackend`) |
| `G4F_MODEL`, `G4F_PROVIDER`, `G4F_API_KEY`, `G4F_BASE_URL`, `G4F_PROXY` | нет | Настройки провайдера `g4f`. Запросы уходят на сторонние сайты, конфиденциальные документы туда не отправляйте |
| `SOFFICE_PATH` | нет | Путь к `soffice`. В образе задан `/usr/bin/soffice`, локально определяется автоматически |
| `OCR_MARKUP_PATH` | для балансировщика | Путь к репозиторию `ocr_markup` (нужен `backend/pdf_extract.py`, при `balancer.degrade.page_share > 0` — ещё `backend/degrade.py`); перекрывает `balancer.ocr_markup_path`. В сервисе `balancer` задан `/ocr_markup` |

## Структура репозитория

```
docgen/
  balance/    Режим 1: балансировщик датасета строк для OCR (цели, достижимость, отбор из PDF, фаза 2)
  generate.py Режим 2: генерация с нуля по config.yaml
  content/    источники контента (wikipedia, fake), реестр генераторов полей kinds.py
  samples/    Режим 3: встроенные шаблоны + compare_to_source, layout_metric, diagnostics
  extract/    Режим 3: PDF/картинка → TemplateDocument (pdf_layout, classify, llm_vision, schema)
  fill/       Режим 3: TemplateDocument → ContentBlock[] с фейковыми значениями в слотах
  builder.py  ContentBlock[] → python-docx Document
  style.py    StyleSampler: случайные стили (generate) / фиксированный фолбэк (fill)
  convert.py  docx → pdf через LibreOffice
data/fonts/   шрифты для балансировщика (лицензии в data/fonts/licenses/)
docker/       образы песочницы и балансировщика, скрипты запуска, конфиг Coddy
.coddy/skills/compare-fill/SKILL.md   экспериментальный skill агента (правит только template.yaml)
docs/         английская документация (BALANCER.md, RANDOM_GENERATION.md, TEMPLATE_PIPELINE.md, CODEMAPS/)
docs/ru/      русская документация (README.md, BALANCER.md, RANDOM_GENERATION.md, TEMPLATE_PIPELINE.md)
tests/        pytest
```

Карты кода для быстрой навигации лежат в [docs/CODEMAPS/](../CODEMAPS/).

## Разработка

* **Тесты:** `python -m pytest -q`. Тесты в основном используют маленькие фикстуры в памяти и не
  требуют реальных PDF. Контрактные тесты docx → pdf без LibreOffice пропускаются.
  Если в окружении задан `ANTHROPIC_API_KEY`, один тест в `tests/test_extract_llm_vision.py`
  делает **реальный платный** вызов API.
* **Регрессия вёрстки:** после любой правки в `extract/`, `fill/`, `builder.py` или `style.py`
  запускайте `python -m pytest -q tests/test_layout_metric.py`. Если есть папка реальных PDF,
  запускайте ещё и `layout_metric --corpus … --baseline …`. Балл не должен падать ни на одном
  документе.
* **Коммиты:** conventional commits (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `chore:`, `build:`).
* **Приватность:** `data/`, `out/`, `templates/`, `*.docx` и `.env` лежат в `.gitignore`. В Режиме 3
  текст вне слотов копируется в результат дословно, поэтому перед публикацией вывода, сделанного по
  реальному документу, проверьте `template.yaml`.

## Частые проблемы

| Симптом | Причина и решение |
|---|---|
| `ValueError: unknown config key …` / `invalid config` | В `config.yaml` есть ключ, которого нет в коде, или недопустимое значение. Сверьтесь со [справочником](RANDOM_GENERATION.md#9-справочник-configyaml) |
| `WARNING: only reached X of Y targeted pages` | У источника кончился контент, упёрлись в лимит батчей. Уменьшите `pages_range` или переключитесь на `--source fake` |
| `WARNING: page count differs` | Содержимое не поместилось на страницу. Первым делом выполните рецепт overflow из DIAGNOSIS (`margin_bottom_pt` или `space_before_pt`) |
| `ERROR: … template.yaml has edits` | Шаблон уже редактировали. Пересоберите его с `--template <out>/template.yaml` или сбросьте правки через `--reextract` |
| `page N: the source text layer is unreadable` / `is a scan` | Повторите извлечение с `--vision-backend llm_vision` |
| `--renderer libreoffice requires LibreOffice` | Установите LibreOffice или задайте `SOFFICE_PATH` |
| `source file could not be loaded` / `LibreOffice conversion did not produce a usable PDF` | В LibreOffice нет модуля Writer (`libreoffice-writer`). Поставьте его или запускайте в Docker |
| `ocr_markup not found at …` (балансировщик) | Укажите путь к репозиторию `ocr_markup` в `OCR_MARKUP_PATH` или `balancer.ocr_markup_path` |
| `STOP - phase 2 yield below 50 % …` (балансировщик) | В сообщении есть число оставшихся строк и бины, которые чаще всего отказывали в последнем пакете; разбор — в [BALANCER.md](BALANCER.md#12-риски-и-открытые-вопросы). Остаток не больше 0.1 % от `n_lines` прогон не останавливает |
| Балансировщик: «not balanced yet» | Откройте `balance_report.html` (или `.yaml`): ось со статусом `warn`/`fail`, покрытие символов и число строк с `...` |
| Агент завершился с кодом 0, но ничего не изменил | Слабая или lite-модель «замолкает» на длинных цепочках правок. Возьмите модель сильнее (см. [docker/README.md](../../docker/README.md)) |
| 429 или дневная квота на бесплатном тарифе | Настройте пейсинг в `docker/coddy/config.yaml` или переключите `OPENAI_MODEL` на модель, у которой ещё осталась квота |

## Лицензия и шрифты

* Код распространяется под лицензией [Apache License 2.0](../../LICENSE).
* Шрифты в [`data/fonts/`](../../data/fonts/) для балансировщика датасета являются сторонними материалами и распространяются под собственными лицензиями (SIL OFL, Apache 2.0, CC BY, freeware) — см. [`data/fonts/licenses/`](../../data/fonts/licenses/).
