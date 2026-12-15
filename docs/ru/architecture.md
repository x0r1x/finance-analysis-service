# Архитектура

[English](../en/architecture.md)

Дерево каталогов и есть слои. `adapters` говорит с HTTP, Redis, object store, билдером и серверами моделей. `application` — сценарии (`FasService`, анализы, глоссарий, конвейер привязки). `domain` держит правила, которым не нужен ввод-вывод. Правила аудита лежат в `plugins/rules`.

Запрос входит в `adapters/api`. Маршрут проверяет идентификаторы и отображает ошибки, затем вызывает сервис приложения.

## Связи понятий

Типы отношений понятий объявлены в `finance_analysis.domain.model_types.relations` и проверяются при сборке пакета глоссария. Рёбра записаны на понятии. `relation_targets` читает запись. `GlossaryPackage.semantic_targets` читает симметрию и обратный тип, не дописывая рёбра. Расчёт не обходит все связи: `Concept.targets_for` отдаёт цели только того режима, который реестр включил, и только по записанным рёбрам. Подстановка и агрегация выключены у всех типов. Сверка включена у `composed_of` и питает проекцию для аудита и голос `lf.identity`. `related_to` в эти режимы не входит. `transitive` замыкание не строит. Формулы показателей по-прежнему живут в `configs/metrics/`. Подробности и таблица типов — в [глоссарии](glossary.md).

## Хранилище

Один бэкенд на процесс. Задан `FAS_S3_BUCKET` — процесс пишет в S3. Иначе он пишет в каталог `FAS_DATA_DIR`. Перехода с одного на другой нет. `fas storage sync` копирует между двумя URL.

Файлы книги — неизменяемый Parquet в `books/{job_id}/{build_key}/`. Производные таблицы одной позиции журнала лежат в `derived/{derive_key}/`. Голова книги указывает текущие `build_key`, `state_seq` и `derive_key`.

## Redis и воркеры

Redis обязателен. В нём блокировки, журнал операций, ключи идемпотентности и очереди Taskiq. Процесс API эти очереди не исполняет.

Эти пять процессов — дети `fas-api` в контейнере `finance-analysis`:

| Процесс | Команда |
| --- | --- |
| interactive | `fas-worker --queue fas:interactive` |
| glossary | `fas-worker --queue fas:glossary` |
| batch | `fas-worker --queue fas:batch` |
| maintenance | `fas-worker --queue fas:maintenance` |
| scheduler | `fas-scheduler` |

Код регистрирует расписание на двух из этих очередей. `fas:batch` считает кластеры непривязанных строк, разбор глоссария и перекалибровку. `fas:maintenance` уплотняет примеры, убирает недописанные сборки и сверяет операции. Полезная нагрузка `fas.run` называет свою очередь или попадает в `fas:interactive`. Переход глоссария (`glossary.validate`) исполняет воркер `fas:glossary`. Подбор сопоставления `mapping.infer` и полный анализ (`analysis.full`, `type: full`) исполняет воркер `fas:interactive`. Остальные анализы, которые отвечают `202` (audit, ratios, impact), по-прежнему остаются в процессе API. Compose ставит `FAS_EMBEDDED_WORKERS=true`, чтобы `fas-api` поднимал этих воркеров; без этого запускайте `fas-worker --queue fas:interactive` сами. Краш mid-flight у `analysis.full` завершает операцию failed/cancelled; клиент повторяет новым `type: full` (`analysis` не идемпотентен). См. [анализы](analyses.md) и [настройки](settings.md).

## Движок запросов

Wren — внутрипроцессный DuckDB поверх Parquet книги. В Compose отдельного сервиса Wren нет. Series, slice и expression идут через него. DuckDB возвращает суммы. Коэффициенты после этого считает Python `Decimal`.

Серверы моделей — необязательные HTTP-зависимости (`EMBED_BASE_URL`, `RERANK_BASE_URL`, `CLM_BASE_URL`, `LLM_BASE_URL`). Если все четыре пустые, привязка остаётся лексической.

Схема слоёв, раскладка на диске и классы очередей — в [design-v0.23.md](../design-v0.23.md) §8, §9 и §10.
