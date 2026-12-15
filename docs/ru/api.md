# API

[English](../en/api.md)

Ниже маршруты, которые зарегистрированы в `adapters/api`. Поля тел сюда не скопированы. Они в [design-v0.23.md](../design-v0.23.md) §3, а живая карточка аргументов — `GET /v1/capabilities`.

`X-User-Id` и `X-Client-Id` называют актора. FAS их не проверяет — и в проде тоже (только квоты, аудит и идемпотентность). Привилегированная запись в глоссарий — через опциональный `FAS_ADMIN_TOKEN` / `X-Admin-Token`; прод может требовать токен при старте через `FAS_REQUIRE_ADMIN_TOKEN` (см. [настройки](settings.md#периметр-auth-prod)). `POST` несёт `Idempotency-Key`. Работа, которая не уложилась в синхронный дедлайн, возвращает `202` и операцию. Дальше `GET /v1/operations/{op_id}` или, при включённом `SSE_ENABLED`, `GET /v1/operations/{op_id}/events` (`text/event-stream`).

Публичный контракт единиц/размерностей: [dimensions.md](../dimensions.md) (`configs/dimensions.yaml`; правила аудита `dimension_mismatch` / `pricing_basis_mismatch` уже действуют). Цитаты строк типа в `result_data.book_rows`: JSON Schema `src/finance_analysis/adapters/storage/schemas/book_rows.json` (`book_rows@1.0`).

## Процесс

- `GET /health/live` — процесс жив.
- `GET /health/ready` — Redis и хранилище отвечают.
- `GET /metrics` — текст Prometheus.
- `GET /v1/capabilities` — `fas_version`, `phase` (`"4"`), хранилище, правила, метрики, понятия, renderers (`json`, `md`), problems и `tools[]`.

У каждого tool есть `name`, `description`, `method`, `path`, `parameters`, `in` и `strict`. `parameters` — JSON Schema. `in` говорит, куда класть аргумент: `path`, `query` или `body`. Клиент выкидывает null, подставляет `job_id` из своей сессии в путь и раскладывает остальные аргументы по `in`. Только у `evaluate_expression` поле `strict: false`. Шестнадцать имён: `get_book`, `get_coverage`, `get_mapping`, `get_semantics`, `resolve_periods`, `get_series`, `get_slice`, `evaluate_expression`, `run_analysis`, `list_findings`, `explain_finding`, `compare`, `submit_decisions`, `get_report`, `get_operation`, `resolve_concept`.

## Книга

`{job_id}` — задача билдера.

- `POST /v1/books/{job_id}:load` — загрузить книгу из билдера.
- `GET /v1/books/{job_id}` — голова, сводка покрытия, предупреждения.
- `GET /v1/books/{job_id}/builds` и `GET /v1/books/{job_id}/builds/{build_key}` — история сборок и одна сборка.
- `GET /v1/books/{job_id}/mapping` — строки привязки. Query: `status`, `concept`, `importance`, `q`. `counts` считаются до фильтра.
- `GET /v1/books/{job_id}/semantics` — знаки, фазы и остальные семантические строки.
- `GET /v1/books/{job_id}/coverage` — покрытие понятиями.
- `GET /v1/books/{job_id}/questions` — открытые вопросы этой книги.
- `POST /v1/books/{job_id}/series` — значения по периодам. Хотя бы один из `row_keys`, `binding_keys`, `concepts` непустой.
- `POST /v1/books/{job_id}/slice` — срез куба. Единственное измерение времени — `period_start`.
- `POST /v1/books/{job_id}/expression` — выражение по привязкам строк.
- `POST /v1/books/{job_id}/periods:resolve` — периоды по фразе.
- `GET /v1/books/{job_id}/decisions` и `POST /v1/books/{job_id}/decisions` — чтение и запись журнала.
- `POST /v1/books/{job_id}/mapping:infer` — пересчитать inferred-привязку. Ответ `202`.
- `GET /v1/books/{job_id}/metrics/{metric_id}/trace` — read-only трассировка входа metric → concept → binding → cell (фаза 4). Query: `variant`. Нет `dim_row` / `fact_observation` → `412`. `graph_available` — файл `graph_links` загружен. `graph_truncation_free` — файл загружен и у этой сборки нет обрезанной ссылки. `physical_lineage_complete` истинен только при обоих. Пустой опубликованный `graph_links` проходит эти две проверки. Это не доказательство, что разбор нашёл каждую зависимость Excel. Шаги — входы, которые взял расчёт: один член `one_of`, фактический запасной путь и уплаченные проценты FCFF как `interest_paid`.

Контракт этого ответа — `meta_layer_graphs@2.0`, файл `src/finance_analysis/domain/calculation/cashflow/contracts/meta_layer_graphs.json`. Это MAJOR к закрытой схеме 1.0. [SemVer](https://semver.org/) поднимает мажор, когда публичный контракт меняется несовместимо. У `metricTrace` стоит `additionalProperties: false`: [JSON Schema](https://json-schema.org/understanding-json-schema/reference/object) таким ключом отвергает имя, которого нет в `properties`. Схема 1.0 поэтому не принимает тело с `graph_available` и `graph_truncation_free`. Сервер эти поля шлёт. В `required` их нет: свойство вне `required` можно опустить, и схема 2.0 принимает тело без них. Клиент со схемой этого релиза читает и старый, и новый ответ. Клиент со своей копией схемы 1.0 новый ответ отвергнет. Отдельного журнала изменений API в репозитории нет: эта запись и есть журнал. Потребители схемы в репозитории — `validate_metric_trace_document` в том же процессе, что собирает ответ, маршрут trace и тесты. CLI эту схему не читает. `formula_origin` ею не описан.

### Профиль остатков денежных средств

`GET /v1/books/{job_id}/cash-balance-profile` возвращает минимальный опубликованный остаток,
глубину кассового провала и цитаты ячеек. Схема ответа `200`:
[`cash_balance_profile@1.0`](../../src/finance_analysis/domain/catalog/contracts/cash_balance_profile.json).
`partial` означает, что есть пропуски в окне; `insufficient_data` означает отсутствие
подтверждённого расчёта; `selection_required` возвращает ряды, из которых нужно выбрать.
Денежные значения передаются десятичными строками в масштабе книги.

## Анализы

- `POST /v1/books/{job_id}/analyses` — `type` равен `audit`, `ratios`, `impact` или `full`. См. [анализы](analyses.md): три формы запроса `full` и правило источника находок — в подразделе «Три формы запроса full».
- `GET /v1/books/{job_id}/analyses` и `GET /v1/books/{job_id}/analyses/{analysis_id}` — список и один сохранённый анализ.
- `GET /v1/books/{job_id}/analyses/{analysis_id}/report?format=json|md` — отдать сохранённый результат.
- `GET /v1/books/{job_id}/analyses/{analysis_id}/traces` — список улик расчёта этого анализа. Книга и анализ сверяются так же, как `GET` анализа. Подтверждённый указатель (`committed`) даёт `execution_id`, `evidence_id`, `metric` и `branch_trace`. Список описывает только представление по умолчанию: `evidence_id` в нём — идентификатор заглушки. Согласованный `GET` той же `execution_id` может вернуть другой `evidence_id` книги. Нового поля у списка нет. Указатель `pending_object`, `pending_retention` или `pending_commit` входит в список только как `execution_id` и `publication`, без тела: объект ещё не опубликован ([transactional outbox](https://microservices.io/patterns/data/transactional-outbox.html)).
- `GET /v1/books/{job_id}/analyses/{analysis_id}/traces/{execution_id}` — одна подтверждённая улика: `branch_trace` и `trace`. `branch_trace` равен `complete`, только если в сохранённой улике есть `branch_id` и фактические входы. Иначе `incomplete`: у родителя есть формула и результаты периодов, полного следа ветви нет, и цепь не выдаётся за прогон каждого узла. `evidence_complete` лежит внутри `trace` и говорит другое: хвост ячеек влез в предел. У родителя `evidence_complete` может быть истинен, а `branch_trace` — `incomplete`. Нет строки указателя — `404`, подробность `след не найден`. Незавершённый указатель — `404`, подробность `след не опубликован`, в проблеме есть `publication`, объект не читается. Это не `GET /v1/books/{job_id}/metrics/{metric_id}/trace` и не схема `metricTrace` / `meta_layer_graphs@2.0`. Тот же URL отдаёт полную книгу LLCR, только если `Accept` предпочитает `application/vnd.fas.analysis-trace.llcr+json` старому `application/json` и `*/*` ([согласование содержимого](https://www.rfc-editor.org/rfc/rfc9110#name-content-negotiation)). Без этого запроса тело прежнее: заглушка `evidence_not_supported`. [SemVer](https://semver.org/): представление по умолчанию не меняется, это не скрытый мажор текущего тела и не мажор `metricTrace`.
- `GET /v1/books/{job_id}/findings` — находки последнего аудита. Query: `build_key`, `rule`, `severity`, `finding_kind`, `concept`, `page_size`, `page_token`.
- `GET /v1/books/{job_id}/findings/{fingerprint}` — одна находка и трасса. Query: `build_key`, `direction` (`precedents` или `dependents`), `depth`.
- `POST /v1/books/{job_id}:compare` — две сборки, два сценария или две книги.

## Операции

- `GET /v1/operations` — список. Query: `kind`, `job_id`, `status`.
- `GET /v1/operations/{op_id}` — одна операция. `progress` — число, позиция стадии конвейера, не доля работы; `stage` может отсутствовать ([design-v0.23.md](../design-v0.23.md) §3.2, модель `Operation`). `wait_ms` ждёт завершения.
- `GET /v1/operations/{op_id}/events` — поток событий только на этом пути.
- `POST /v1/operations/{op_id}:cancel` — отменить операцию в `queued` или `running`.

## Глоссарий и профили

Маршруты глоссария перечислены в [глоссарии](glossary.md). Профили:

- `GET /v1/profiles`
- `GET /v1/profiles/{profile}`
- `PUT /v1/profiles/{profile}` — при заданном `FAS_ADMIN_TOKEN` нужен `X-Admin-Token` (как у привилегированной записи глоссария).
