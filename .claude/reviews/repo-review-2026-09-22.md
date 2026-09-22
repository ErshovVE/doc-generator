# Code review: doc-generator (весь репозиторий + скиллы)

**Дата**: 2026-09-22
**Ревизия**: `11ecee0` (ветка `claude/code-review-skill-check-rupbj8`)
**Решение**: REQUEST CHANGES (CRITICAL нет, но есть 3 HIGH, и один тест падает)

## Итог

Код в целом аккуратный: каждая эвристика подробно задокументирована, модули разделены, секретов в коде нет, у всех HTTP/subprocess-вызовов есть таймауты.
Главное, что нужно исправить:
1. Горизонтальные линии таблиц ошибочно извлекаются как «подчёркивания для заполнения» (воспроизведено).
2. Один тест падает стабильно.
3. В обоих вариантах скилла compare-fill параметр `--page-index` принимается, но не доходит до команды.

## Проверка

| Проверка | Результат |
|---|---|
| pytest (полное окружение: venv + libreoffice-writer) | 218 passed, **1 failed**, 1 skipped, 1 xpassed |
| Линтер / type check | Пропущены: в проекте не настроены |

Для запуска тестов понадобилось два шага, оба касаются только этого контейнера, а не кода:
- отдельный venv: системный пакет `cryptography` был сломан;
- установка `libreoffice-writer`: без неё были ещё 7 падений.

Отсюда следствие для тестов: `tests/conftest.py` пропускает тесты только если `soffice` не найден. Если LibreOffice установлен без Writer, тесты падают с ошибкой «source file could not be loaded», а не пропускаются.

---

## HIGH

### H1. Линии таблиц превращаются в пустые строки «____»
`docgen/extract/pdf_layout.py:301` (`_collect_blank_bars`), используется в строке 650 и далее.
Слова внутри таблиц отфильтровываются по `table_bboxes`, а тонкие rects/lines — нет. Поэтому каждая горизонтальная граница таблицы проходит фильтр «тонкая и широкая» и становится отдельным пустым абзацем с `trailing_blank_width_pt`.
**Воспроизведено**:
- docx с таблицей 4x3 и стилем «Table Grid» → PDF через LibreOffice → `extract_page_blocks`: 1 таблица и 5 лишних абзацев `''` шириной около 432pt;
- фикстура `tests/test_extract_pipeline.py` даёт 3 таких абзаца.

Документ с таблицей получает таблицу плюс N строк подчёркиваний под ней, и вёрстка ломается: лишняя высота, «перелив» на вторую страницу.
**Исправление**: в `extract_page_blocks` отбрасывать бары, центр которых лежит внутри любого `table_bboxes` (с допуском в пару pt). Нужен тест на таблицу с `page.lines`.

### H2. Стабильно падает `test_extract_template_round_trips_structure`
`tests/test_extract_pipeline.py:57`.
Тест берёт первый блок `paragraph`. Но `RandomStyleConfig` с seed=1 добавляет в документ колонтитул с датой, и первым абзацем становится `'2026-09-22'` (slots: только `date`). Тест падает и на HEAD~1, HEAD~3, HEAD~5, то есть давно. Скорее всего, его не запускали в окружении с Writer.
**Исправление**: искать абзац по тексту (`"INN" in b.text`) или строить документ через `fill_style_config()`, где колонтитулы отключены.

### H3. Скилл compare-fill: `--page-index` не передаётся в команду
- `.claude/commands/compare-fill.md:16/19`
- `.coddy/skills/compare-fill/SKILL.md:33-39`

Шаг 1 разбирает `--page-index`, но команда на шаге 2 его не содержит. В итоге `original.png` всегда рендерится со страницы 0, а раздел «Multi-page source» того же скилла ссылается на этот параметр.
**Исправление**: добавить `--page-index <N or 0>` в команду на шаге 2 в обоих файлах.

---

## MEDIUM

### Скиллы

- **M1. Coddy-скилл игнорирует `--out`.** `.coddy/skills/compare-fill/SKILL.md:39` жёстко задаёт `--out /app/out/compare-fill`. При этом `docker/run_compare_fill_coddy.sh` передаёт в промпт `--out "$OUT_DIR"`, а шаг 1 скилла про `--out` ничего не говорит. Аргумент `out-dir` у обёртки фактически не работает.
- **M2. `compact_context` в Coddy-скилле (строки 82, 113) не подтверждён.** В репозитории нет ни упоминания, ни патча для такого инструмента: патч добавляет только `view_image`. Если в Coddy 1.1.38 такого инструмента нет, слабая модель на этом шаге может застрять. Нужно проверить и либо сослаться на документацию Coddy, либо убрать.
- **M3. `gen-sample.md` устарел в части логотипа.** Строка 28 говорит «insertion_probability, default 0.4 — сгенерируйте 5+ документов». Но `docgen.samples` использует `fill_style_config()`, где `insertion_probability=1.0` (`docgen/style.py`). Логотип вставляется всегда.
- **M4. `gen-sample.md:36` всегда передаёт `--preview`,** хотя шаг 4 говорит «если `--preview` был запрошен». Без mammoth/playwright команда падает, даже если превью не просили. Передавать флаг нужно только по запросу.
- **M5. `compare-fill.md:23` неверно описывает стоимость картинок.** Утверждение «Read tool here has no such cost concern» неверно: изображения в Claude Code тоже стоят токенов и остаются в истории. Там же, в строке 10, есть устаревшая ссылка на «mammoth+Chromium», хотя скилл использует `--renderer libreoffice`. Рекомендация: читать `*_view.png` и в Claude Code, а полноразмерный файл открывать только при тонком расхождении.

### Код

- **M6. `docgen/samples/pixel_diff.py:62`: `right.resize(left.size)` без сохранения пропорций.** При многостраничном `generated.png` вся длинная картинка сжимается по вертикали до высоты одной страницы, и diff становится бессмысленным. `side_by_side` при этом масштабирует пропорционально. Нужно масштабировать по ширине и обрезать или дополнять по высоте, как делает `build_side_by_side_png`.
- **M7. `docgen/samples/compare_to_source.py:201`: `--judge` отправляет полноразмерные PNG.** Многостраничный `generated.png` при 150 DPI быстро превышает лимиты API на изображение: около 8000px по стороне и 5MB. Для judge стоит использовать уменьшенные `*_view`-копии.
- **M8. Результат с тем же seed зависит от даты запуска.** `docgen/builder.py:511` вставляет `date.today()` в колонтитулы. Для датасета это мешает воспроизводимости и уже сломало тест H2. Лучше брать дату из сэмплера или Faker.
- **M9. `docgen/content/local_images.py:31`: порядок `rglob` не детерминирован.** Он зависит от ФС и ОС. Из-за этого `rng.choice` с тем же seed выбирает разные картинки на Windows и Linux. Исправление: `sorted(...)`.
- **M10. `docgen/convert.py:58`: профили LibreOffice не удаляются.** Каталог `_profile_<uuid>` создаётся в `out_dir` и остаётся после конвертации. `python -m docgen.convert` на батче оставляет в `out_pdf/` по профилю (десятки MB) на каждый файл. Нужно создавать профиль в `tempfile.TemporaryDirectory()`.
- **M11. `docgen/content/wikipedia.py:92`: заголовок статьи не URL-кодируется.** Названия с `/`, `?`, `#` (например, «AC/DC») дают неверный URL. Нужен `urllib.parse.quote(title, safe="")`.
- **M12. `docgen/extract/llm_vision_backend.py:218`: не проверяется `stop_reason`.** При `max_tokens=4096` на плотной форме ответ tool_use обрезается, а неполный JSON или пустые blocks возвращаются молча. Нужно проверять `stop_reason == "max_tokens"` и логировать или повторять запрос.
- **M13. Возможна утечка PII.** `docgen/fill/pipeline.py:61`: для неизвестного kind возвращается `slot.raw_text`, а текст вне слотов копируется без изменений. Это задокументировано, но скилл compare-fill работает именно с реальными PDF (`data/`). Всё, что классификатор пропустил (ФИО, адреса), попадает в `filled.docx` без изменений. Стоит хотя бы добавить опциональный режим «маскировать неизвестное».

## LOW

- `pdf_layout.py:461`: `level=1 if is_heading else 1` — мёртвое тернарное выражение.
- `pdf_layout.py:408`: группировка по `top` идёт цепочкой. Сравнение с предыдущим словом, а не с началом полосы, позволяет «дрейфу» склеить соседние строки.
- `builder.py:251`: `n_rows = len(rows)` не учитывает `row_span`, выходящий за последнюю строку. `docx_table.cell(...)` даст IndexError, например на кривом HTML из Википедии.
- `builder.py:407`: после каждой таблицы добавляется пустой абзац, и у извлечённых форм растёт высота.
- `wikipedia.py:78`: `float(retry_after)` падает на Retry-After в формате HTTP-date, а ограничения на длительность ожидания нет.
- `llm_clients.py:144`: `json.loads` на аргументах tool_call без обработки ошибок, а у OpenAI-совместимых моделей невалидный JSON случается.
- `compare_to_source.py`: нет проверки границ для `--page-index` (голый IndexError), а `Image.open` в `build_side_by_side_png` не закрываются.
- `Dockerfile`: можно добавить `fonts-crosextra-carlito`. Это закроет пункт Known limitations про Calibri.
- `tests/test_pixel_diff.py:93`: `Image.getdata` deprecated (Pillow 14).
- XPASS: `test_table_cell_shading_color_is_extractable` проходит. Значит, заливка ячеек извлекается, и xfail-маркер пора снять или пересмотреть.

## Проверенные файлы

Прочитаны полностью:
- `docgen/extract/{pdf_layout,classify,llm_clients}.py`
- `docgen/fill/pipeline.py`
- `docgen/builder.py`
- `docgen/samples/{compare_to_source,render_via_libreoffice,pixel_diff,llm_judge,__main__}.py`
- `docgen/convert.py`
- `docgen/content/local_images.py`
- `docgen/style.py::fill_style_config`
- `docker/*`
- `docker/coddy/*`
- скиллы: `.claude/commands/compare-fill.md`, `.claude/commands/gen-sample.md`, `.coddy/skills/compare-fill/SKILL.md`

Просмотрены частично:
- `docgen/content/wikipedia.py`
- `docgen/extract/llm_vision_backend.py`

Не ревьюились детально:
- `generate.py`, `stats.py`, `oxml_extras.py`, `schema.py`
- тесты, кроме упавшего
