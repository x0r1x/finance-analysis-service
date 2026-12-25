"""Справедливость очереди interactive: одна задача пользователя в stream (§4.13.5)."""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files

import redis.asyncio as redis_async
from redis.exceptions import ResponseError

from finance_analysis.adapters.queue.names import CONSUMER_GROUP
from finance_analysis.domain.kernel import DependencyUnavailable, RateLimited


@cache
def _lua(name: str) -> str:
    script = files("finance_analysis.adapters.queue").joinpath("lua", f"{name}.lua")
    return script.read_text(encoding="utf-8")


_ADMIT = _lua("admit")
_ROLLBACK = _lua("rollback")
_SETTLE = _lua("settle")
_COMPLETE = _lua("complete")
_RELEASE = _lua("release")
_CLAIM = _lua("claim")
_PARK = _lua("park")
_RELEASE_CLAIM = _lua("release_claim")


async def _eval(redis, source: str, keys: list, args: list):
    return await redis.register_script(source)(keys=keys, args=args)


def fair_keys(queue: str, user_id: str) -> tuple[str, str]:
    return f"fas:fair:n:{queue}:{user_id}", f"fas:fair:wait:{queue}:{user_id}"


def _book(queue: str, user_id: str) -> tuple[str, str, str, str]:
    count, wait = fair_keys(queue, user_id)
    return (
        count,
        wait,
        f"fas:fair:open:{queue}:{user_id}",
        f"fas:fair:held:{queue}:{user_id}",
    )


def _kick_key(queue: str, user_id: str) -> str:
    return f"fas:fair:kick:{queue}:{user_id}"


def _own_key(queue: str, user_id: str) -> str:
    return f"fas:fair:own:{queue}:{user_id}"


def _slot_key(queue: str, user_id: str) -> str:
    """Владелец допуска до завершения работы, независимо от срока брони отправки."""
    return f"fas:fair:slot:{queue}:{user_id}"


def _open_ops_key(queue: str, user_id: str) -> str:
    return f"fas:fair:open-ops:{queue}:{user_id}"


def _object(raw) -> dict | None:
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode()
    return json.loads(raw)


async def admit(
    redis, queue: str, user_id: str, limit: int, op_id: str | None = None
) -> int:
    count_key, _wait, open_key, _held = _book(queue, user_id)
    try:
        admitted = await _eval(
            redis,
            _ADMIT,
            [
                count_key,
                open_key,
                _open_ops_key(queue, user_id),
                _slot_key(queue, user_id),
            ],
            [str(limit), op_id or ""],
        )
    except redis_async.RedisError as exc:
        raise DependencyUnavailable("Redis недоступен") from exc
    number = int(admitted)
    if number < 0:
        raise RateLimited(
            f"в очереди {queue} у пользователя уже {limit} задач",
            extra={"limit": limit},
        )
    return number


async def push_waiting(redis, queue: str, user_id: str, payload: dict) -> None:
    _count, wait_key = fair_keys(queue, user_id)
    await redis.rpush(wait_key, json.dumps(payload, ensure_ascii=False))


async def rollback(redis, queue: str, user_id: str, op_id: str | None = None) -> None:
    count_key, _wait, open_key, _held = _book(queue, user_id)
    await _eval(
        redis,
        _ROLLBACK,
        [count_key, open_key, _open_ops_key(queue, user_id), _slot_key(queue, user_id)],
        [op_id or ""],
    )


async def settle_open(
    redis, queue: str, user_id: str, op_id: str | None = None
) -> None:
    """Допуск уже в ожидании или в потоке и больше не защищает слот."""

    _count, _wait, open_key, _held = _book(queue, user_id)
    await _eval(
        redis, _SETTLE, [open_key, _open_ops_key(queue, user_id)], [op_id or ""]
    )


async def claim_delivery(
    redis, queue: str, user_id: str, op_id: str, *, from_wait: bool = False
) -> bool:
    """Право поставить op_id в поток есть только у одного процесса."""

    _count, _wait, _open, held_key = _book(queue, user_id)
    won = await _eval(
        redis,
        _CLAIM,
        [_own_key(queue, user_id), _kick_key(queue, user_id), held_key],
        [op_id, "1" if from_wait else "0"],
    )
    return bool(int(won or 0))


async def release_claim(
    redis, queue: str, user_id: str, op_id: str, *, delivered: bool
) -> None:
    """Отпускает право на kick. Доставленную операцию снимает и с held, сбойный kick — нет."""

    _count, _wait, _open, held_key = _book(queue, user_id)
    await _eval(
        redis,
        _RELEASE_CLAIM,
        [_own_key(queue, user_id), _kick_key(queue, user_id), held_key],
        [op_id, "1" if delivered else "0"],
    )


async def deliver_once(
    redis, queue: str, user_id: str, op_id: str, kick, *, from_wait: bool = False
) -> bool:
    """Один claim на op_id. Повторный kick, в том числе исходный submit, сообщение не дублирует."""

    if not await claim_delivery(redis, queue, user_id, op_id, from_wait=from_wait):
        return False
    try:
        await kick()
    except Exception:
        await release_claim(redis, queue, user_id, op_id, delivered=False)
        raise
    if await stream_has_op(redis, queue, op_id):
        await release_claim(redis, queue, user_id, op_id, delivered=True)
    return True


async def stream_has_op(redis, queue: str, op_id: str) -> bool:
    """Операция уже записана в поток, подтверждена она или нет."""

    for _msg_id, fields in await redis.xrange(queue):
        payload = _payload_of(fields)
        if payload and str(payload.get("op_id") or "") == op_id:
            return True
    return False


async def park_once(redis, queue: str, user_id: str, payload: dict) -> None:
    """Кладёт payload в wait, если этой операции там ещё нет."""

    _count, wait_key = fair_keys(queue, user_id)
    await _eval(
        redis,
        _PARK,
        [wait_key, _kick_key(queue, user_id)],
        [json.dumps(payload, ensure_ascii=False)],
    )


async def complete(
    redis, queue: str, user_id: str, op_id: str | None = None
) -> dict | None:
    count_key, wait_key, _open, held_key = _book(queue, user_id)
    return _object(
        await _eval(
            redis,
            _COMPLETE,
            [
                count_key,
                wait_key,
                held_key,
                _kick_key(queue, user_id),
                _slot_key(queue, user_id),
            ],
            [op_id or ""],
        )
    )


def _text(value) -> str:
    if isinstance(value, bytes):
        return value.decode()
    return str(value)


def _pairs(row) -> dict:
    if isinstance(row, dict):
        return row
    if isinstance(row, (list, tuple)):
        flat = list(row)
        return dict(zip(flat[0::2], flat[1::2], strict=False))
    return {}


def _field(mapping, name: str):
    if name in mapping:
        return mapping[name]
    return mapping.get(name.encode())


def _stream_id(value) -> tuple[int, int]:
    text = _text(value)
    millis, _, seq = text.partition("-")
    try:
        return int(millis), int(seq or 0)
    except ValueError:
        return 0, 0


def _payload_of(fields) -> dict | None:
    if not fields:
        return None
    data = fields.get(b"data", fields.get("data"))
    if isinstance(data, bytes):
        data = data.decode()
    if not isinstance(data, str):
        return None
    try:
        body = json.loads(data)
    except json.JSONDecodeError:
        return None
    args = body.get("args") or []
    payload = args[0] if args and isinstance(args[0], dict) else body.get("kwargs")
    if isinstance(payload, dict):
        return payload
    return None


async def _group(redis, queue: str):
    try:
        groups = await redis.xinfo_groups(queue)
    except ResponseError as exc:
        raise DependencyUnavailable("группа потребителя очереди не прочитана") from exc
    for row in groups or []:
        item = _pairs(row)
        if _text(_field(item, "name") or "") == CONSUMER_GROUP:
            return item
    return None


async def _ensure_group(redis, queue: str):
    """Группа `fas` есть, либо создана с курсора `$`.

    Курсор 0-0 без группы считал бы каждую запись держателем. Если группу
    создать нельзя, это ошибка, а не пустой курсор.
    """

    found = await _group(redis, queue)
    if found is not None:
        return found
    try:
        await redis.xgroup_create(queue, CONSUMER_GROUP, id="$", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise DependencyUnavailable(
                "группа потребителя очереди не восстановлена"
            ) from exc
    found = await _group(redis, queue)
    if found is None:
        raise DependencyUnavailable("группа потребителя очереди не восстановлена")
    return found


def _holds(
    ident: tuple[int, int], last: tuple[int, int], pending: set[tuple[int, int]]
) -> bool:
    return ident in pending or ident > last


async def _each_holder(redis, queue: str, user_id: str):
    """Payload пользователя, который ещё держит слот: не прочитан или не подтверждён."""

    if int(await redis.xlen(queue) or 0) == 0:
        return
    group = await _ensure_group(redis, queue)
    last = _stream_id(_field(group, "last-delivered-id") or "0-0")
    pending = await _pending_ids(redis, queue)
    for msg_id, fields in await redis.xrange(queue):
        if not _holds(_stream_id(msg_id), last, pending):
            continue
        payload = _payload_of(fields)
        user = payload.get("user_id") if payload else None
        if user and str(user) == user_id:
            yield payload


async def holders_in_stream(redis, queue: str, user_id: str) -> int:
    """Сколько задач пользователя ещё в потоке: не прочитаны или не подтверждены.

    Подтверждённая запись держателем не считается. После ack её нет в группе,
    а слот остаётся, если процесс не дошёл до complete. Пустой поток группы
    не требует. Если поток не пуст, а группы нет, метод её восстанавливает.
    """

    found = 0
    async for _payload in _each_holder(redis, queue, user_id):
        found += 1
    return found


async def held_op(redis, queue: str, user_id: str) -> str | None:
    """Операция, которую забрали из ожидания и ещё не записали в поток."""

    raw = await redis.get(_book(queue, user_id)[3])
    if not raw:
        return None
    text = _text(raw)
    if not text or text == "0":
        return None
    return text


async def claimed_op(redis, queue: str, user_id: str) -> str | None:
    """Операция с ограниченной по времени бронью на отправку."""

    key = _kick_key(queue, user_id)
    async with redis.pipeline(transaction=True) as pipe:
        raw, ttl = await pipe.get(key).pttl(key).execute()
    if not raw or ttl <= 0:
        return None
    text = _text(raw)
    return text or None


async def unread_messages(redis, queue: str):
    """Непрочитанный хвост группы и возраст сообщений по часам Redis."""
    if not await redis.xlen(queue):
        return
    group = await _group(redis, queue)
    if not group or _field(group, "lag") == 0:
        return
    cursor = "(" + _text(_field(group, "last-delivered-id"))
    seconds, micros = await redis.time()
    now = seconds * 1000 + micros // 1000
    while rows := await redis.xrange(queue, cursor, str(now), count=128):
        for msg_id, fields in rows:
            yield fields, now - _stream_id(msg_id)[0]
        cursor = "(" + _text(rows[-1][0])


async def holder_op_ids(redis, queue: str, user_id: str) -> set[str]:
    """Идентификаторы операций пользователя, которые ещё держат слот в потоке."""

    found: set[str] = set()
    async for payload in _each_holder(redis, queue, user_id):
        op_id = payload.get("op_id")
        if op_id:
            found.add(str(op_id))
    return found


async def _pending_ids(redis, queue: str) -> set[tuple[int, int]]:
    try:
        summary = await redis.xpending(queue, CONSUMER_GROUP)
    except ResponseError as exc:
        raise DependencyUnavailable("ожидание группы потребителя не прочитано") from exc
    if isinstance(summary, dict):
        total = int(_field(summary, "pending") or 0)
    elif isinstance(summary, (list, tuple)) and summary:
        total = int(summary[0] or 0)
    else:
        total = 0
    if total <= 0:
        return set()
    try:
        rows = await redis.xpending_range(
            queue, CONSUMER_GROUP, min="-", max="+", count=total
        )
    except ResponseError as exc:
        raise DependencyUnavailable("ожидание группы потребителя не прочитано") from exc
    found = set()
    for row in rows:
        item = row if isinstance(row, dict) else _pairs(row)
        msg_id = _field(item, "message_id")
        if msg_id is not None:
            found.add(_stream_id(msg_id))
    return found


async def release_if_holder_gone(
    redis,
    queue: str,
    user_id: str,
    *,
    keep: int = 0,
    covered: set[str] | None = None,
    resolving: set[str] | None = None,
    terminal_held: str | None = None,
) -> dict | None:
    """Отпускает слоты, держателя которых уже нет в потоке.

    Проверка и изменение счётчика и списка ожидания — один скрипт Redis.
    `keep` — слот операции, которой нет ни в потоке, ни в ожидании: её
    поставят снова, и слот остаётся за ней. `covered` — операции, которые
    уже в потоке: их копии в ожидании снимаются без второго кика. Если
    поток этого пользователя пуст и отдельный слот держать не нужно, метод
    забирает следующий payload из ожидания. Слот за ним сохраняется.
    `terminal_held` снимает резерв завершённой операции только без отправителя.
    """

    count_key, wait_key, open_key, held_key = _book(queue, user_id)
    in_stream = await holders_in_stream(redis, queue, user_id)
    covered_ids = sorted(covered or ())
    resolving_ids = sorted(resolving or ())
    nxt = await _eval(
        redis,
        _RELEASE,
        [
            count_key,
            wait_key,
            open_key,
            held_key,
            _kick_key(queue, user_id),
            _open_ops_key(queue, user_id),
            _own_key(queue, user_id),
            _slot_key(queue, user_id),
        ],
        [
            str(in_stream),
            str(keep),
            str(len(covered_ids)),
            *covered_ids,
            str(len(resolving_ids)),
            *resolving_ids,
            terminal_held or "",
        ],
    )
    return _object(nxt)
