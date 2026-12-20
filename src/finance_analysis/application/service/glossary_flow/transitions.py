from __future__ import annotations

from finance_analysis.application.acceptance import (
    Accepted,
)
from finance_analysis.application.glossary import state_of
from finance_analysis.application.service.context import log_stage_skipped
from finance_analysis.domain.book import (
    Actor,
)
from finance_analysis.domain.kernel import (
    GlossaryBusy,
    PreconditionFailed,
)


async def begin_glossary_transition(
    self,
    version: str,
    status: str,
    if_match: str | None,
    *,
    force: bool,
    reason: str | None,
    actor: Actor,
    queue: str,
) -> Accepted:
    """Ставит переход релиза глоссария в очередь и сразу возвращает операцию.

    Теневая проверка (сравнение нового глоссария с активным на загруженных
    книгах) и запись нового статуса не укладываются в синхронный предел
    запроса. Метод не выполняет переход сам. Он создаёт операцию
    `glossary.validate` и ставит её в очередь `queue`. Шаг исполняет воркер
    Taskiq. Пока шаг выполняется, воркер обновляет метку живости в Redis
    (heartbeat, ключ `fas:op:{id}:hb`) с интервалом `OP_HEARTBEAT_SEC`.
    Если проверка зависших операций уже закрыла операцию или клиент
    поставил флаг отмены `fas:op:{id}:cancel`, голова глоссария не меняется
    и успех в операцию не пишется. Эту проверку делает воркер непосредственно
    перед записью.

    `version` — версия релиза. `status` — целевой статус: `canary`,
    `active` или `rejected`. `if_match` — заголовок If-Match; сверка
    повторяется уже внутри шага, под замком, в момент записи.
    Если `force` равен истине, активация разрешена даже когда теневая
    проверка нашла регресс, но только вместе с непустым `reason`.
    `actor` — пользователь и клиент, от имени которых записывается операция.
    `queue` — имя очереди Taskiq.

    Возвращает `Accepted`: тело операции. HTTP-слой отвечает 202 и
    заголовками `Operation-Location` и `Retry-After`. Успешная операция
    записывает новый статус релиза и запускает пересчёт книг
    (`glossary.remap`). Регресс без `force` завершает операцию со статусом
    `failed` и ошибкой `glossary_regression`. Устаревший родитель релиза
    (`stale_parent`) тоже завершает операцию со статусом `failed`. Любая
    другая ошибка перехода закрывает операцию со статусом `failed`.
    Если очередь не настроена, метод поднимает `dependency_unavailable`.
    """

    return await self._submit(
        "glossary.validate",
        queue,
        actor,
        {
            "stage": "glossary.transition",
            "stage_args": {
                "version": version,
                "status": status,
                "if_match": if_match,
                "force": force,
                "reason": reason,
            },
        },
    )


async def perform_glossary_transition(
    self,
    version: str,
    status: str,
    if_match: str | None,
    *,
    force: bool,
    reason: str | None,
    op_id: str | None = None,
) -> dict:
    """Выполняет переход релиза. Этот метод вызывает воркер, не HTTP-запрос.

    `version`, `status`, `if_match`, `force` и `reason` — те же значения,
    что принял запрос. `op_id` — идентификатор операции `glossary.validate`.
    Если идентификатора нет, запись разрешена: прямой вызов из обучения и
    теста хранилища не зависит от очереди.

    Перед записью головы метод ещё раз проверяет, что операция не отменена
    и не закрыта. Если запись пропущена, операция помечается отменённой,
    когда она ещё выполняется, и метод возвращает `{"skipped": True}`.
    Иначе метод записывает статус, запускает пересчёт книг и возвращает
    результат перехода вместе с идентификатором операции `glossary.remap`.
    Повтор после уже записанной головы не считается провалом. Подтверждение
    задачи приходит только когда метод вернулся, поэтому воркер может
    умереть между записью и ответом. Второй запуск видит старый If-Match и
    получил бы ошибку `precondition_failed`. Если голова уже стоит на
    запрошенных версии и статусе, метод возвращает это состояние как успех
    и не пишет голову ещё раз. Регресс без `force` поднимает ошибку
    `glossary_regression`. Устаревший родитель поднимает `stale_parent`.
    Успех операции записывает воркер, не этот метод: пропущенную запись
    нельзя закрыть как успех.
    """

    may_commit = (lambda: self._glossary_writable(op_id)) if op_id else None
    if op_id and not await self._glossary_writable(op_id):
        await self._close_cancelled_glossary(op_id)
        log_stage_skipped(None, "glossary_transition", op_id)
        return {"skipped": True}
    try:
        result = await self.glossary.transition(
            version,
            status,
            if_match,
            force=force,
            reason=reason,
            may_commit=may_commit,
        )
    except PreconditionFailed:
        result = await self._transition_already_applied(version, status)
        if result is None:
            raise
    if result.get("skipped"):
        if op_id:
            await self._close_cancelled_glossary(op_id)
        return {"skipped": True}
    remap = await self.begin_remap()
    ref = remap.get("operation")
    return {**result, "remap": ref.get("id") if isinstance(ref, dict) else ref}


async def _transition_already_applied(self, version: str, status: str) -> dict | None:
    """Возвращает текущую голову, если запрошенный переход уже записан.

    `version` — версия релиза. `status` — статус, который просил первый
    запуск: `canary`, `active` или `rejected`. Метод читает голову и не
    меняет её. Если именно эта версия уже в запрошенном статусе, словарь
    совпадает с обычным ответом перехода. Если голова в другом состоянии,
    метод возвращает `None`: вызывающий код поднимает исходную ошибку
    предусловия, потому что писать поверх чужого изменения нельзя.
    """

    head = await self.glossary.ensure()
    applied = False
    if status == "active":
        applied = head.get("active") == version
    elif status == "canary":
        applied = head.get("canary") == version
    elif status == "rejected":
        found = None
        for item in head.get("history") or []:
            if item.get("version") == version:
                found = item.get("status")
        applied = found == "rejected"
    if not applied:
        return None
    return {
        "version": version,
        "status": status,
        "state": state_of(head),
        "etag": f"h-{head['seq']}",
    }


async def begin_proposal_decision(
    self, decisions: list, actor: Actor, *, queue: str
) -> Accepted:
    """Ставит принятие пакета предложений в ту же очередь, что и переход релиза.

    `decisions` — список решений. В каждом элементе указаны идентификатор
    предложения и решение `accept` или `reject`. Новый текст метки и
    понятие можно не передавать. `actor` — пользователь и клиент, от имени
    которых записывается операция. `queue` — имя очереди Taskiq. Сюда
    попадает только пакет, в котором есть хотя бы одно принятие. Пакет из
    одних отказов маршрут обрабатывает синхронно и этот метод не вызывает.
    Заголовок If-Match для решения предложений не сверяется.

    Возвращает `Accepted`: тело операции `glossary.validate`. HTTP-слой
    отвечает 202 и заголовками `Operation-Location` и `Retry-After`.
    Воркер проводит теневую проверку принятых правок: сравнивает новый
    глоссарий с активным на загруженных книгах и обновляет метку живости.
    Если проверка зависших операций уже закрыла операцию или стоит флаг
    отмены `fas:op:{id}:cancel`, релиз не активируется и успех не пишется.
    Если проверка прошла, активируется один общий релиз и запускается
    пересчёт книг. Если проверка нашла регресс, предложения остаются
    открытыми с пометкой `blocked: glossary_regression`, а операция
    завершается успешно: отказ записан в результате, а не как провал.
    Ошибка решения, например отсутствующее или уже решённое предложение,
    закрывает операцию со статусом `failed`. Если очередь не настроена,
    метод поднимает `dependency_unavailable`.
    """

    return await self._submit(
        "glossary.validate",
        queue,
        actor,
        {"stage": "glossary.decide", "stage_args": {"decisions": decisions}},
    )


async def perform_proposal_decision(
    self, decisions: list, *, op_id: str | None = None
) -> dict:
    """Решает пакет предложений. Этот метод вызывает воркер, не HTTP-запрос.

    `decisions` — тот же список, что принял запрос. `op_id` — идентификатор
    операции `glossary.validate`. Если идентификатора нет, запись разрешена.

    Перед записью метод проверяет, что операция не отменена и не закрыта.
    Если запись пропущена, метод возвращает `{"skipped": True}` и не
    активирует релиз. Кандидат, уже записанный до теневой проверки, при
    этом остаётся. Иначе метод сохраняет отрицательные примеры, при
    активном релизе запускает пересчёт книг и возвращает результат решения.
    Успех операции записывает воркер. Ошибку отсутствующего или уже
    решённого предложения метод поднимает наружу.
    """

    may_commit = (lambda: self._glossary_writable(op_id)) if op_id else None
    if op_id and not await self._glossary_writable(op_id):
        await self._close_cancelled_glossary(op_id)
        log_stage_skipped(None, "glossary_decide", op_id)
        return {"skipped": True}
    result = await self.glossary.decide_proposals(decisions, may_commit=may_commit)
    if result.get("skipped"):
        if op_id:
            await self._close_cancelled_glossary(op_id)
        return {"skipped": True}
    await self.learning.proposals_rejected(result.pop("rejected", []))
    release = result.get("release") or {}
    if release.get("status") == "active":
        remap = await self.begin_remap()
        ref = remap.get("operation")
        result = {**result, "remap": ref.get("id") if isinstance(ref, dict) else ref}
    return result


async def reject_glossary_busy(self) -> None:
    """Не пускает второй переход, пока идёт операция по глоссарию.

    `glossary.validate` и `glossary.remap` видны без замка хранилища.
    Если такая операция уже выполняется, метод поднимает ошибку 409
    `glossary_busy`. Запрос возвращается сразу и не ждёт, пока теневая
    проверка отпустит замок.
    """

    for kind in ("glossary.validate", "glossary.remap"):
        if await self.ops.list_ops(kind=kind, job_id=None, status="running"):
            raise GlossaryBusy("уже идёт операция по глоссарию")


transition_already_applied = _transition_already_applied
