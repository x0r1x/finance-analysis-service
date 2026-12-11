# Test layout by behavior — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** File every phase-named test by the behavior it protects, inside the run layer that can already see that behavior.

**Architecture:** Keep the folders `tests/unit`, `tests/contract`, `tests/chaos`, `tests/integration`, `tests/eval`, and `tests/local`. The folder is how the test runs. The filename is the product behavior. A phase name (`phase2b`, `0.22`, `v023`, `slice5`) is not a behavior. Split a function that checks several behaviors. Append to a file that already owns that behavior. Do not move `src/finance_analysis`.

**Tech Stack:** Python 3.12, pytest, uv, ruff, lint-imports. Redis for contract and chaos tests is the binary at `/opt/redis-8.6.7/src/redis-server` when the default 8.6.8 path is absent.

**Spec:** This plan is the spec. There is no separate design file. Global Constraints below are binding.

## Global Constraints

- Do not edit any file under `src/finance_analysis`.
- Do not change an assertion, a fixture value, or a timeout. Copy the function body. The only allowed edits inside a moved function are a new `def` name where this plan renames it, and dropping a parameter that existed only to walk several behaviors in one function.
- Do not add a helper module for `_client`, `_sse`, or `HEADERS`. Copy the few lines into the destination file.
- One test function checks one outcome.
- The case table stays in `unit`. A `contract` test is one HTTP tripwire for that behavior.
- `unit` is an in-process result. `contract` is a route, a status code, or an event stream. `chaos` is a killed process, OOM, or a Redis restart. `integration` needs a live builder, MinIO, or Wren. `eval` is a score against a frozen report. `local` is a book that is not in the repo.
- If a destination file already exists, append the test there. Do not create a second file for the same behavior.
- Work on a new branch from `main`: `cursor/test-layout-by-behavior-73a6`. Do not add these commits to `cursor/trim-deadline-tests-73a6`.
- Commands use `uv run`. Before each commit, `uv run ruff check src tests` and `uv run lint-imports` exit 0.
- Contract and chaos tests that need Redis: `FAS_REDIS_SERVER=/opt/redis-8.6.7/src/redis-server`.
- Do not commit `.env`, `uv.lock`, or `resources/must-verify.json`.
- Commit subject is one imperative English line.
- Splitting `test_report_impact_full_scenario_and_sse` raises the collected count. That increase is intended. Do not fold the new functions back together.

## File map

| Source | Destination | What moves |
| --- | --- | --- |
| `tests/chaos/test_022.py` | `tests/chaos/test_queue_recovery.py` | whole file, tests renamed |
| `tests/unit/test_phase0b.py` | five new unit files | one behavior each, then delete the source |
| `tests/unit/test_phase3b.py` | three new unit files | profile, canary, few-shot |
| `tests/unit/test_phase4.py` | four new unit files | report, impact, scenario, full; cancel tests go to `test_operation_cancel.py` |
| `tests/contract/test_phase2b.py` | four contract files | learning, shadow gate, label eval, model degrade; proposal test appends |
| `tests/contract/test_phase3b_snapshot.py` | `test_glossary_stats.py` and `test_remap_resume.py` | stats is new; rollback appends |
| `tests/contract/test_phase4_http.py` | five contract files | the long function splits; compare cases append to `test_compare.py` |
| `tests/unit/test_v023.py` | five new unit files | build key, projection schema, summary, breaker, semantic guard |
| `tests/unit/test_rules_phase23.py` | `tests/unit/test_audit_findings.py` | rename only |
| `tests/unit/test_slice5_labels.py` | `tests/unit/test_new_concept_labels.py` | rename only |

No test module imports these files. `tests/contract/test_periods.py::test_phase_set_is_explicit_and_ordered` stays. The word `phase` there is a book phase, not a delivery phase.

---

### Task 1: Queue recovery chaos file

**Files:**
- Create: `tests/chaos/test_queue_recovery.py`
- Delete: `tests/chaos/test_022.py`
- Test: `tests/chaos/test_queue_recovery.py`

**Interfaces:**
- Consumes: `tests.chaos.harness` (`chaos_settings`, `start_worker`, `submit`, `wait_status`) and the `chaos` fixture defined in this file. Do not move the fixture to `conftest.py`.
- Produces: module path `tests.chaos.test_queue_recovery`. Pytest names below. Later tasks do not import them.

- [ ] **Step 1: Copy the file and rename the tests**

```bash
git mv tests/chaos/test_022.py tests/chaos/test_queue_recovery.py
```

Replace the module docstring with:

```python
"""Восстановление очереди: kill, OOM, таймаут стадии, перезапуск Redis."""
```

Rename only the `def` lines. Bodies stay.

```python
async def test_kill_recovers_on_empty_and_loaded_queue(chaos):
async def test_sigkill_then_oom_goes_to_dlq(chaos):
async def test_live_task_runs_once(chaos):
async def test_duckdb_timeout_and_cancel_release_cpu(chaos):
async def test_interactive_fairness_and_latency(chaos):
async def test_locked_book_reschedule_is_once(chaos):
async def test_reclaim_resumes_after_lock_ttl(chaos):
async def test_redis_restart_keeps_operations(chaos):
```

- [ ] **Step 2: Run the renamed module**

Run:

```bash
FAS_REDIS_SERVER=/opt/redis-8.6.7/src/redis-server uv run python -m pytest tests/chaos/test_queue_recovery.py -q --tb=line
```

Expected: the same pass/skip result `test_022.py` had on this machine. A skip because Redis or cgroup is absent is acceptable. A collection error is not. `rg "def test_0" tests/chaos` prints nothing.

- [ ] **Step 3: Commit**

```bash
uv run ruff check src tests && uv run lint-imports
git add tests/chaos/test_queue_recovery.py tests/chaos/test_022.py
git commit -m "Name queue recovery chaos tests by the failure."
```

### Task 2: Split phase 0b unit tests

**Files:**
- Create: `tests/unit/test_redis_version.py`
- Create: `tests/unit/test_task_retry.py`
- Create: `tests/unit/test_storage_sync.py`
- Create: `tests/unit/test_gc_incomplete.py`
- Create: `tests/unit/test_interactive_fairness.py`
- Delete: `tests/unit/test_phase0b.py`
- Test: the five new files

**Interfaces:**
- Consumes: functions already in `src` (`version_at_least`, `full_jitter`, `sync_rank`, `sync_stores`, `gc_incomplete`). No new production function.
- Produces: nothing later tasks import.

- [ ] **Step 1: Create `tests/unit/test_redis_version.py`**

Move `test_redis_version_floor` (source lines 19–25) unchanged. The file is:

```python
"""Нижняя версия Redis, которую принимает рантайм."""

from finance_analysis.adapters.redis.runtime import version_at_least


def test_redis_version_floor():
    assert version_at_least("8.6.5")
    assert version_at_least("8.6.7")
    assert version_at_least("8.10.0")
    assert not version_at_least("8.6.4")
    assert not version_at_least("7.0.15")
    assert not version_at_least(None)
```

- [ ] **Step 2: Create `tests/unit/test_task_retry.py`**

Move `test_retry_delay_is_full_jitter` (source lines 28–34) unchanged. Import `full_jitter` from `finance_analysis.adapters.queue.retry`. Docstring: `"""Полный jitter повтора задачи."""`

- [ ] **Step 3: Create `tests/unit/test_storage_sync.py`**

Move `test_sync_rank_puts_manifest_and_head_last` and `test_sync_dry_run_verify_and_conflict` unchanged. Copy the imports those two functions use from the top of `test_phase0b.py` (`json`, `datetime`, `pytest`, `LocalStore`, `sync_rank`, `sync_stores`). Docstring: `"""Порядок sync и конфликт сверки хранилища."""`

- [ ] **Step 4: Create `tests/unit/test_gc_incomplete.py`**

Move `test_gc_keeps_committed_and_repairs_index` unchanged, with the imports it uses. Docstring: `"""GC не удаляет зафиксированную сборку и чинит индекс."""`

- [ ] **Step 5: Create `tests/unit/test_interactive_fairness.py`**

Move `test_interactive_fairness_limit` unchanged. It takes `redis_runtime`. Docstring: `"""Лимит справедливости интерактивной очереди."""`

- [ ] **Step 6: Delete the old file and run**

```bash
rm tests/unit/test_phase0b.py
uv run python -m pytest tests/unit/test_redis_version.py tests/unit/test_task_retry.py tests/unit/test_storage_sync.py tests/unit/test_gc_incomplete.py tests/unit/test_interactive_fairness.py -q --tb=line
```

Expected: 6 passed. `uv run ruff check src tests` exits 0. If ruff reports F401, delete that unused import. Do not change asserts.

- [ ] **Step 7: Commit**

```bash
git add tests/unit/test_redis_version.py tests/unit/test_task_retry.py tests/unit/test_storage_sync.py tests/unit/test_gc_incomplete.py tests/unit/test_interactive_fairness.py tests/unit/test_phase0b.py
git commit -m "Split phase 0b tests by storage, retry, and fairness."
```

### Task 3: Split glossary profile, canary, and few-shot

**Files:**
- Create: `tests/unit/test_glossary_profile.py`
- Create: `tests/unit/test_glossary_canary.py`
- Create: `tests/unit/test_glossary_few_shot.py`
- Delete: `tests/unit/test_phase3b.py`
- Test: the three new files

**Interfaces:**
- Consumes: `CATALOG = load_catalog()` at module level in each file that calls it. Copy that line into each new file that needs it. Do not import it from a test module.
- Produces: nothing later tasks import.

- [ ] **Step 1: Profile file**

`tests/unit/test_glossary_profile.py` docstring: `"""Профиль глоссария перекрывает общий пакет только для этого профиля."""`

Move these functions unchanged, plus every helper they call that is defined in `test_phase3b.py`:

- `test_profile_overlay_beats_global_for_that_profile_only`
- `test_label_search_sees_text_inside_a_parenthesis`
- `test_shadow_book_uses_the_profile_label`

Copy imports those functions reference. Delete unused imports when ruff says F401.

- [ ] **Step 2: Canary file**

`tests/unit/test_glossary_canary.py` docstring: `"""Canary не продвигает релиз без объёма и не роняет авто-предложение."""`

Move unchanged:

- `test_canary_verdict_waits_without_volume_or_time`
- `test_canary_bucket_is_stable_and_share_zero_stays_active`
- `test_auto_promote_stops_at_profile_canary`
- `test_shadow_failure_keeps_auto_proposal`

- [ ] **Step 3: Few-shot file**

`tests/unit/test_glossary_few_shot.py` docstring: `"""Few-shot добавляет текст пути и остаётся на том вызове, который его нашёл."""`

Move unchanged:

- `test_few_shot_appends_path_text_only`
- `test_clm_shots_stay_with_the_call_that_found_them`

- [ ] **Step 4: Delete and run**

```bash
rm tests/unit/test_phase3b.py
uv run python -m pytest tests/unit/test_glossary_profile.py tests/unit/test_glossary_canary.py tests/unit/test_glossary_few_shot.py -q --tb=line
uv run ruff check src tests
```

Expected: 9 passed. Ruff clean.

- [ ] **Step 5: Commit**

```bash
git add tests/unit/test_glossary_profile.py tests/unit/test_glossary_canary.py tests/unit/test_glossary_few_shot.py tests/unit/test_phase3b.py
git commit -m "File glossary profile, canary, and few-shot tests apart."
```

### Task 4: Split analysis unit tests and operation cancel

**Files:**
- Create: `tests/unit/test_analysis_report.py`
- Create: `tests/unit/test_analysis_impact.py`
- Create: `tests/unit/test_analysis_scenario.py`
- Create: `tests/unit/test_analysis_full.py`
- Create: `tests/unit/test_operation_cancel.py`
- Delete: `tests/unit/test_phase4.py`
- Test: the five new files

**Interfaces:**
- Consumes: `choose_format`, `render_markdown`, `narrate`, `impact_view`, `Comparisons`, `Analyses`, `append_event`. Already imported by `test_phase4.py`.
- Produces: unit module names that Task 8 does not import. Contract files in Task 8 are separate.

- [ ] **Step 1: Report**

`tests/unit/test_analysis_report.py` docstring: `"""Байты отчёта не плывут, формат берётся из query, выдуманная цифра модели не заменяет шаблон."""`

Move unchanged:

- `test_report_bytes_stay_put`
- `test_choose_format_prefers_query`
- `test_narrate_keeps_template_when_the_model_invents_a_digit`

- [ ] **Step 2: Impact**

`tests/unit/test_analysis_impact.py` docstring: `"""Impact берёт кэш и не выдумывает внешнюю ячейку."""`

Move unchanged:

- `test_impact_uses_cached_values_and_does_not_invent_external`
- `test_unknown_cell_is_not_an_empty_impact`

- [ ] **Step 3: Scenario**

`tests/unit/test_analysis_scenario.py` docstring: `"""Сценарий сравнивает входы одного периода и не тащит формулы."""`

Move unchanged:

- `test_scenario_deltas_are_inputs_only`
- `test_scenario_case_lines_up_on_the_same_period`
- `test_case_columns_pair_on_the_row_and_skip_formulas`

- [ ] **Step 4: Full analysis**

`tests/unit/test_analysis_full.py` docstring: `"""Полный прогон не принимает пустой список метрик и не делит один запрос между книгами."""`

Move unchanged:

- `test_full_rejects_an_empty_metrics_list`
- `test_prepare_drops_null_fields_and_a_blank_target`
- `test_include_and_blank_target_follow_the_handler`
- `test_two_books_do_not_share_one_query`

- [ ] **Step 5: Cancel**

`tests/unit/test_operation_cancel.py` docstring: `"""Отмена не открывается снова поздним прогрессом или успехом."""`

Move unchanged:

- `test_progress_after_cancel_does_not_reopen_the_operation`
- `test_later_success_does_not_replace_cancel`
- `test_full_does_not_save_after_cancel`

`test_full_does_not_save_after_cancel` lives here because the outcome is that cancel wins. The full-analysis setup stays inside the function.

- [ ] **Step 6: Delete and run**

```bash
rm tests/unit/test_phase4.py
uv run python -m pytest tests/unit/test_analysis_report.py tests/unit/test_analysis_impact.py tests/unit/test_analysis_scenario.py tests/unit/test_analysis_full.py tests/unit/test_operation_cancel.py -q --tb=line
uv run ruff check src tests
```

Expected: 15 passed.

- [ ] **Step 7: Commit**

```bash
git add tests/unit/test_analysis_report.py tests/unit/test_analysis_impact.py tests/unit/test_analysis_scenario.py tests/unit/test_analysis_full.py tests/unit/test_operation_cancel.py tests/unit/test_phase4.py
git commit -m "Split phase 4 unit tests into report, impact, scenario, and cancel."
```

### Task 5: Split phase 2b contract tests

**Files:**
- Create: `tests/contract/test_learning_decisions.py`
- Create: `tests/contract/test_glossary_shadow_gate.py`
- Create: `tests/contract/test_label_eval.py`
- Create: `tests/contract/test_model_server_degrade.py`
- Modify: `tests/contract/test_glossary_proposals.py` (append one test)
- Delete: `tests/contract/test_phase2b.py`
- Test: the four new files and `tests/contract/test_glossary_proposals.py`

**Interfaces:**
- Consumes: `tests.books.job_id`, `tests.models.FakeClm`, `FakeEmbed`, `FakeRerank`, and the `local_service` / `task_workers` fixtures from `tests/conftest.py`.
- Produces: contract module paths only. No shared fixture module.

`tests/contract/test_phase2b.py` defines `_service` and constants `RVI`, `HEADERS`, `PATH`. Copy `_service` only into the file that calls it (`test_learning_decisions.py` and `test_model_server_degrade.py`). Copy `RVI`, `HEADERS`, and `PATH` into each file that uses those names.

- [ ] **Step 1: Learning decisions**

`tests/contract/test_learning_decisions.py` docstring: `"""Решение по книге пишет example и signal и не теряет непривязанные строки."""`

Move `test_models_add_candidates_and_decisions_feed_learning` and the `_service` helper it calls. Keep `pytestmark = pytest.mark.asyncio`.

- [ ] **Step 2: Shadow gate**

`tests/contract/test_glossary_shadow_gate.py` docstring: `"""Shadow-гейт не активирует релиз, который роняет покрытие или переносит понятие на другую строку."""`

Move unchanged:

- `test_shadow_gate_blocks_regression_over_http`
- `test_shadow_gate_blocks_metric_concept_moving_to_another_row`

Do not add an `app` fixture. `test_shadow_gate_blocks_regression_over_http` builds `create_app` inside the function. `test_shadow_gate_blocks_metric_concept_moving_to_another_row` takes only `local_service`.

- [ ] **Step 3: Label eval**

`tests/contract/test_label_eval.py` docstring: `"""Оценка меток на золотой книге и обрезка понятия не дают ложных привязок."""`

Move `test_eval_and_pruned_concept_on_golden_book` unchanged. This stays under `tests/contract`, not `tests/eval`. `tests/eval` is the frozen model-type score.

- [ ] **Step 4: Model server degrade**

`tests/contract/test_model_server_degrade.py` docstring: `"""Медленный embed и падающий rerank не останавливают загрузку."""`

Move `test_s5_slow_and_failing_model_servers_degrade` unchanged. Rename the function to `test_slow_embed_and_failing_rerank_still_load`. The `S5` prefix is a scenario id from the old spec, not the behavior.

- [ ] **Step 5: Blocked proposal**

Append `test_blocked_proposal_stays_open` unchanged to `tests/contract/test_glossary_proposals.py`. The function takes `local_service` and uses `job_id("rvi")` as `RVI` plus `Actor`. Add `from tests.books import job_id` and `from finance_analysis.domain.book import Actor` if they are missing. Define `RVI = job_id("rvi")` in that file. Do not route this test through `_client`. It calls `local_service.glossary` directly.

- [ ] **Step 6: Delete and run**

```bash
rm tests/contract/test_phase2b.py
FAS_REDIS_SERVER=/opt/redis-8.6.7/src/redis-server uv run python -m pytest tests/contract/test_learning_decisions.py tests/contract/test_glossary_shadow_gate.py tests/contract/test_label_eval.py tests/contract/test_model_server_degrade.py tests/contract/test_glossary_proposals.py -q --tb=line
uv run ruff check src tests && uv run lint-imports
```

Expected: the six moved tests pass, plus the proposal test that was already in the file.

- [ ] **Step 7: Commit**

```bash
git add tests/contract/test_learning_decisions.py tests/contract/test_glossary_shadow_gate.py tests/contract/test_label_eval.py tests/contract/test_model_server_degrade.py tests/contract/test_glossary_proposals.py tests/contract/test_phase2b.py
git commit -m "File phase 2b service tests by learning, shadow gate, and models."
```

### Task 6: Glossary stats and remap rollback

**Files:**
- Create: `tests/contract/test_glossary_stats.py`
- Modify: `tests/contract/test_remap_resume.py`
- Delete: `tests/contract/test_phase3b_snapshot.py`
- Test: both destination files

**Interfaces:**
- Consumes: `create_app`, `load_catalog`, `GLOSSARY_REVIEW_OPEN`, `job_id`, `JOB`, `Actor`.
- Produces: `tests.contract.test_glossary_stats`. `test_remap_resume.py` gains one test and keeps its existing two.

- [ ] **Step 1: Stats file**

Create `tests/contract/test_glossary_stats.py`. Docstring: `"""GET /v1/glossary/stats считает открытые вопросы и отвергает кривую дату."""`

Move `test_glossary_stats_on_signals` and the `app` fixture (source lines 21–23) unchanged. Copy `HEADERS`.

- [ ] **Step 2: Rollback appends to remap**

Append `test_remap_batch_snapshot_and_rollback_restores_inferred` to `tests/contract/test_remap_resume.py`. Copy imports the function needs that the file does not already have (`GlossaryRegression`, `job_id`, `JOB`, `pytest` if missing). Do not import `_install` or `_wait_calls` into the moved function. It does not use them.

- [ ] **Step 3: Delete and run**

```bash
rm tests/contract/test_phase3b_snapshot.py
FAS_REDIS_SERVER=/opt/redis-8.6.7/src/redis-server uv run python -m pytest tests/contract/test_glossary_stats.py tests/contract/test_remap_resume.py -q --tb=line
uv run ruff check src tests
```

Expected: stats test passes, and remap file has 3 passed.

- [ ] **Step 4: Commit**

```bash
git add tests/contract/test_glossary_stats.py tests/contract/test_remap_resume.py tests/contract/test_phase3b_snapshot.py
git commit -m "File glossary stats and remap rollback with their behaviors."
```

### Task 7: Split the phase 4 HTTP walk

**Files:**
- Create: `tests/contract/test_analysis_report_http.py`
- Create: `tests/contract/test_analysis_impact_http.py`
- Create: `tests/contract/test_analysis_full_http.py`
- Create: `tests/contract/test_operation_events.py`
- Modify: `tests/contract/test_compare.py`
- Delete: `tests/contract/test_phase4_http.py`
- Test: the four new files and `tests/contract/test_compare.py`

**Interfaces:**
- Consumes: `create_app`, `job_id("rvi")`, httpx `ASGITransport` / `AsyncClient`.
- Produces: each new file defines its own `app` fixture, `HEADERS`, `RVI`, and `_client`. `test_operation_events.py` also defines `_sse`.

Copy this header into each new file. Drop `_sse` from files that do not parse an event stream.

```python
"""HTTP-проверка одного поведения анализа. Один тест — один исход."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from tests.books import job_id

pytestmark = pytest.mark.asyncio

RVI = job_id("rvi")
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}


@pytest.fixture
def app(settings, local_service, redis_runtime):
    return create_app(settings, service=local_service, support=redis_runtime)


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://fas", timeout=120)
```

`test_operation_events.py` also copies `_sse` from `test_phase4_http.py` lines 29–42 unchanged, and `import asyncio`.

The source function `test_report_impact_full_scenario_and_sse` (lines 45–155) is deleted only after every assert below has a new home.

- [ ] **Step 1: Accept header**

In `tests/contract/test_operation_events.py` add this test. It belongs with the event stream, not with the report. The file still needs the shared header from above, plus `_sse` and `import asyncio`.

```python
async def test_event_stream_is_not_acceptable_on_json_routes(app):
    async with _client(app) as client:
        denied = await client.get("/v1/capabilities", headers={**HEADERS, "Accept": "text/event-stream"})
        assert denied.status_code == 406, denied.text
        glossary = await client.get("/v1/glossary/events", headers={**HEADERS, "Accept": "text/event-stream"})
        assert glossary.status_code == 406, glossary.text
```

This is the block at source lines 47–50. Capabilities and glossary events share one rule: those routes refuse `text/event-stream`.

- [ ] **Step 2: Report HTTP**

In `tests/contract/test_analysis_report_http.py`, copy source lines 52–70 into:

```python
async def test_audit_report_markdown_is_stable(app, task_workers):
    async with _client(app) as client:
        audit = await client.post(f"/v1/books/{RVI}/analyses", headers=HEADERS, json={"type": "audit"})
        assert audit.status_code == 200, audit.text
        analysis_id = audit.json()["analysis_id"]
        assert isinstance(audit.json()["summary"]["text"], str)
        report = await client.get(
            f"/v1/books/{RVI}/analyses/{analysis_id}/report",
            headers={**HEADERS, "Accept": "text/markdown"},
            params={"format": "md"},
        )
        again = await client.get(
            f"/v1/books/{RVI}/analyses/{analysis_id}/report",
            headers=HEADERS,
            params={"format": "md"},
        )
        assert report.status_code == 200, report.text
        assert report.content == again.content
        assert analysis_id in report.text
        assert "builder_ref" in report.text
        assert audit.json()["versions"]["fas"] in report.text
```

- [ ] **Step 3: Impact HTTP**

`tests/contract/test_analysis_impact_http.py`. Copy source lines 72–99 into `test_impact_returns_the_cell_and_unknown_cell_is_404`. Keep the `local_service` and `settings` parameters. Keep both asserts: origin `PF Model!M537` with empty `external`, and `404` for `NotACell!A1`. Those are one behavior: impact of a cell.

- [ ] **Step 4: Full HTTP**

`tests/contract/test_analysis_full_http.py`. Copy source lines 101–113 into `test_full_analysis_operation_succeeds`. Parameters: `app`, `task_workers`. Assert status `succeeded`, `analysis_id` set, `resource` ends with that id, and stored `versions.rules.hardcoded_formula` is `"1"`.

- [ ] **Step 5: Operation events**

`tests/contract/test_operation_events.py` already has the accept-header test from Step 1. Add these three.

`test_operation_events_resume_after_the_first_id`: copy source lines 101–130, the full-analysis post plus the two event-stream GETs. Assert a `progress` event, the last event is `done`, and `Last-Event-ID` returns only later ids. This test posts its own `full` analysis. It does not call the test from Step 4.

`test_sse_disabled_hides_the_stream_and_keeps_the_operation`: copy source lines 145–155. It needs an `op_id`. Post the same `full` analysis as source lines 101–105 and wait until `succeeded` before flipping `settings.sse_enabled`. Assert the stream is `404` and `GET /v1/operations/{op_id}` stays `200`. The `try/finally` that sets `sse_enabled` back to `True` stays.

`test_sse_reads_the_store_when_pubsub_is_quiet`: move the existing function at source lines 158–193 unchanged.

- [ ] **Step 6: Compare rejects**

Append to `tests/contract/test_compare.py`. Add the `app` fixture from the header above if the file does not define `app`. The file already defines `_client`, `RVI`, and `HEADERS`. Its `_client` has no `timeout=120`. Use the existing `_client` for this test. Do not change the existing compare test.

```python
async def test_compare_rejects_an_unknown_scenario_and_a_mixed_pair(app):
    async with _client(app) as client:
        missing = await client.post(
            f"/v1/books/{RVI}:compare",
            headers=HEADERS,
            json={"base": {"scenario": "нет такого"}, "other": {"scenario": "тоже нет"}},
        )
        assert missing.status_code == 400, missing.text
        mixed = await client.post(
            f"/v1/books/{RVI}:compare",
            headers=HEADERS,
            json={"base": {"scenario": "Live"}, "other": {"job_id": RVI}},
        )
        assert mixed.status_code == 400, mixed.text
```

- [ ] **Step 7: Delete and run**

```bash
rm tests/contract/test_phase4_http.py
FAS_REDIS_SERVER=/opt/redis-8.6.7/src/redis-server uv run python -m pytest tests/contract/test_analysis_report_http.py tests/contract/test_analysis_impact_http.py tests/contract/test_analysis_full_http.py tests/contract/test_operation_events.py tests/contract/test_compare.py -q --tb=line
uv run ruff check src tests && uv run lint-imports
```

Expected: the new functions pass, and `test_ratios_on_a_past_build_and_compare_two_builds` still passes. Collected tests from the old file were 2. After the split they are 8, plus the compare file's original test.

- [ ] **Step 8: Commit**

```bash
git add tests/contract/test_analysis_report_http.py tests/contract/test_analysis_impact_http.py tests/contract/test_analysis_full_http.py tests/contract/test_operation_events.py tests/contract/test_compare.py tests/contract/test_phase4_http.py
git commit -m "Split the phase 4 HTTP walk into one outcome per test."
```

### Task 8: Split the v0.23 grab bag

**Files:**
- Create: `tests/unit/test_build_identity.py`
- Create: `tests/unit/test_projection_schema.py`
- Create: `tests/unit/test_book_summary.py`
- Create: `tests/unit/test_model_breaker.py`
- Create: `tests/unit/test_semantic_write_guard.py`
- Delete: `tests/unit/test_v023.py`
- Test: the five new files

**Interfaces:**
- Consumes: `build_key_for`, `strong_etag`, `project`, `parse_context`, `HttpBuilder`, `SemanticWriteGuard`, `check_derived`. No new production function.
- Produces: nothing later tasks import.

`tests/unit/test_summary_shape.py` already exists and checks the summary shape. Do not append the v023 summary tests there. Those tests load a fixture book and talk to Redis. They get `tests/unit/test_book_summary.py`.

- [ ] **Step 1: Build identity**

Docstring: `"""Ключ сборки, сильный etag и голова, которая не является телом."""`

Move unchanged:

- `test_builder_package_does_not_name_the_sidecar`
- `test_build_key_uses_job_etag_and_projection`
- `test_strong_etag_shape`
- `test_consistent_head_is_not_a_body`

- [ ] **Step 2: Projection schema**

Docstring: `"""Проекция хранит прежние колонки, поля периода и не копирует чужие флаги."""`

Move unchanged:

- `test_fact_observation_keeps_existing_columns_and_appends_normalization_provenance`
- `test_dim_period_schema_has_timeline_fields`
- `test_ignored_fields_and_missing_index`
- `test_timeline_mismatch_does_not_copy_flags`
- `test_period_templates_ignore_phase`
- `test_concept_measure_keeps_only_primary_row`

- [ ] **Step 3: Book summary**

Docstring: `"""Сводка книги: etag, один GET, предупреждение и живой статус."""`

Move unchanged:

- `test_fixture_summary_etag_head_and_rebuild`
- `test_http_summary_is_one_get`
- `test_captured_summary_matches_the_publication`
- `test_summary_warning_reaches_the_book`
- `test_truncated_warning_list_still_loads`
- `test_cached_count_without_text_does_not_warn`
- `test_running_status_is_not_a_cached_etag`

- [ ] **Step 4: Breaker**

`tests/unit/test_model_breaker.py` docstring: `"""Состояния предохранителя не ходят в сеть."""`

Move `test_breaker_states_do_not_call_network` unchanged.

- [ ] **Step 5: Semantic guard**

`tests/unit/test_semantic_write_guard.py` docstring: `"""Guard отвергает запись и не проводит дубль."""`

Move `test_guard_rejects_and_duplicates` unchanged.

- [ ] **Step 6: Delete and run**

```bash
rm tests/unit/test_v023.py
uv run python -m pytest tests/unit/test_build_identity.py tests/unit/test_projection_schema.py tests/unit/test_book_summary.py tests/unit/test_model_breaker.py tests/unit/test_semantic_write_guard.py -q --tb=line
uv run ruff check src tests
```

Expected: 19 passed, the same count `test_v023.py` has now.

- [ ] **Step 7: Commit**

```bash
git add tests/unit/test_build_identity.py tests/unit/test_projection_schema.py tests/unit/test_book_summary.py tests/unit/test_model_breaker.py tests/unit/test_semantic_write_guard.py tests/unit/test_v023.py
git commit -m "Split v0.23 tests into build, schema, summary, and guard."
```

### Task 9: Rename audit findings and new-concept labels

**Files:**
- Create: `tests/unit/test_audit_findings.py` (git mv)
- Delete: `tests/unit/test_rules_phase23.py`
- Create: `tests/unit/test_new_concept_labels.py` (git mv)
- Delete: `tests/unit/test_slice5_labels.py`
- Test: the two new paths

**Interfaces:**
- Consumes: the bodies as they are. `test_model_type_slice5.py` stays. It checks model-type hits on DebtLens. `test_slice5_labels.py` checks that new concepts do not bind Packt, RVI, and Halyard. Those are different behaviors. Do not merge them.
- Produces: the two new module paths.

- [ ] **Step 1: Rename audit findings**

```bash
git mv tests/unit/test_rules_phase23.py tests/unit/test_audit_findings.py
```

Replace the module docstring with `"""Находки аудита формул: цепочки, итоги, знак, валюта."""` Do not rename the test functions. Do not split the file.

- [ ] **Step 2: Rename new-concept labels**

```bash
git mv tests/unit/test_slice5_labels.py tests/unit/test_new_concept_labels.py
```

Replace the module docstring with `"""Новые понятия не привязывают старые книги. Halyard отдаёт только точные метки."""`

- [ ] **Step 3: Run**

```bash
uv run python -m pytest tests/unit/test_audit_findings.py tests/unit/test_new_concept_labels.py -q --tb=line
uv run ruff check src tests && uv run lint-imports
```

Expected: every test that those two files collected before the rename still passes.

- [ ] **Step 4: Commit**

```bash
git add tests/unit/test_audit_findings.py tests/unit/test_rules_phase23.py tests/unit/test_new_concept_labels.py tests/unit/test_slice5_labels.py
git commit -m "Rename audit and new-concept label tests off the phase names."
```

### Task 10: No phase-named test file remains

**Files:**
- Modify: none, unless a rename from Tasks 1–9 was missed. Fix that miss in this task and commit it.

**Interfaces:**
- Consumes: the tree after Tasks 1–9.
- Produces: a clean `rg` result. No new test.

- [ ] **Step 1: Search**

```bash
rg -l "test_phase[0-9]|test_022|test_v023|test_slice5_labels|test_rules_phase23" tests docs --glob '!docs/superpowers/plans/2026-12-11-test-layout-by-behavior.md'
```

Expected: no file. The plan document itself may mention the old names. That is the only hit allowed, and the command above excludes it.

Also:

```bash
rg -n "^def test_0[0-9]_" tests
```

Expected: no match.

- [ ] **Step 2: Collect**

```bash
uv run python -m pytest --collect-only -q --no-header -p no:warnings
```

Expected: collection exits 0. The count is the previous count plus 6, from the HTTP split in Task 7 (2 collected tests became 8). A failure to collect is a broken import, not a skip.

- [ ] **Step 3: Commit only if Step 1 found a miss**

If Step 1 prints a file, move that file using the rule in the file map and commit:

```bash
git commit -m "Remove the last phase-named test file."
```

If Step 1 prints nothing, do not make an empty commit.

---

## Self-review

- Spec coverage: the placement rule is Tasks 1–9. The four examples from the design are Task 1 (`test_022`), Task 5 (`phase2b`), Task 6 (`phase3b_snapshot`), and Task 7 (`phase4_http`). Unit phase files, `v023`, `rules_phase23`, and `slice5_labels` are Tasks 2, 3, 4, 8, and 9. Production code is excluded by Global Constraints.
- Placeholder scan: every destination path and every function name is written above. No task says "similar to Task N" without repeating the function list.
- Type consistency: `_client`, `app`, `HEADERS`, and `RVI` are defined in each contract file that uses them. `test_compare.py` keeps its own `_client`. `test_glossary_proposals.py` keeps its own `app` fixture when the blocked-proposal test is appended.
