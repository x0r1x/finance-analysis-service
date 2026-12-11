"""Справедливость очереди interactive: одна задача пользователя в stream (§4.13.5)."""

from __future__ import annotations

import json

import redis.asyncio as redis_async
from redis.exceptions import ResponseError

from finance_analysis.adapters.queue.names import CONSUMER_GROUP
from finance_analysis.domain.errors import RateLimited

_ADMIT = """
local n = redis.call('INCR', KEYS[1])
if n > tonumber(ARGV[1]) then
  redis.call('DECR', KEYS[1])
  return -1
end
return n
"""

_COMPLETE = """
local nxt = redis.call('LPOP', KEYS[2])
if nxt then
  return nxt
end
local n = redis.call('DECR', KEYS[1])
if n < 0 then
  redis.call('SET', KEYS[1], '0')
end
return false
"""


def fair_keys(queue: str, user_id: str) -> tuple[str, str]:
    return f"fas:fair:n:{queue}:{user_id}", f"fas:fair:wait:{queue}:{user_id}"


async def admit(redis, queue: str, user_id: str, limit: int) -> int:
    count_key, _wait = fair_keys(queue, user_id)
    try:
        admitted = await redis.eval(_ADMIT, 1, count_key, str(limit))
    except redis_async.RedisError as exc:
        from finance_analysis.domain.errors import DependencyUnavailable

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


async def rollback(redis, queue: str, user_id: str) -> None:
    count_key, _wait = fair_keys(queue, user_id)
    remaining = int(await redis.decr(count_key))
    if remaining < 0:
        await redis.set(count_key, 0)


async def complete(redis, queue: str, user_id: str) -> dict | None:
    count_key, wait_key = fair_keys(queue, user_id)
    nxt = await redis.eval(_COMPLETE, 2, count_key, wait_key)
    if not nxt:
        return None
    if isinstance(nxt, bytes):
        nxt = nxt.decode()
    return json.loads(nxt)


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


def _user_of(fields) -> str | None:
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
    if not isinstance(payload, dict):
        return None
    user = payload.get("user_id")
    return str(user) if user else None


async def holders_in_stream(redis, queue: str, user_id: str) -> int:
    """Сколько задач пользователя ещё в потоке: не прочитаны или не подтверждены.

    Подтверждённая запись держателем не считается. После ack её нет в группе,
    а слот остаётся, если процесс не дошёл до complete.
    """

    if int(await redis.xlen(queue) or 0) == 0:
        return 0
    try:
        groups = await redis.xinfo_groups(queue)
    except ResponseError:
        groups = []
    group = None
    for row in groups or []:
        item = _pairs(row)
        if _text(_field(item, "name") or "") == CONSUMER_GROUP:
            group = item
            break
    pending: set[tuple[int, int]] = set()
    last = (0, 0)
    if group is not None:
        last = _stream_id(_field(group, "last-delivered-id") or "0-0")
        pending = await _pending_ids(redis, queue)
    found = 0
    for msg_id, fields in await redis.xrange(queue):
        ident = _stream_id(msg_id)
        if ident not in pending and ident <= last:
            continue
        if _user_of(fields) == user_id:
            found += 1
    return found


async def _pending_ids(redis, queue: str) -> set[tuple[int, int]]:
    try:
        summary = await redis.xpending(queue, CONSUMER_GROUP)
    except ResponseError:
        return set()
    if isinstance(summary, dict):
        total = int(_field(summary, "pending") or 0)
    elif isinstance(summary, (list, tuple)) and summary:
        total = int(summary[0] or 0)
    else:
        total = 0
    if total <= 0:
        return set()
    rows = await redis.xpending_range(queue, CONSUMER_GROUP, min="-", max="+", count=total)
    found = set()
    for row in rows:
        item = row if isinstance(row, dict) else _pairs(row)
        msg_id = _field(item, "message_id")
        if msg_id is not None:
            found.add(_stream_id(msg_id))
    return found


async def release_if_holder_gone(redis, queue: str, user_id: str, *, keep: int = 0) -> dict | None:
    """Отпускает слоты, держателя которых уже нет в потоке.

    `keep` — слот операции, которой нет ни в потоке, ни в ожидании: её
    поставят снова, и слот остаётся за ней. Если поток этого пользователя
    пуст и отдельный слот держать не нужно, метод забирает следующий
    payload из ожидания. Слот за ним сохраняется.
    """

    count_key, wait_key = fair_keys(queue, user_id)
    in_stream = await holders_in_stream(redis, queue, user_id)
    count = int(await redis.get(count_key) or 0)
    wait_len = int(await redis.llen(wait_key) or 0)
    absent = count - wait_len - in_stream - keep
    while absent > 0:
        left = int(await redis.decr(count_key))
        if left < 0:
            await redis.set(count_key, 0)
            break
        absent -= 1
    if keep or in_stream or wait_len <= 0:
        return None
    nxt = await redis.lpop(wait_key)
    if not nxt:
        return None
    if isinstance(nxt, bytes):
        nxt = nxt.decode()
    return json.loads(nxt)
