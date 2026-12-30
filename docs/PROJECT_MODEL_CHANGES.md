# Журнал изменений модели проекта (Задачи 1–6 ТЗ `PROJECT_MODEL_TASK.md`)

Ветка: `feature/project-model-taxonomy` (база `a80690d`).

## 1. Модель данных (Задача 1)

- **`work_locations`** — независимое дерево мест выполнения работ (`zone`, `level`, `room`, `area`, `network_segment`): привязка к объекту/секции/зоне, `parent_id`, `elevation_label`/`elevation_m`, `axes`, `code` (код помещения), `system_label`, `point_from`/`point_to`/`pk_from_m`/`pk_to_m` (сети), `is_active`, `sort_order`. Помеченное место (`location_label`) формируется единым сервисом и учитывает наследование от родительских узлов.
- **`construction_types`** — справочник типов конструкций (`foundation`, `pedestal`, `column`, `beam`, `wall`, `slab`, `bench`, `stair`, `prep`, `other` и др.) с `code`, `name`, `sort_order`, `is_active`.
- **`album_constructions`** — дополнено полями `construction_type_id`, `family_key` (ключ семейства марки: `Бм2` для `Бм2.1…Бм2.15`), `location_id`. Конструкция = **Тип + чистая Марка** (`designation` без склейки с описанием бетона).
- **`work_type_categories`** — дополнено `code`, `sort_order`, `requires_construction`. Признак **`requires_construction=True` для бетонирования и армирования**; для подготовки, ухода за бетоном, сетей, отделки и т.п. — `False` (настраивается в справочнике).
- **`rd_work_rules`** — правила переноса таблиц РД (`spec_concrete`, `spec_rebar`, `spec_aux`, `work_quantities` и др.) в виды работ: `work_type_id`, `construction_type_id` (опционально), `quantity_factor` (> 0), `match_pattern`/`source_kind`, `is_active`, `sort_order`.
- **`album_work_items`** — единая таблица плановых работ: `origin` (`pdf` / `excel` / `manual` / `rule`), `manual_locked`, `location_id`. Материалы хранятся отдельно в `album_material_items` и никогда не смешиваются с работами в одном массиве.
- **`quantity_sources`** — вклады источников в плановый объём позиции работы (`work_item_id`) или материала (`material_item_id`): `origin` (`pdf`/`excel`/`rule`/`manual`), ссылка на `album_id`, `rd_revision_id`, `sheet_no`, `table_id`, `source_row_id`, `excel_row_id`, `rule_id`, `amount`, `is_overlap`, уникальный `dedupe_key` для идемпотентного повторного импорта.
- **`shift_work_items` / `shift_material_items`** и факты — поле `location_id`, сериализация `location_label`.

Миграции выполняются в двух местах: Alembic (`a7c3e9f1b2d4` — модель проекта, `b8d4e2f6c9a1` — `quantity_sources.dedupe_key`, единый `head`) и автообновление существующих БД в `backend/app/database.py` + `backend/app/project_model_schema.py` (для установок, стартующих без `alembic upgrade`).

## 2. Справочники, классификатор и правила переноса (Задача 2)

- Классификатор марки (`services/construction_taxonomy.py`): префикс марки → тип конструкции и `family_key`; чистое обозначение отделяется от описания. Закладные детали, муфты и обозначения-заглушки (`—`, `-`, `1`) **не являются конструкциями**.
- Сид (`services/project_model_seed.py`): справочник типов конструкций, категории работ с `requires_construction` (бетон и армирование — `True`), недостающие виды работ и правила `rd_work_rules` (в т.ч. бетон по `м³`, арматура, `spec_aux` → подготовка/щебень/гидроизоляция, строки ВОР). При пустой БД сид сам создаёт недостающие единицы измерения (`Unit`).
- CRUD-эндпоинты (с RBAC и `audit_log`):
  - `/api/work-locations` + `GET /api/work-locations/tree?site_id=...`;
  - `/api/construction-types` (чтение всем, включая прораба; запись — `EDIT_REF_ROLES`);
  - `work-type-categories` в `routers/refs.py` принимают/отдают `code`, `sort_order`, `requires_construction`; сериализация `WorkType` включает `requires_construction`;
  - `/api/rd-work-rules` (валидация `source_kind`, `work_type_id`, `quantity_factor > 0`).

## 3. Место и конструкция в отчётах, фактах и планах (Задача 3)

- Приём и хранение `location_id` в шапке сменного отчёта, строках работ и материалов, а также в фактах и плановых позициях. Сериализация выдаёт `location_label` (для наследуемого места — эффективное место шапки/секции).
- Проверки при отправке отчёта и проверке инженером (`422` с перечнем проблемных строк):
  - нет эффективного места (ни `location_id` строки, ни наследуемого места шапки/`section_id`);
  - у выбранного вида работ `requires_construction=True`, а `construction_id` не указан.
- При `requires_construction=False` строки без `construction_id` и без `album_id` сохраняются и штатно проходят отчёт. Черновик сохраняется без блокировки.
- Экспорт Excel «Отчёт за смену» и печатная форма A4 выводят место через `location_label`, сохраняя прежние проверяемые фрагменты (шифр альбома, секция, заголовок формы). Заголовок печатной формы приведён к «О ВЫПОЛНЕННЫХ РАБОТАХ ЗА СМЕНУ» (см. раздел 6 о проверке `smoke.py`).

## 4. Импорт РД, единый план и источники (Задача 4)

- **Импорт без ложных конструкций** (`services/rd_album_import.py`):
  - `spec_aux` и строки `work_quantities` переносятся в план **работ** (через `rd_work_rules` / `row_work_bindings`), а не в конструкции и не только в материалы; место без конструкции — `default_location_id` (или пустое место с последующим уточнением).
  - Обозначения-заглушки (`—`, `1`, пустые) и элементы закладных/муфт не создают конструкций и **не блокируют `can_apply`**: такие строки идут с `construction_id=None` и помечаются в предпросмотре.
  - Виды работ по правилам предзаполняются автоматически (в ответе предпросмотра виден источник «по правилу»); поддерживается построчное назначение `row_work_bindings`.
  - Повторный импорт идемпотентен за счёт `dedupe_key` в `quantity_sources` (вклады одного ключа суммируются, устаревшие PDF-вклады позиции удаляются).
- **Единая база плана и источники** (`services/quantity_sources.py`, `services/album_accounting.py`):
  - PDF-вклады записываются в `quantity_sources` (`origin='pdf'`). Excel-план переносится из `excel_history_rows` в `quantity_sources` (`origin='excel'`) через `migrate_excel_plans` без создания read-only «призрачных» строк дублирующей ведомости.
  - Для строк с совпадающим `(work_type_id, construction_id, unit)` внутри альбома вклад Excel учитывается в `planned_volume` той же позиции.
  - Позиции `origin='excel'` доступны для редактирования/удаления по правам, но помечаются `read_only=True` в старом плоском API `complete_album` для защиты от случайного ручного дубля (`409`).
  - Устаревшие Excel-вклады удаляются при повторной миграции; опустевшие позиции `origin='excel'` без PDF-источников удаляются.
- **API**:
  - `GET /api/work-items/{id}/sources` и `GET /api/material-items/{id}/sources` — список вкладов `quantity_sources` (алиасы `/api/work-places/work-items/{id}/sources` и `/api/work-places/material-items/{id}/sources` сохранены).
  - `GET /api/dashboard/progress` (`rd_work`) — строки из единого плана и факта с полями `album_id`, `section_id`, `work_item_id`, `work_type_id`, `construction_id`, `origin`, `location_id`, `location_label`, `construction_type_id`, `construction_type`, `family_key`, `work_type_category_id`, `work_type_category` и query-фильтрами `album_id`, `section_id`, `zone_id`, `construction_type_id`, `category_id`, `q`. Старые поля (`album`, `section`, `construction`, `work_type`, `unit`, `rd_volume`, `actual`, `remaining`, `percent`) сохранены; параметр `zone_id` поддерживается (используется отчётом `plan_fact` в `s11`).

## 5. Принятые решения и отступления от буквальной формулировки ТЗ

1. **`WorkType.category` — строковое свойство**: в существующем коде `WorkType.category` уже возвращает название категории строкой, поэтому relationship на категорию назван `category_ref` (не ломая прежних клиентов).
2. **Несовпадение единицы измерения у Excel-плана**: если в альбоме есть PDF-позиция с тем же `(album_id, work_type_id, construction_id)`, но с другой единицей (например PDF в `м³`, а Excel в `м²`), создавать вторую позицию с тем же ключом нельзя из-за `UNIQUE`. Вклад Excel записывается в `quantity_sources` существующей позиции с **`is_overlap=True`** и **не суммируется** поверх `planned_volume` (виден для сверки). Суммируются только `origin='excel'` с `is_overlap=False`.
3. **Сопоставление факта без конструкции**: при подсчёте факта для позиций без конструкции он сопоставляется по `(work_type_id, construction_id IS NULL, unit)` внутри альбома (и месту, где оно задано), чтобы работы «по месту» не зависели от марки.
4. **`zone_id` в `rd_work_rows`**: оставлен как фильтр по ветке зоны (`zone_branch`) для совместимости отчёта `plan_fact`.
5. **`requires_construction` в `WorkType` API**: сериализуется плоским булевым полем `requires_construction` (вычисляется из `category_ref.requires_construction`), чтобы фронтенд не искал вложенный объект.

## 6. Изменения существующих проверок (`scripts/smoke.py`, `scripts/tests/*`)

Ни одна проверка не удалена и не переведена на заведомо ложный результат. Все правки — адаптация фикстур к новым бизнес-правилам либо устранение зависимости от календарной даты/окружения:

- **`scripts/smoke.py`**:
  - создаёт тестовую конструкцию в альбоме секции 1 и передаёт `construction_id` в строки работ бетона/арматуры (категории с `requires_construction=True`);
  - проверка «отклонение от плана без причины» обновлена с `422` на `201` (примечание необязательно по действующим правилам сервера), плюс передаётся `construction_id`;
  - проверка печатной формы ищет заголовок «О ВЫПОЛНЕННЫХ РАБОТАХ ЗА СМЕНУ»;
  - запросы KPI/записей цеха (`/api/rebar/shop/kpi`, `records`) получают явный период `2026-09-19…2026-10-16`, чтобы объём импортированного журнала не зависел от текущей даты.
- **`s02_refs_imports.py`, `s11_reports_center.py`**: ожидаемое число видов работ в справочнике `21 → 22` (сид добавил один недостающий вид работ по правилам РД).
- **`s04_daily_report.py`, `s06_forms_exports.py`**: создают реальные тестовые конструкции в альбомах секций и передают `construction_id` строкам с `requires_construction=True`. Проверка `work_place` в `s04` сравнивает префикс `"Секция 1"` (`startswith`), так как `location_label` дополняет место конкретной конструкцией/местом.
- **`s09_shop.py`**: запросы KPI, записей и экспорта цеха выполняются с `IMPORT_PERIOD` (фиксированный период импорта вместо «по сегодня») — проверяются те же суммы и количества записей.
- **`s13_infra_tasks.py`**: добавлена очистка созданного в тесте расписания отчётов (`DELETE /api/reports-center/schedules/{sid}`), чтобы фоновые задания расписания не влияли на последующие наборы.
- **`s16_signature_provider.py`**:
  - перед проверкой отчёта офисом тестовым строкам с `requires_construction=True` без марки проставляется существующая/созданная конструкция альбома (проверяемая логика подписей и RBAC не меняется);
  - миграция в подтесте Alembic выполняется до конкретной ревизии `601bd099daa6` (создающей таблицы подписей и колонки безопасности) и обратно с `dd3a2b3de951`, а не до `head` — так откат проверяет именно миграцию подписей, а не зависит от новых миграций модели проекта выше неё. Отдельно `alembic upgrade head` проверен на чистой БД.
- **`s22_assistant_llm.py`, `s25_ollama_autostart.py`**: опрос health-эндпоинта локального Ollama исправлен с несуществующего `/healthz` на фактический `/health` (тесты Ollama-клиента, не сервера приложения).
- **`s23_assistant_drafts.py`**: в черновик работы добавлен `section_id: 1` (обязательная привязка к месту/секции по новой модели).
- **`s24_assistant_reminders.py`**: вместо `datetime.now()` (naive local) используется `utcnow()` из `app.models` — те же функции `collect`/`dispatch`, согласованное с сервером время.
- **`s35_rollcall_confirm.py`**: добавлены `os.environ.setdefault("ENVIRONMENT", "development")` и тестовый `SECRET_KEY` до импорта `app` (скрипт запускается отдельным процессом вне `run_tests.sh`).
- **`s43_base_role.py`**: отправленному отчёту фикстуры перед проверкой прав базовой роли проставляются `construction_id` для строк с `requires_construction=True` (сами проверки RBAC роли не меняются).
- **`backend/app/rd/tests/`**: файлы не изменялись.

## 7. Добавленные тесты и результаты прогонов (Задачи 1–4)

Новые pytest-файлы в `backend/tests/`:
- `test_construction_taxonomy.py` (+ фикстура `fixtures/construction_marks.json` на 121 обозначение из 20 PDF) и `test_project_model_api.py` — классификатор, CRUD и RBAC (13 тестов);
- `test_project_model_seed.py` — сиды типов, категорий (`requires_construction` для бетона/арматуры) и правил на пустой БД;
- `test_work_location_labels.py` — форматирование `location_label` и наследование места;
- `test_report_place_construction.py` — 422/201 по месту и `requires_construction`, строки без конструкции и без альбома, сохранение черновика;
- `test_spec_aux_works.py` — перенос `spec_aux` в работы по правилам, объёмы и отсутствие ложных конструкций;
- `test_work_rows_enrichment.py` — обогащённые поля и фильтры `rd_work_rows`, `/api/dashboard/progress`, эндпоинты источников, миграция Excel-планов и `is_overlap`;
- `test_task4_real_pdfs.py` — сквозные проверки на реальных PDF: КЖ-04 (`spec_aux` → 4 работы 50,54 м³; 50,54 м³; 1073,26 м²; 2146,52 м² без конструкции), `034-КЖ-02` и таблицы закладных/муфт (нет конструкций `'1'`/`'—'`), НВК-04 (`work_quantities` → 47 позиций работ в `м`/`шт`/`м2`, `apply` 200).

Фактические результаты прогонов по Задачам 1–4 (на ветке `feature/project-model-taxonomy`):
- `bash scripts/run_tests.sh` — **44 набора, 3345 проверок успешно, 0 ошибок**, e2e **122/122** (0 ошибок), включая `s11_reports_center` (394/394), `s26_object_tree`, `s27_work_location`.
- `cd backend && pytest app/rd/tests -q` — **136 passed** (434 с). Все файлы `app/rd/tests/` неизменны.
- Все 8 новых pytest-файлов в `backend/tests/` одним прогоном на финальном коде Задачи 4 — **34 passed** (13,6 с).
- Alembic: `alembic heads` → единственный head `b8d4e2f6c9a1`; `alembic upgrade head` на чистой SQLite-БД проходит, набор таблиц совпадает с `Base.metadata`.
