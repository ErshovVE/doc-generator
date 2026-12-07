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

docgen делает синтетические `.docx`, которые выглядят как реальные документы (формы, счета,
договоры, справки), но заполнены фейковыми данными. Нужен для обучающих и тестовых корпусов
в задачах разбора документов и OCR.

Есть три режима:

| Режим | Что на входе | Что на выходе |
|---|---|---|
| **По реальному документу** (основной) | PDF или скан/фото | `template.yaml` → сколько угодно `.docx` той же вёрстки с новыми данными |
| **Встроенные образцы** | название образца | `.docx` письма, выписки, чека, накладной, договора, акта, договора аренды |
| **С нуля** | `config.yaml` | корпус со случайным контентом (Википедия / Faker) и случайными стилями |

Подробные схемы:

* **[docs/TEMPLATE_PIPELINE.md](../TEMPLATE_PIPELINE.md)** — как документ превращается в шаблон,
  как агент итеративно доводит шаблон до совпадения с источником и как по шаблону генерируется корпус.
* **[docs/RANDOM_GENERATION.md](../RANDOM_GENERATION.md)** — генерация случайных документов с нуля:
  сборка контента, таблицы и картинки, случайное оформление, отчёт по корпусу, справочник `config.yaml`.
* **[docs/BALANCER.md](../BALANCER.md)** — балансировщик датасета строк для OCR (`docgen.balance`).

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

Положите PDF в `./data/` (папка в `.gitignore`, реальные документы не коммитятся), скопируйте
`.env.example` в `.env` и заполните нужные ключи (см. [переменные окружения](#переменные-окружения)).

**Агентный прогон:** модель сама извлекает шаблон и итеративно правит только `template.yaml`:

```bash
docker compose run --rm agent run_compare_fill_coddy.sh /app/data/form.pdf
```

**Однократный прогон конвейера** (extract → fill → build → сравнение), без агента:

```bash
docker compose run --rm sandbox run_compare_fill.sh /app/data/form.pdf
```

Результаты лежат в `./out/` на хосте. Подробности про сервисы, модели и лимиты бесплатных
тарифов описаны в [docker/README.md](../../docker/README.md).

**Случайные документы с нуля** (без исходного документа, API-ключи не нужны):

```bash
docker compose run --rm sandbox python -m docgen.generate --config config.yaml --source fake --n-documents 20 --seed 1
```

С `--source wikipedia` (значение по умолчанию в `config.yaml`) нужен доступ в интернет. Документы
и `stats_report.yaml` с разбивкой корпуса по шрифтам, языкам и оформлению сохраняются в `./out/`.
Настройки описаны в [docs/RANDOM_GENERATION.md](../RANDOM_GENERATION.md#9-справочник-configyaml).

## Локальная установка

Нужны Python 3.12 и LibreOffice (для `--renderer libreoffice` и `docgen.convert`; путь можно
задать через `SOFFICE_PATH`).

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt
```

`requirements-dev.txt` включает `requirements.txt`, а также pytest, pdfminer.six и опциональные
mammoth + playwright (они нужны только для HTML-превью `--preview` / `--renderer mammoth`).

Балансировщику (`docgen.balance`) локально дополнительно нужны LibreOffice Writer, шрифты Liberation, Carlito и
PT Serif (список `balancer.fonts`) и соседний репозиторий `ocr_markup`; в Docker всё это уже есть.

## Команды

| Команда | Что делает |
|---|---|
| `python -m docgen.extract --input form.pdf --output templates/form.yaml` | Извлекает шаблон из PDF или картинки. Флаги: `--vision-backend none\|llm_vision\|dots_ocr\|paddleocr_vl`, `--screenshot` (повторяемый), `--dpi 200`, `--save-renders`, `--max-refine-iterations 1`, `--refine-log` |
| `python -m docgen.fill --template templates/form.yaml --out out --n-documents 5 --seed 1 --locale ru_RU` | Генерирует N `.docx` из шаблона. `--local-image-dir` (повторяемый) подставляет реальные картинки |
| `python -m docgen.samples.compare_to_source --pdf form.pdf --out out/compare --renderer libreoffice` | Один шаг цикла: extract (или `--template`) → fill → build → рендер → балл → DIAGNOSIS. Флаги: `--seed 42`, `--locale ru_RU`, `--page-index 0`, `--vision-backend`, `--template`, `--reextract`, `--judge` (платный вызов LLM) |
| `python -m docgen.samples.layout_metric --source form.pdf --generated out/compare/filled.pdf --details` | Блоки обеих сторон постранично (kind/x0/top/x1/text) |
| `python -m docgen.samples.layout_metric --corpus data/ --out out/layout --baseline data/baseline.json` | Проверка регрессии по папке реальных PDF (падает, если балл снизился больше чем на `--tolerance`, по умолчанию 0.02; `--update-baseline` перезаписывает базу) |
| `python -m docgen.samples --kind letter --out out --n-documents 3 --seed 1` | Встроенные образцы: `letter`, `bank_statement`, `receipt`, `delivery_note`, `contract`, `service_act`, `rental_agreement`. `--preview` рисует PNG, `--local-image-dir` (повторяемый) подставляет реальные картинки |
| `python -m docgen.generate --config config.yaml` | Генерация с нуля ([подробно](../RANDOM_GENERATION.md)). Переопределения: `--seed`, `--n-documents`, `--source wikipedia\|fake`, `--out`, `--parallel N`, `--stats-report` |
| `python -m docgen.convert --input out --output out_pdf` | Конвертирует `.docx` → PDF через LibreOffice |
| `python -m backend.degrade --input out_pdf --out out_pages --page-share 1` (в репозитории `ocr_markup`) | Страницы PDF с порчей печати/скана (Augraphy) в WebP без потерь + `pages.jsonl` — просмотр документов после `generate` → `convert` |
| `python -m docgen.balance --config config.yaml --n-lines 20000 --parallel 4 --seed 1` | Балансировщик датасета строк для OCR: `dataset.tsv` (`path\ttext`) + кропы с заданным распределением по шрифту, кеглю, стилю, длине, языку, числам, знакам и символам алфавита ([подробно](../BALANCER.md)). Флаги: `--source` (готовые docx/PDF, повторяемый), `--n-lines`, `--out`, `--parallel N`, `--seed`, `--append-crop-size` (`path\ttext\tw\th`), `--dry-run`, `--report-only`, `--no-snapshot`. Порча страниц до нарезки — `balancer.degrade` (слой `ocr_markup` `backend/degrade.py`) |
| `docker compose --profile balancer run --rm balancer --n-lines 20000 --parallel 4` | Балансировщик в песочнице: `ocr_markup` монтируется из `../ocr_markup` (только чтение), результат в `./out/balance` |
| `python -m pytest -q` | Тесты |
| `docker compose run --rm agent run_compare_fill_coddy.sh <pdf> [out] [seed] [locale]` | Агентный цикл Coddy `/compare-fill` (репозиторий смонтирован только для чтения, запись разрешена только в `out/`) |
| `docker compose run --rm sandbox run_compare_fill.sh <pdf> [out] [seed] [locale] [vision-backend]` | Однократный `compare_to_source` в песочнице |
| `docker compose --profile g4f up -d g4f` | Опциональный локальный OpenAI-совместимый сервер gpt4free на `127.0.0.1:1337` |

## Переменные окружения

Скопируйте `.env.example` в `.env` рядом с `docker-compose.yml` (файл в `.gitignore`). Все переменные,
кроме `SOFFICE_PATH` и `OCR_MARKUP_PATH`, нужны только для `--vision-backend llm_vision`, `--judge` и
агентного цикла. Обычное извлечение PDF с текстовым слоем работает без них.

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
| `LLM_MAX_TOKENS` | нет | Бюджет выходных токенов на вызов `llm_vision`, по умолчанию 4096 |
| `G4F_MODEL`, `G4F_PROVIDER`, `G4F_API_KEY`, `G4F_BASE_URL`, `G4F_PROXY` | нет | Настройки провайдера `g4f`. Запросы уходят на сторонние сайты, конфиденциальные документы туда не отправляйте |
| `SOFFICE_PATH` | нет | Путь к `soffice`. В образе задан `/usr/bin/soffice`, локально определяется автоматически |
| `OCR_MARKUP_PATH` | для балансировщика | Путь к репозиторию `ocr_markup` (нужен `backend/pdf_extract.py`, при `balancer.degrade.page_share > 0` — ещё `backend/degrade.py`); перекрывает `balancer.ocr_markup_path`. В сервисе `balancer` задан `/ocr_markup` |

## Структура репозитория

```
docgen/
  extract/    PDF/картинка → TemplateDocument (pdf_layout, classify, llm_vision, schema)
  fill/       TemplateDocument → ContentBlock[] с фейковыми значениями в слотах
  builder.py  ContentBlock[] → python-docx Document
  style.py    StyleSampler: случайные стили (generate) / фиксированный фолбэк (fill)
  content/    источники контента (wikipedia, fake), реестр генераторов полей kinds.py
  samples/    compare_to_source, layout_metric, diagnostics, overflow, template_runs, встроенные образцы
  balance/    балансировщик датасета строк для OCR (цели по осям, отбор строк из PDF, фаза 2 — целевые строки)
  generate.py генерация с нуля по config.yaml
  convert.py  docx → pdf через LibreOffice
docker/       образ песочницы, скрипты запуска, конфиг Coddy
data/fonts/   шрифты для балансировщика (лицензии в data/fonts/licenses/)
.coddy/skills/compare-fill/SKILL.md   инструкция агента (правит только YAML)
.claude/commands/compare-fill.md      разработческий цикл (правит код docgen)
docs/         TEMPLATE_PIPELINE.md, RANDOM_GENERATION.md, BALANCER.md, CODEMAPS/, ru/, исследование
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
* **Как чинить расхождение с источником в коде:** значение один раз извлекается в схему
  (`extract/schema.py`), передаётся через `fill_template`, а в `builder.py` применяется как
  override с откатом на `StyleSampler`. Список уже решённых проблем и порядок работы описаны в
  [.claude/commands/compare-fill.md](../../.claude/commands/compare-fill.md).
* **Коммиты:** conventional commits (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `chore:`, `build:`).
* **Приватность:** `data/`, `out/`, `templates/`, `*.docx` и `.env` лежат в `.gitignore`. Текст вне
  слотов копируется в результат дословно, поэтому перед публикацией вывода, сделанного по
  реальному документу, проверьте `template.yaml`.

## Частые проблемы

| Симптом | Причина и решение |
|---|---|
| `ValueError: unknown config key …` / `invalid config` | В `config.yaml` есть ключ, которого нет в коде, или недопустимое значение. Сверьтесь со [справочником](../RANDOM_GENERATION.md#9-справочник-configyaml) |
| `WARNING: only reached X of Y targeted pages` | У источника кончился контент, упёрлись в лимит батчей. Уменьшите `pages_range` или переключитесь на `--source fake` |
| `WARNING: page count differs` | Содержимое не поместилось на страницу. Первым делом выполните рецепт overflow из DIAGNOSIS (`margin_bottom_pt` или `space_before_pt`) |
| `ERROR: … template.yaml has edits` | Шаблон уже редактировали. Пересоберите его с `--template <out>/template.yaml` или сбросьте правки через `--reextract` |
| `page N: the source text layer is unreadable` / `is a scan` | Повторите извлечение с `--vision-backend llm_vision` |
| `--renderer libreoffice requires LibreOffice` | Установите LibreOffice или задайте `SOFFICE_PATH` |
| `source file could not be loaded` / `LibreOffice conversion did not produce a usable PDF` | В LibreOffice нет модуля Writer (`libreoffice-writer`). Поставьте его или запускайте в Docker |
| `ocr_markup not found at …` (балансировщик) | Укажите путь к репозиторию `ocr_markup` в `OCR_MARKUP_PATH` или `balancer.ocr_markup_path` |
| `STOP - phase 2 yield below 50 % …` (балансировщик) | В сообщении есть число оставшихся строк и бины, которые чаще всего отказывали в последнем пакете; разбор — в [docs/BALANCER.md](../BALANCER.md#12-риски-и-открытые-вопросы). Остаток не больше 0.1 % от `n_lines` прогон не останавливает |
| Балансировщик: «not balanced yet» | Откройте `balance_report.html` (или `.yaml`): ось со статусом `warn`/`fail`, покрытие символов и число строк с `...` |
| Агент завершился с кодом 0, но ничего не изменил | Слабая или lite-модель «замолкает» на длинных цепочках правок. Возьмите модель сильнее (см. [docker/README.md](../../docker/README.md)) |
| 429 или дневная квота на бесплатном тарифе | Настройте пейсинг в `docker/coddy/config.yaml` или переключите `OPENAI_MODEL` на модель, у которой ещё осталась квота |

## Лицензия и шрифты

* Код распространяется под лицензией [Apache License 2.0](../../LICENSE).
* Шрифты в `data/fonts/` для балансировщика датасета являются сторонними материалами и распространяются под собственными лицензиями — полные тексты и указание авторов лежат в [`data/fonts/licenses/`](../../data/fonts/licenses/).
