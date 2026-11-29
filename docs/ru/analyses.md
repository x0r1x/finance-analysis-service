# Анализы

[English](../en/analyses.md)

`POST /v1/books/{job_id}/analyses` принимает `type` `audit`, `ratios`, `impact` или `full`. Другое значение — `400`. Непустой `include` — `400` (`поле include не принимается`). `include: null` игнорируется.

`audit` и `ratios` ждут в пределах синхронного дедлайна (`SYNC_DEADLINE_MS` и `LOAD_SYNC_SEC` у HTTP-вызова). `ratios` и `impact` также возвращают `202`, если в книге периодов больше, чем `SYNC_MAX_PERIODS`, или если `async` равен true. `full` всегда возвращает `202` с `op_id`. Прогон — задача Taskiq в очереди `fas:interactive` (`stage: analysis.full`), поэтому нужен `fas-worker` для этой очереди: отдельный процесс или дети `fas-api` при `FAS_EMBEDDED_WORKERS=true` (Compose ставит `true`). `audit`, `ratios` и `impact`, которые отвечают `202`, по-прежнему выполняются в процессе API.

При постановке в `stage_args` фиксируются `build_key`, `state_seq`, `derive_key` и `analysis_semantic_model`. Воркер собирает Target из этого снимка, а не из живой головы книги. Если воркер падает mid-`analysis.full`, операция завершается failed или cancelled по существующим правилам runner. Клиент ставит новый `type: full`. Автоматического безопасного продолжения нет (`analysis` не в `_IDEMPOTENT`).

`render` — `json` или `md`. Он выбирает формат отчёта, который сохраняется вместе с результатом. Метрики `full` по умолчанию, когда ключ `metrics` не передан, — только `dscr`.

## Три формы запроса full

Нет ключа `metrics` — в отчёт входят DSCR и аудит. DSCR может быть `input_absent`. Находки полные, если нет ключа `rules` и scope пустой:

```json
{"type":"full","render":"json"}
```

Явный список считает аудит и этот набор:

```json
{"type":"full","metrics":["icr","dscr"]}
```

Нет ключа `rules` — все правила. Пустой список не гоняет ни одного, и `findings_complete` тогда false:

```json
{"type":"full","rules":[]}
```

Непустой `scope` режет находки, признак false. Пустой список в scope нормализация выбрасывает:

```json
{"type":"full","scope":{"sheets":["PF Model"]}}
```

`target` добавляет impact и сам по себе признак не снимает:

```json
{"type":"full","target":{"cell_id":"S!A1"}}
```

`GET /findings` и карточка отпечатка берут один источник на этой сборке и `state_seq`: последний succeeded `audit`, либо последний succeeded `full` с `findings_complete` true. Побеждает больший `analysis_id`. Частичный `full`, `ratios` и `impact` источником не становятся. Нет такого отчёта — `404`, код `no_audit`, подсказка по-прежнему `{"type": "audit"}`.

`total_debt` — запас на дату: долгосрочные и краткосрочные заемные средства плюс обязательство по аренде (строки 1410 и 1510 плюс ФСБУ 25 / IFRS 16). Это не коэффициент. Имя передают в `metrics`. Поля профиля: `debt_standard` (`ras`, `ifrs`, `gaap`, по умолчанию `ras`) и `include_operating_lease_liability` (по умолчанию включено, только US GAAP). Нет источника аренды — статус `not_computed`, а не сумма одних заемных средств. Для корпоративной книги показатель необязательный. Проектное финансирование его не считает.

Показатель каталога `ncf` — интервальная сумма сальдо текущих, инвестиционных и финансовых потоков. [ncf.md](../ncf.md) описывает чистый денежный поток за период: приток минус отток. Это не остаток денег и не `project_fcf`.

## Что делает каждый type

`audit` гоняет выбранные правила. Нет ключа `rules` — гоняются все. Пустой список `rules` не гоняет ни одного. В `result_data.formula_origin` — пометки формул по графу ссылок. Неоднозначная основная привязка в `inputs` помечена `confirmed: false` и в текст отчёта входит как неподтверждённый вход. Подстановка 4123 входит в `inputs` как `interest_paid`; у щита FCFF источник `paid_interest`. `graph_available` — файл `graph_links` загружен. `graph_truncation_free` — файл загружен и обрезанных ссылок этой сборки нет. `physical_lineage_complete` истинен только при обоих; это не полный физический граф и не доказательство, что разбор нашёл каждую зависимость Excel. `truncated_links` считает обрезанный диапазон, note «graph_links не загружен» — файла не было. Публикация всегда пишет `graph_links`, в том числе пустой: пустой файл проходит обе проверки. Файла нет только у старой сборки или если запись не удалась.

`ratios` требует непустой список `metrics`. Допустимые имена — массив `metrics` в `GET /v1/capabilities`. При уверенном основном типе в `result_data.book_rows` — цитаты строк среза типа (`cited` / `absent` / `ambiguous` + `observations`). Контракт: `adapters/storage/schemas/book_rows.json` (`book_rows@1.0`). Поля `formula_origin` у `ratios` нет: находки этого типа не про шаблон формулы.

`impact` строит трассу одной цели. `target` — это `cell_id`, `row_key` или `concept`. `direction` — `precedents` или `dependents`. Пропущенный `depth` берёт значение по умолчанию.

`full` считает коэффициенты, затем аудит, затем impact, если передан `target`. В `result_data` есть `formula_origin`, как у аудита.

`POST /v1/books/{job_id}:compare` — не тип анализа. Он сравнивает две сборки, два сохранённых сценария или две книги (`other.job_id`). Разницу метрик между случаями не считает.

## Отчёт и находки

`GET /v1/books/{job_id}/analyses/{analysis_id}/report?format=json|md` рисует сохранённый `result.json`. Повторное чтение того же результата побайтно совпадает. `GET` не пересчитывает и модель не вызывает.

`GET /v1/books/{job_id}/findings` читает источник из раздела «Три формы запроса full» на сборке `build_key` или на текущей голове, если `build_key` не передан. `rule`, `severity` и `finding_kind` задаются через запятую (`finding_kind` ∈ `error|warning|methodology|insufficient_data|ambiguity`). `concept` оставляет находки строк, привязанных к этому понятию. `page_size` по умолчанию 50.

`GET /v1/books/{job_id}/findings/{fingerprint}` поясняет одну находку и трассирует её граф формул. `direction` по умолчанию `precedents`. Отпечаток со старой сборки требует `build_key` этой сборки, иначе поиск идёт по текущей голове и возвращает `404`.

Коды правил, формулы коэффициентов и форма находки — в [design-v0.23.md](../design-v0.23.md) §6.
