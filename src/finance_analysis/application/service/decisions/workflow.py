from __future__ import annotations

import asyncio
import logging

from ulid import ULID

from finance_analysis.application.acceptance import (
    Accepted,
)
from finance_analysis.application.operations import (
    append_event,
    create_op,
    is_terminal,
)
from finance_analysis.application.operations import (
    operation_problem as _operation_problem,
)
from finance_analysis.application.service.context import profile_id
from finance_analysis.domain.book import (
    Actor,
    Head,
)
from finance_analysis.domain.kernel import (
    DecisionApplyFailed,
    FasError,
    InvalidArgument,
    NotFound,
    sync_wait,
)

LOG = logging.getLogger("fas.service")


def _recorded_state(result: dict) -> dict:
    fresh = [
        item["record_seq"]
        for item in result["results"]
        if item["status"] == "accepted" and not item["duplicate"]
    ]
    return {"recorded_state_seq": max(fresh)} if fresh else {}


def _decision_state_seq(result: dict) -> int:
    return max((record["seq"] for record in result["records"]), default=0)


def _decisions_apply_stage(result: dict) -> dict:
    return {"stage": "decisions.apply", **_recorded_state(result)}


async def submit_decisions(
    self,
    job_id: str,
    body: dict,
    actor: Actor,
    *,
    wait_sec: float,
    if_match: str | None = None,
) -> dict | Accepted:
    ensured = await self.ensure(
        job_id, actor, wait_sec=min(wait_sec, self.settings.load_sync_sec)
    )
    if isinstance(ensured, Accepted):
        return ensured
    # Ошибку записи обработает HTTP или операция, в зависимости от дедлайна.
    write = self.spawn(
        self._write_decisions(job_id, body, actor, if_match), log_failure=False
    )
    done, _ = await asyncio.wait({write}, timeout=sync_wait(wait_sec))
    if not done:
        return await self._defer_decisions(
            job_id, actor, {"stage": "decisions.write"}, write
        )

    head, result = write.result()
    required = _decision_state_seq(result)
    if head.state_seq >= required:
        return {**result, "pending_state_seq": head.state_seq}

    fold = self.spawn(self._publish_decisions(job_id, head, result), log_failure=False)
    done, _ = await asyncio.wait({fold}, timeout=sync_wait(wait_sec))
    if (
        done
        and not fold.cancelled()
        and fold.exception() is None
        and fold.result().state_seq >= required
    ):
        return {**result, "pending_state_seq": fold.result().state_seq}

    return await self._defer_decisions(
        job_id, actor, _decisions_apply_stage(result), write, fold=fold
    )


async def _defer_decisions(
    self,
    job_id: str,
    actor: Actor,
    payload: dict,
    write: asyncio.Task,
    *,
    fold: asyncio.Task | None = None,
) -> dict | Accepted:
    op_id = str(ULID())
    try:
        op = await create_op(
            self.store,
            "book.decisions",
            job_id,
            actor,
            payload,
            owner=self.ops.instance_id,
            op_id=op_id,
        )
    except Exception:
        LOG.warning(
            "не удалось зарегистрировать операцию решения %s", op_id, exc_info=True
        )
        try:
            # Запись op.json могла состояться, даже если ответ хранилища потерян.
            op = await self.ops.get_op(op_id)
        except NotFound:
            return await self._untracked_decisions(
                job_id, write, fold=fold, recover_op=None
            )
        except Exception:  # noqa: BLE001 — недоступность op не должна терять начатую запись
            return await self._untracked_decisions(
                job_id, write, fold=fold, recover_op=op_id
            )

    completion = self.spawn(self._finish_decisions_op(op_id, job_id, write, fold=fold))
    # Уведомление не владеет операцией и не задерживает ни пересчёт, ни ответ.
    self.spawn(self.support.publish(f"fas:op:{op_id}", "running"))
    return Accepted(op, completion=completion)


async def _untracked_decisions(
    self,
    job_id: str,
    write: asyncio.Task,
    *,
    fold: asyncio.Task | None,
    recover_op: str | None,
) -> dict:
    """При недоступном реестре довести запись до проверяемого HTTP-результата."""
    try:
        head, result = await asyncio.shield(write)
        pending = head.state_seq < _decision_state_seq(result)
        if pending and fold is None:
            fold = self.spawn(
                self._publish_decisions(job_id, head, result), log_failure=False
            )
        if recover_op is not None:
            # Let polling see the durable write while HTTP still waits for
            # publication. Both paths observe the same fold.
            self.spawn(self._recover_decisions_op(recover_op, job_id, write, fold))
            recover_op = None
        if pending:
            assert fold is not None
            head = await self._confirm_decisions_publication(job_id, result, fold)
        return {**result, "pending_state_seq": head.state_seq}
    finally:
        if recover_op is not None:
            self.spawn(self._recover_decisions_op(recover_op, job_id, write, fold))


async def _confirm_decisions_publication(
    self, job_id: str, result: dict, fold: asyncio.Task
) -> Head:
    required = _decision_state_seq(result)
    fold_error = None
    try:
        published = await asyncio.shield(fold)
        if published.state_seq >= required:
            return published
    except Exception as exc:
        fold_error = exc
        LOG.warning("не удалось завершить публикацию решения %s", job_id, exc_info=True)

    # A post-publication side effect can fail after the head was committed.
    try:
        published, _token = await self.books.read_head(job_id)
    except Exception as exc:  # noqa: BLE001 — decoding or reading the head may fail
        published = None
        fold_error = exc
    if published is not None and published.state_seq >= required:
        return published

    status = (
        "failed" if published is not None and fold_error is not None else "unconfirmed"
    )
    detail = (
        "пересчёт завершился ошибкой"
        if status == "failed"
        else "состояние публикации неизвестно"
    )
    extra = {**_recorded_state(result), "publication_status": status}
    if duplicates := [item for item in result["results"] if item["duplicate"]]:
        extra["results"] = duplicates
    raise DecisionApplyFailed(detail, extra=extra) from fold_error


async def _recover_decisions_op(
    self,
    op_id: str,
    job_id: str,
    write: asyncio.Task,
    fold: asyncio.Task | None,
) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + self.settings.op_stale_sec
    while True:
        try:
            op = await self.ops.get_op(op_id)
            if is_terminal(op["status"]):
                return
            report_write = op["payload"].get("stage") == "decisions.write"
            await self._finish_decisions_op(
                op_id, job_id, write, fold=fold, report_write=report_write
            )
            return
        except NotFound:
            # Достоверно отсутствующей операции не создаём задним числом.
            return
        except Exception:
            if self.draining or loop.time() >= deadline:
                LOG.warning(
                    "не удалось восстановить операцию решения %s", op_id, exc_info=True
                )
                return
            await asyncio.sleep(0.2)


async def _publish_decisions(self, job_id: str, head: Head, result: dict) -> Head:
    recorded = {
        item["record_seq"]
        for item in result["results"]
        if item["status"] == "accepted" and not item["duplicate"]
    }
    if recorded:
        fresh = {
            record["seq"]: record
            for record in result["records"]
            if record["seq"] in recorded
        }
        self.spawn(self._record_decisions(job_id, head, list(fresh.values())))
    return await self._fold_coalesced(job_id)


async def _finish_decisions_op(
    self,
    op_id: str,
    job_id: str,
    write: asyncio.Task,
    *,
    fold: asyncio.Task | None = None,
    report_write: bool | None = None,
) -> None:
    stop = asyncio.Event()
    beater = self.spawn(self.ops.beat(op_id, stop))
    try:
        status, fields = await self._decisions_outcome(
            op_id, job_id, write, fold, report_write
        )
        await self._save_decisions_outcome(op_id, status, fields)
    finally:
        stop.set()
        beater.cancel()
        await asyncio.gather(beater, return_exceptions=True)
        await self.support.cache_delete(f"fas:op:{op_id}:hb")


async def _decisions_outcome(
    self,
    op_id: str,
    job_id: str,
    write: asyncio.Task,
    fold: asyncio.Task | None,
    report_write: bool | None,
) -> tuple[str, dict]:
    terminal_fields: dict = {}
    if report_write is None:
        report_write = fold is None
    try:
        head, result = await write
        if head.state_seq < _decision_state_seq(result):
            if report_write:
                payload = _decisions_apply_stage(result)
                try:
                    await append_event(
                        self.store, op_id, {"type": "progress", "payload": payload}
                    )
                    await self.support.publish(f"fas:op:{op_id}", payload["stage"])
                except Exception:
                    # Запись в журнале уже состоялась: сбой метаданных не отменяет пересчёт.
                    terminal_fields["payload"] = payload
                    LOG.warning(
                        "не удалось сохранить прогресс операции решения %s",
                        op_id,
                        exc_info=True,
                    )
            if fold is None:
                fold = self.spawn(
                    self._publish_decisions(job_id, head, result), log_failure=False
                )
            published = await self._confirm_decisions_publication(job_id, result, fold)
        else:
            published = head
    except Exception as exc:
        if fold is None and not isinstance(exc, FasError):
            LOG.exception("ошибка операции решения %s", op_id)
        return "failed", {"error": _operation_problem(exc), **terminal_fields}
    return "succeeded", {
        "result": {
            **result,
            "pending_state_seq": published.state_seq,
            "build_key": published.build_key,
            "derive_key": published.derive_key,
        },
        **terminal_fields,
    }


async def _save_decisions_outcome(self, op_id: str, status: str, fields: dict) -> None:
    # finish_op rereads the operation before append. If the previous PUT
    # succeeded (or only notification failed), it will not append again.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + self.settings.op_stale_sec
    while True:
        try:
            await self.ops.finish_op(op_id, status, **fields)
            return
        except NotFound:
            raise
        except Exception:
            if loop.time() >= deadline:
                raise
            LOG.warning(
                "не удалось сохранить результат операции решения %s",
                op_id,
                exc_info=True,
            )
            await asyncio.sleep(0.2)


async def _record_decisions(self, job_id: str, head: Head, records: list[dict]) -> None:
    """Решения людей → сигналы S и examples/ по привязкам той сборки, на которой решали (§4.5)."""

    try:
        rows = {
            row["binding_key"]: row
            for row in await self.books.dataset_rows(job_id, head, "dim_row")
        }
        try:
            bindings = {
                row["binding_key"]: row
                for row in await self.books.dataset_rows(job_id, head, "bindings")
            }
        except (NotFound, StopIteration):
            bindings = {}
        events = await self.guard.read_all(job_id)
        version = head.versions.get("glossary", "none")
        await self.learning.record_decisions(
            job_id,
            records,
            rows=rows,
            bindings=bindings,
            events=events,
            profile=profile_id(events),
            glossary_version=version,
            package=await self._book_package(version, events),
        )
    except Exception:
        LOG.exception("record_decisions %s", job_id)


async def list_decisions(
    self, job_id: str, *, page_size: int = 50, page_token: str | None = None
) -> dict:
    if page_size < 1 or page_size > 1000:
        raise InvalidArgument("page_size должен быть от 1 до 1000")
    events = await self.guard.read_all(job_id)
    start = int(page_token) if page_token else 0
    page = events[start : start + page_size]
    nxt = str(start + page_size) if start + page_size < len(events) else None
    return {"items": page, "next_page_token": nxt}


confirm_decisions_publication = _confirm_decisions_publication
decisions_outcome = _decisions_outcome
defer_decisions = _defer_decisions
finish_decisions_op = _finish_decisions_op
publish_decisions = _publish_decisions
record_decisions = _record_decisions
recover_decisions_op = _recover_decisions_op
save_decisions_outcome = _save_decisions_outcome
untracked_decisions = _untracked_decisions
