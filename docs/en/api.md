# API

[Русский](../ru/api.md)

Routes below are the ones registered in `adapters/api`. A field-by-field body is not copied here. It lives in [design-v0.23.md](../design-v0.23.md) §3, and the live argument card is `GET /v1/capabilities`.

`X-User-Id` and `X-Client-Id` name the actor. FAS does not authenticate them — not even in production (quotas, audit, and idempotency only). Privileged glossary writes use optional `FAS_ADMIN_TOKEN` / `X-Admin-Token`; prod can require the token at startup via `FAS_REQUIRE_ADMIN_TOKEN` (see [settings](settings.md#auth-perimeter-prod)). A `POST` carries `Idempotency-Key`. Work that does not finish inside the sync deadline returns `202` plus an operation. Poll `GET /v1/operations/{op_id}`, or read `GET /v1/operations/{op_id}/events` (`text/event-stream`) when `SSE_ENABLED` is on.

Public units/dimensions contract: [dimensions.md](../dimensions.md) (`configs/dimensions.yaml`; audit rules `dimension_mismatch` / `pricing_basis_mismatch` already enforce). Type-citation payload `result_data.book_rows`: JSON Schema `src/finance_analysis/adapters/storage/schemas/book_rows.json` (`book_rows@1.0`).

## Process

- `GET /health/live` — the process is up.
- `GET /health/ready` — Redis and storage answer.
- `GET /metrics` — Prometheus text.
- `GET /v1/capabilities` — `fas_version`, `phase` (`"4"`), storage, rules, metrics, concepts, renderers (`json`, `md`), problems, and `tools[]`.

Each tool has `name`, `description`, `method`, `path`, `parameters`, `in`, and `strict`. `parameters` is a JSON Schema. `in` says where each argument goes: `path`, `query`, or `body`. The client drops nulls, substitutes `job_id` from its own session into the path, and splits the remaining arguments by `in`. `evaluate_expression` is the only tool with `strict: false`. The sixteen names are `get_book`, `get_coverage`, `get_mapping`, `get_semantics`, `resolve_periods`, `get_series`, `get_slice`, `evaluate_expression`, `run_analysis`, `list_findings`, `explain_finding`, `compare`, `submit_decisions`, `get_report`, `get_operation`, `resolve_concept`.

## Book

`{job_id}` is the builder job.

- `POST /v1/books/{job_id}:load` — load the book from the builder.
- `GET /v1/books/{job_id}` — head, coverage summary, warnings.
- `GET /v1/books/{job_id}/builds` and `GET /v1/books/{job_id}/builds/{build_key}` — build history and one build.
- `GET /v1/books/{job_id}/mapping` — binding rows. Query: `status`, `concept`, `importance`, `q`. `counts` are taken before the filter.
- `GET /v1/books/{job_id}/semantics` — signs, phases, and the other semantic rows.
- `GET /v1/books/{job_id}/coverage` — concept coverage.
- `GET /v1/books/{job_id}/questions` — open questions for this book.
- `POST /v1/books/{job_id}/series` — values by period. One of `row_keys`, `binding_keys`, `concepts` must be non-empty.
- `POST /v1/books/{job_id}/slice` — a cube slice. The only time dimension is `period_start`.
- `POST /v1/books/{job_id}/expression` — an expression over row bindings.
- `POST /v1/books/{job_id}/periods:resolve` — periods for a phrase.
- `GET /v1/books/{job_id}/decisions` and `POST /v1/books/{job_id}/decisions` — read and append the journal.
- `POST /v1/books/{job_id}/mapping:infer` — rebuild the inferred mapping. Returns `202`.
- `GET /v1/books/{job_id}/metrics/{metric_id}/trace` — read-only metric-input → concept → binding → cell trace (meta-layer phase 4). Query: `variant`. Missing `dim_row` / `fact_observation` → `412`. `graph_available` means the `graph_links` file is loaded. `graph_truncation_free` means that file is loaded and this build has no truncated reference. `physical_lineage_complete` is true only when both are true. An empty published `graph_links` passes those two checks. That is not proof the parser found every Excel dependency. Steps are the inputs the calculation used: one `one_of` member, the actual fallback, and FCFF paid interest as `interest_paid`.

The response contract is `meta_layer_graphs@2.0` in `src/finance_analysis/domain/calculation/cashflow/contracts/meta_layer_graphs.json`. That is a MAJOR over the closed 1.0 schema. [SemVer](https://semver.org/) increments the major version when the public contract changes incompatibly. `metricTrace` sets `additionalProperties` to false: [JSON Schema](https://json-schema.org/understanding-json-schema/reference/object) then rejects a name that is not listed in `properties`. A 1.0 schema therefore rejects a body that carries `graph_available` and `graph_truncation_free`. The server sends those fields. They are not in `required`: a property left out of `required` may be omitted, so schema 2.0 still accepts a body without them. A client that validates with the schema from this release reads both an old body and a new one. A client that kept its own copy of schema 1.0 rejects the new body. This repository has no separate API changelog; this note is that record. In-repo consumers of the schema are `validate_metric_trace_document` in the same process that builds the response, the trace route, and the tests. The CLI does not read this schema. `formula_origin` is not described by it.

## Analyses

- `POST /v1/books/{job_id}/analyses` — `type` is `audit`, `ratios`, `impact`, or `full`. See [analyses](analyses.md): the three `full` request forms and the findings-source rule are in “Three forms of a full request”.
- `GET /v1/books/{job_id}/analyses` and `GET /v1/books/{job_id}/analyses/{analysis_id}` — list and one stored analysis.
- `GET /v1/books/{job_id}/analyses/{analysis_id}/report?format=json|md` — render the stored result.
- `GET /v1/books/{job_id}/analyses/{analysis_id}/traces` — calculation evidence saved for this analysis. The book and the analysis are checked the same way as `GET` of the analysis. A committed pointer returns `execution_id`, `evidence_id`, `metric`, and `branch_trace`. The list describes only the default representation: `evidence_id` there is the stub. A negotiated `GET` of the same `execution_id` can return a different book `evidence_id`. The list gains no new field. A pointer in `pending_object`, `pending_retention`, or `pending_commit` is listed only as `execution_id` and `publication`, without the object: it is not published yet ([transactional outbox](https://microservices.io/patterns/data/transactional-outbox.html)).
- `GET /v1/books/{job_id}/analyses/{analysis_id}/traces/{execution_id}` — one committed evidence record: `branch_trace` and `trace`. `branch_trace` is `complete` only when the saved evidence has `branch_id` and the actual inputs. Otherwise it is `incomplete`: the parent has the formula and the period results, and it does not have a full branch trace. The chain is not a runtime trace of every node. `evidence_complete` sits inside `trace` and means something else: the cell tail fit the limit. A parent can have `evidence_complete` true and `branch_trace` `incomplete`. No pointer row is `404` with detail `след не найден`. An unfinished pointer is `404` with detail `след не опубликован`, `publication` on the problem, and the object is not read. This is not `GET /v1/books/{job_id}/metrics/{metric_id}/trace` and not the `metricTrace` / `meta_layer_graphs@2.0` schema. The same URL returns the full LLCR book only when `Accept` prefers `application/vnd.fas.analysis-trace.llcr+json` over the old `application/json` and `*/*` ([content negotiation](https://www.rfc-editor.org/rfc/rfc9110#name-content-negotiation)). Without that request the body stays the `evidence_not_supported` stub. [SemVer](https://semver.org/): the default representation does not change, so this is not a hidden major of the current body and not a major of `metricTrace`.
- `GET /v1/books/{job_id}/findings` — findings of the last audit. Query: `build_key`, `rule`, `severity`, `finding_kind`, `concept`, `page_size`, `page_token`.
- `GET /v1/books/{job_id}/findings/{fingerprint}` — one finding plus a trace. Query: `build_key`, `direction` (`precedents` or `dependents`), `depth`.
- `POST /v1/books/{job_id}:compare` — two builds, two scenarios, or two books.

## Operations

- `GET /v1/operations` — list. Query: `kind`, `job_id`, `status`.
- `GET /v1/operations/{op_id}` — one operation. `progress` is a number, a pipeline stage position, not a fraction of the work; `stage` may be absent ([design-v0.23.md](../design-v0.23.md) §3.2, the `Operation` model). `wait_ms` long-polls.
- `GET /v1/operations/{op_id}/events` — server-sent events for that path only.
- `POST /v1/operations/{op_id}:cancel` — cancel a queued or running operation.

## Glossary and profiles

Glossary routes are listed in [glossary](glossary.md). Profile routes:

- `GET /v1/profiles`
- `GET /v1/profiles/{profile}`
- `PUT /v1/profiles/{profile}` — admin-gated when `FAS_ADMIN_TOKEN` is set (same `X-Admin-Token` as glossary privileged writes).
