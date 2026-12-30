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

Ни одна проверка не удалена и не переведена на заведомо ложный результат. Все правки — адаптация фикстур к новым бизнес-правилам либо устранение зависимости от календарной даты/окружения. Полный список затронутых старых файлов проверен по `git diff --name-only a80690d -- scripts/ backend/tests/ backend/app/rd/tests/ e2e/` (остальные изменённые файлы в `backend/tests/` — новые тесты задач 1–4, `e2e/` и `backend/app/rd/tests/` не менялись):

- **`scripts/run_tests.sh`**: экспорт `VELES_TEST_MODE=1`, `ENVIRONMENT=development` (если не задан) и генерация тестового `SECRET_KEY` (`openssl rand`), чтобы клиентские наборы, импортирующие `app.*` напрямую, не зависели от production-окружения хоста. Сами наборы, порядок их запуска и критерии прохождения не менялись.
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
  - команда Alembic вызывается как `[sys.executable, "-m", "alembic"]`, а не жёстким путём `backend/.venv/bin/alembic` — иначе проверка падала в CI, где зависимости установлены в системный Python без `backend/.venv` (`FileNotFoundError`);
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

## 8. Интерфейс, каскад прораба и фильтры (Задача 5)

- **Группировка работ (`frontend/src/components/groupedWorkRows.js`, `GroupedWorkTable.jsx`)**:
  - нормализация и `rd_work` (`/api/dashboard/progress`), и позиций карточки альбома (`boq`);
  - иерархия «Категория работ → Тип конструкции → Семейство (`family_key`) → строки (Марка)»; отдельная ветка в конце — «По месту (без конструкции) → Место (`location_label` или «Место не указано») → Вид работ»; армирование без марки собирается в ветку «Без указания марки»;
  - подытоги считаются **строго по каждой единице измерения отдельно** (`byUnit`: план / факт / остаток) — м³, м², м и кг не складываются; `%` показывается только при одной единице в группе как `факт / план × 100` (взвешенный, а не среднее процентов);
  - раскрытие/сворачивание групп с кнопками «Развернуть все» / «Свернуть все» и `aria-expanded` на строках групп; мобильный вид через `useMobileWorkflow()` — карточки групп без горизонтальной прокрутки.
  - unit-тест `groupedWorkRows.test.js` (`node:test`) — 4 проверки (несмешение единиц, ветка по месту, взвешенный процент, семейство/тип).
- **Место работы и выбор конструкции**:
  - `LocationSelect.jsx` — поиск по дереву `/api/work-locations/tree` (до 15 совпадений с бейджем вида места), отображение `location_label`, чипы последних 5 выбранных мест в `localStorage`; возвращает `(location_id, locationObj)`;
  - `ConstructionCascader` в `AlbumConstructions.jsx` — каскад «Тип конструкции → Семейство → Марка» с поиском по чистой марке и подписью `марка — короткое наименование`; выбор подставляет место конструкции;
  - `ConstructionList` дополнен бейджем группы, колонкой «Тип / семейство» и блоком «Работы: план / факт» (раздельно по единицам); форма конструкции позволяет задать тип из справочника и место через `LocationSelect`.
- **Сменный отчёт прораба (`DailyReport.jsx`)**:
  - обязательность конструкции проверяется по признаку вида работ `requires_construction` (`wt.requires_construction`, для каталога — серверное поле из `site_catalog.catalog`), а не по наличию строк в альбоме; для `requires_construction=False` каскад помечен необязательным и не блокирует сохранение;
  - добавлены `LocationSelect` в строку работы и `location_id` в `MaterialModal` (по умолчанию наследуется от места связанной работы). Поле `location_id` входит в `payload()` и проходит офлайн-очередь PWA без потерь (`src/offline/queue.js` сохраняет `op.body` целиком в IndexedDB);
  - в модальном окне работы добавлены чипы фильтра по категориям работ.
- **«Ход работ» (`Progress.jsx`)**: клиентские фильтры (секция, категория, тип конструкции, альбом, поиск) с очисткой строятся по полному `rd_work`, поэтому списки опций не схлопываются; KPI по парам `(категория работ, единица измерения)` без склейки единиц; иерархическая таблица работ; сохранены сводные KPI и таблицы арматуры/цеха и «Альбомы РД».
- **«Конструкции и альбомы» (`Structure.jsx`)**:
  - переключатель «По альбомам РД» / «По местам»: режим «По альбомам РД» использует прежнее дерево `/api/object-tree` (не изменено); режим «По местам» загружает `/api/work-locations/tree` с поиском и CRUD мест (`LocationForm`) и отдельным блоком-ссылками «Альбомы РД (документы-источники)»;
  - обзор альбома: плашка «Источник проектных объёмов» с шифром/ревизией и кнопкой скачивания PDF, раздельные сворачиваемые блоки «Работы (проект / факт)» и «Материалы (потребность / расход)» — склейки материалов с работами в `MaterialHistory` больше нет;
  - вкладка «Работы»: фильтры по категории/типу/тексту, переключатель «Свод по видам работ» / «Детализация работ по конструкциям» (`GroupedWorkTable`), кнопка «Источники» с модальным списком вкладов `quantity_sources` (бейдж «пересечение, не суммируется» для `is_overlap`); в форме позиции доступен выбор места `location_id` (для `AlbumWorkItemIn` на бэкенде добавлено поле `location_id`); позиции `origin='excel'` редактируются и удаляются через правки;
  - вкладка «Конструкции»: группировка `<details>` «Тип → Семейство → марки» с планом/фактом работ и отдельный блок ручных групп.
- **Справочники (`Refs.jsx`)**: у категорий видов работ редактируются `code`, `sort_order` и признак `requires_construction`; в сайдбар добавлены разделы «Типы конструкций» и «Правила переноса РД в работы» (CRUD через `/api/construction-types` и `/api/rd-work-rules` с серверным `EDIT_REF_ROLES` и страничным ограничением `pageAccess` — инженер ПТО и администратор; прораб страницу `/refs` не открывает). Доступ прораба к чтению типов и конструкций сохранён в модальном окне отчёта через `report_catalog`.
- **Импорт РД (`RdAlbumApply.jsx`)**: добавлен выбор `default_location_id` через `LocationSelect` (загружается из сохранённых опций `work-options` и передаётся в `preview`/`apply`), чтобы работы `requires_construction=False` сразу получали место выполнения.

## 9. Сквозная проверка миграции и регрессия (Задача 6)

### 9.1. Сценарий «снимок ДО / ПОСЛЕ» на копии БД с фактами

Скрипт: `scripts/verify_project_model_migration.py` (запуск: `backend/.venv/bin/python scripts/verify_project_model_migration.py --json /tmp/task6_migration.json`). Боевая и исходная тестовая БД не изменяются: копия создаётся через `sqlite3.Connection.backup()` во временный каталог, RD-хранилище изолировано через `RD_DATA_DIR`.

Источник копии — `backend/data/test_veles.db` (рабочая тестовая БД с наполненными данными: 154 строки `work_facts`, Excel-факты и планы, 20 позиций `album_work_items`, 6 позиций `album_material_items`, 16 конструкций, 23 альбома). Дополнительно на отдельном новом альбоме внутри копии выполнен реальный разбор и перенос PDF КЖ-44 (`2026.11.19 АГА02-03226-001-КЖ-44-РД-РЕВ00.pdf`, подтверждённые инженером строки спецификаций) и проверка пересечения PDF+Excel.

Результаты снимка «ДО → ПОСЛЕ» (`init_db()` → `ensure_project_model()` → `migrate_excel_plans()`):

- **Факты `work_facts`**: количество **154 → 154** (дельта **0**), сумма `volume` по всем строкам **11 604,195 → 11 604,195** (дельта **0,0**). Совпадение точное по каждой единице измерения и по каждой паре `(work_type_id, unit_id)`:
  - `м³` (`unit_id=1`): 56 строк / 4 556,96 м³ → 56 / 4 556,96 м³;
  - `м²` (`unit_id=2`): 61 строка / 4 992,5 м² → 61 / 4 992,5 м²;
  - `м.п.` (`unit_id=3`): 8 строк / 750,21 м.п. → 8 / 750,21 м.п.;
  - `т` (`unit_id=4`): 19 строк / 481,575 т → 19 / 481,575 т;
  - `кг` (`unit_id=5`): 10 строк / 822,95 кг → 10 / 822,95 кг.
- **Факты из Excel (`excel_history_rows` со `stream LIKE '%fact%'` и `is_excluded=0`)**: `concrete_fact` — **1 строка / 28,0 → 1 / 28,0** (дельта 0).
- **Материалы плана (`album_material_items`)**: `м³` (`unit_id=1`) — **2 позиции / 89,5 м³ → 2 / 89,5 м³**, `кг` (`unit_id=5`) — **4 / 61,0 кг → 4 / 61,0 кг** (дельта 0).
- **План работ (`album_work_items`)**: предсуществующие 20 позиций:
  - ни одна позиция с `origin != 'excel'` не изменила `planned_volume` и не удалена (0 изменений);
  - позиции `origin='excel'` (2 позиции после миграции) в точности равны сумме своих вкладов `quantity_sources` с `origin='excel'` и `is_overlap=False` (0 расхождений формулы). Первый прогон миграции Excel вернул `{migrated: 3, overlaps: 0, created_items: 2}` (3 строки Excel-плана из 20 позиций альбома связаны источниками, 2 новые позиции `origin='excel'` созданы вместо плоской склейки), повторный — `created_items: 0`.
- **Идемпотентность миграции и сидов**: повторный прогон `init_db()`/`ensure_project_model()`/`migrate_excel_plans()` даёт **полностью идентичные количества строк во всех контрольных таблицах** (`work_facts`: 154, `album_constructions`: 16, `album_work_items`: 22, `album_material_items`: 6, `quantity_sources`: 6, `construction_types`: 12, `rd_work_rules`: 8, `work_type_categories`: 15) и те же суммы.
- **Повторный перенос PDF (идемпотентность `apply`)**: первый перенос ревизии КЖ-44 выполнил `{create: 140}`; на чистом альбоме после него — 23 конструкции, 44 позиции работ (23 позиции в `м³` суммарно 579,17 м³ и 21 позиция в `т` суммарно 239,21066 т), 73 позиции материалов. Повторный `prepare` с теми же опциями вернул **`already_applied: True`, `can_apply: False`, 0 строк к изменению (`non_skip_rows: 0`)**; повторный цикл сидов/миграций и третий `preview` сохранили снимок альбома полностью неизменным (`repeat_identical: True`, `third_preview_already_applied: True`).
- **Проверка отсутствия задвоения при пересечении PDF+Excel**: в PDF-альбом на позицию с планом **8,68 м³** добавлена Excel-строка плана `concrete_plan` на **1 000,0 м³** с тем же `(work_type_id, construction_id)`. После `migrate_excel_plans()`:
  - создан ровно 1 вклад `quantity_sources` (`is_overlap=True`, `overlaps: 1` в отчёте миграции, `created_items: 0`);
  - `planned_volume` PDF-позиции остался **8,68 м³ → 8,68 м³** (не завышен, пересечение не суммируется);
  - повторный `migrate_excel_plans()` вернул `created_items: 0` и оставил число строк `quantity_sources` неизменным.
- Итог сценария: **OK** (код возврата 0).

### 9.2. Итоговые результаты прогонов на финальном коде (Задачи 1–6)

Все наборы запускались последовательно на коммитах `76f513e` + правки бэкенда Задачи 5/6 перед коммитом Задачи 6, без параллельных прогонов на одном порту/БД:

- **`bash scripts/run_tests.sh`** (полный регрессионный набор с сервером на порту 8001 и БД `backend/data/test_veles.db`): **44 набора, 3 345 проверок успешно, 0 ошибок**; сквозной `e2e` (`scripts/smoke.py`) — **122 успешно, 0 ошибок (122/122)**, код возврата **0** (время ~4 мин 51 с; лог `/tmp/task6_run_tests.log`).
- **`cd backend && pytest app/rd/tests -q`** (с `ENVIRONMENT=development` и тестовым `SECRET_KEY`): **136 passed** за 432,92 с, код возврата **0**. Файлы `app/rd/tests/` относительно базового `a80690d` **не изменялись** (`git diff` пуст).
- **8 новых pytest-файлов модели проекта** в `backend/tests/` одним прогоном: **34 passed** за 13,54 с, код возврата **0** (`test_construction_taxonomy.py`, `test_project_model_api.py`, `test_project_model_seed.py`, `test_work_location_labels.py`, `test_report_place_construction.py`, `test_spec_aux_works.py`, `test_work_rows_enrichment.py`, `test_task4_real_pdfs.py`).
- **JS unit-тесты фронтенда** (`node --test` по 8 файлам: 7 существующих `albumProgressView.test.js`, `albumTotals.test.js`, `rdWorkAssignments.test.js`, `reportLocationTree.test.js`, `dailyHeadcountGroups.test.js`, `rdRowFields.test.js`, `rdUpload.test.js` + новый `groupedWorkRows.test.js`): **23 passed, 0 failed**.
- **Сборка фронтенда**: `cd frontend && npm run build` — успешно (~2,5 с, Vite production build). Статически дополнительно проверено, что все JSX-импорты/объявления компонентов в изменённых файлах существуют (исключён риск ReferenceError в рантайме).
- **Alembic**: `alembic heads` → единственный head **`b8d4e2f6c9a1`**; `alembic upgrade head` на чистой SQLite-БД проходит до `b8d4e2f6c9a1` без ошибок.
- **Скрипт сквозной миграции**: `scripts/verify_project_model_migration.py` — **ИТОГ: OK** (код возврата 0), подробности в разделе 9.1.

Ограничения проверки: визуальный рендер новых экранов в реальном браузере после доработок Задачи 5 отдельно не снимался (проверены сборка Vite, разрешение JSX-импортов, unit-тесты чистой логики группировки и существующие браузерные/серверные наборы); PostgreSQL-прогон `alembic upgrade head` локально не выполнялся (проверен SQLite; CI workflow репозитория запускается после `git push`).
