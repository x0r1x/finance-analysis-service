"""Справедливость очереди interactive: одна задача пользователя в stream (§4.13.5)."""

from __future__ import annotations

import json

import redis.asyncio as redis_async
from redis.exceptions import ResponseError

from finance_analysis.adapters.queue.names import CONSUMER_GROUP
from finance_analysis.domain.errors import DependencyUnavailable, RateLimited

_ADMIT = """
local n = redis.call('INCR', KEYS[1])
if n > tonumber(ARGV[1]) then
  redis.call('DECR', KEYS[1])
  return -1
end
redis.call('INCR', KEYS[2])
return n
"""

_ROLLBACK = """
local n = redis.call('DECR', KEYS[1])
if n < 0 then
  redis.call('SET', KEYS[1], '0')
end
local opened = redis.call('DECR', KEYS[2])
if opened < 0 then
  redis.call('SET', KEYS[2], '0')
end
return n
"""

_SETTLE = """
local opened = redis.call('DECR', KEYS[1])
if opened < 0 then
  redis.call('SET', KEYS[1], '0')
end
return opened
"""

_COMPLETE = """
local nxt = redis.call('LPOP', KEYS[2])
if nxt then
  redis.call('SET', KEYS[3], '1')
  return nxt
end
local n = redis.call('DECR', KEYS[1])
if n < 0 then
  redis.call('SET', KEYS[1], '0')
end
redis.call('SET', KEYS[3], '0')
return false
"""

# Счётчик и список ожидания меняются только здесь. held — payload уже забран
# из ожидания, но ещё не виден в потоке. open — допуск, который ещё не записан
# в ожидание и не поставлен в поток.
_RELEASE = """
local in_stream = tonumber(ARGV[1]) or 0
local keep = tonumber(ARGV[2]) or 0
local count = tonumber(redis.call('GET', KEYS[1]) or '0') or 0
local wait_len = tonumber(redis.call('LLEN', KEYS[2]) or '0') or 0
local opened = tonumber(redis.call('GET', KEYS[3]) or '0') or 0
local held = tonumber(redis.call('GET', KEYS[4]) or '0') or 0
if opened < 0 then opened = 0 end
if held < 0 then held = 0 end
if in_stream >= held then
  held = 0
  redis.call('SET', KEYS[4], '0')
end
local claim = redis.call('GET', KEYS[5])
if claim then
  local claimed = tostring(claim)
  for i = 3, #ARGV do
    if ARGV[i] == claimed then
      redis.call('DEL', KEYS[5])
    end
  end
end
if in_stream > 0 and wait_len > 0 then
  local seen = {}
  for i = 3, #ARGV do
    seen[ARGV[i]] = true
  end
  local items = redis.call('LRANGE', KEYS[2], 0, -1)
  for _, raw in ipairs(items) do
    local ok, body = pcall(cjson.decode, raw)
    if ok and type(body) == 'table' and body['op_id'] and seen[tostring(body['op_id'])] then
      local removed = redis.call('LREM', KEYS[2], 1, raw)
      if removed > 0 then
        wait_len = wait_len - 1
      end
    end
  end
end
local absent = count - wait_len - in_stream - keep - opened - held
while absent > 0 do
  local left = redis.call('DECR', KEYS[1])
  if left < 0 then
    redis.call('SET', KEYS[1], '0')
    break
  end
  absent = absent - 1
end
if keep > 0 or in_stream > 0 or held > 0 or wait_len <= 0 then
  return false
end
local nxt = redis.call('LPOP', KEYS[2])
if not nxt then
  return false
end
redis.call('SET', KEYS[4], '1')
local decoded, body = pcall(cjson.decode, nxt)
if decoded and type(body) == 'table' and body['op_id'] then
  redis.call('SET', KEYS[5], tostring(body['op_id']), 'EX', '120')
end
return nxt
"""


def fair_keys(queue: str, user_id: str) -> tuple[str, str]:
    return f"fas:fair:n:{queue}:{user_id}", f"fas:fair:wait:{queue}:{user_id}"


def _book(queue: str, user_id: str) -> tuple[str, str, str, str]:
    count, wait = fair_keys(queue, user_id)
    return count, wait, f"fas:fair:open:{queue}:{user_id}", f"fas:fair:held:{queue}:{user_id}"


async def admit(redis, queue: str, user_id: str, limit: int) -> int:
    count_key, _wait, open_key, _held = _book(queue, user_id)
    try:
        admitted = await redis.eval(_ADMIT, 2, count_key, open_key, str(limit))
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


async def rollback(redis, queue: str, user_id: str) -> None:
    count_key, _wait, open_key, _held = _book(queue, user_id)
    await redis.eval(_ROLLBACK, 2, count_key, open_key)


async def settle_open(redis, queue: str, user_id: str) -> None:
    """Допуск уже в ожидании или в потоке и больше не защищает слот."""

    _count, _wait, open_key, _held = _book(queue, user_id)
    await redis.eval(_SETTLE, 1, open_key)


async def complete(redis, queue: str, user_id: str) -> dict | None:
    count_key, wait_key, _open, held_key = _book(queue, user_id)
    nxt = await redis.eval(_COMPLETE, 3, count_key, wait_key, held_key)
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
            raise DependencyUnavailable("группа потребителя очереди не восстановлена") from exc
    found = await _group(redis, queue)
    if found is None:
        raise DependencyUnavailable("группа потребителя очереди не восстановлена")
    return found


def _holds(ident: tuple[int, int], last: tuple[int, int], pending: set[tuple[int, int]]) -> bool:
    return ident in pending or ident > last


async def holders_in_stream(redis, queue: str, user_id: str) -> int:
    """Сколько задач пользователя ещё в потоке: не прочитаны или не подтверждены.

    Подтверждённая запись держателем не считается. После ack её нет в группе,
    а слот остаётся, если процесс не дошёл до complete. Пустой поток группы
    не требует. Если поток не пуст, а группы нет, метод её восстанавливает.
    """

    if int(await redis.xlen(queue) or 0) == 0:
        return 0
    group = await _ensure_group(redis, queue)
    last = _stream_id(_field(group, "last-delivered-id") or "0-0")
    pending = await _pending_ids(redis, queue)
    found = 0
    for msg_id, fields in await redis.xrange(queue):
        if not _holds(_stream_id(msg_id), last, pending):
            continue
        payload = _payload_of(fields)
        user = payload.get("user_id") if payload else None
        if user and str(user) == user_id:
            found += 1
    return found


async def claimed_op(redis, queue: str, user_id: str) -> str | None:
    """Операция, которую сверка уже забрала из ожидания и ещё ставит в поток."""

    raw = await redis.get(f"fas:fair:kick:{queue}:{user_id}")
    if not raw:
        return None
    text = raw.decode() if isinstance(raw, bytes) else str(raw)
    return text or None


async def holder_op_ids(redis, queue: str, user_id: str) -> set[str]:
    """Идентификаторы операций пользователя, которые ещё держат слот в потоке."""

    if int(await redis.xlen(queue) or 0) == 0:
        return set()
    group = await _ensure_group(redis, queue)
    last = _stream_id(_field(group, "last-delivered-id") or "0-0")
    pending = await _pending_ids(redis, queue)
    found: set[str] = set()
    for msg_id, fields in await redis.xrange(queue):
        if not _holds(_stream_id(msg_id), last, pending):
            continue
        payload = _payload_of(fields)
        if not payload:
            continue
        user = payload.get("user_id")
        op_id = payload.get("op_id")
        if user and str(user) == user_id and op_id:
            found.add(str(op_id))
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


async def release_if_holder_gone(
    redis,
    queue: str,
    user_id: str,
    *,
    keep: int = 0,
    covered: set[str] | None = None,
) -> dict | None:
    """Отпускает слоты, держателя которых уже нет в потоке.

    Проверка и изменение счётчика и списка ожидания — один скрипт Redis.
    `keep` — слот операции, которой нет ни в потоке, ни в ожидании: её
    поставят снова, и слот остаётся за ней. `covered` — операции, которые
    уже в потоке: их копии в ожидании снимаются без второго кика. Если
    поток этого пользователя пуст и отдельный слот держать не нужно, метод
    забирает следующий payload из ожидания. Слот за ним сохраняется.
    """

    count_key, wait_key, open_key, held_key = _book(queue, user_id)
    in_stream = await holders_in_stream(redis, queue, user_id)
    nxt = await redis.eval(
        _RELEASE,
        5,
        count_key,
        wait_key,
        open_key,
        held_key,
        f"fas:fair:kick:{queue}:{user_id}",
        str(in_stream),
        str(keep),
        *sorted(covered or ()),
    )
    if not nxt:
        return None
    if isinstance(nxt, bytes):
        nxt = nxt.decode()
    return json.loads(nxt)
