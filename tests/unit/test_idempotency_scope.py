"""Разделение пользователя и клиента в квитанциях Redis при обновлении API."""

import asyncio
import hashlib
import json

import pytest

from finance_analysis.domain.book import Actor
from finance_analysis.domain.kernel import IdempotencyReused, RequestInProgress

pytestmark = pytest.mark.asyncio

_A = Actor("north:ops", "desk")
_B = Actor("north", "ops:desk")
_REQUEST = ("POST", "/v1/books/{job_id}/decisions", "unit:2028", b"{}")
_OLD = "fas:idem:north:ops:desk:POST:/v1/books/{job_id}/decisions:unit:2028"


@pytest.mark.parametrize("status", ["pending", "done"])
async def test_ambiguous_legacy_receipt_blocks_both_actors(redis_runtime, status):
    digest = hashlib.sha256(_REQUEST[-1]).hexdigest()
    value = json.dumps({"hash": digest, "status": status, "response": {"seq": 7}})
    await redis_runtime.redis.set(_OLD, value, ex=60)
    for actor in (_A, _B):
        with pytest.raises(IdempotencyReused):
            await redis_runtime.idem_begin(actor, *_REQUEST)
    assert await redis_runtime.redis.get(_OLD) == value.encode()
    assert 0 < await redis_runtime.redis.ttl(_OLD) <= 60


async def test_distinct_leases_and_rollback_guard(redis_runtime, settings):
    api = redis_runtime
    assert await api.idem_begin(_A, *_REQUEST, owner="one") is None
    assert await api.idem_begin(_B, *_REQUEST, owner="two") is None
    with pytest.raises(RequestInProgress):
        await api.idem_begin(_A, *_REQUEST)
    await api.idem_abort(_A, *_REQUEST, owner="one")
    with pytest.raises(RequestInProgress):
        await api.idem_begin(_B, *_REQUEST)
    await api.idem_finish(_B, *_REQUEST, {"seq": 7}, 202, owner="two")
    assert await api.idem_begin(_A, *_REQUEST, owner="three") is None
    assert await api.redis.ttl(_OLD) >= settings.idempotency_ttl - 2
    await api.idem_finish(_A, *_REQUEST, {"seq": 9}, 202, owner="one")
    await api.idem_abort(_A, *_REQUEST, owner="one")
    with pytest.raises(RequestInProgress):
        await api.idem_begin(_A, *_REQUEST)
    await api.idem_finish(_A, *_REQUEST, {"seq": 3}, 202, owner="three")
    for actor, seq in ((_A, 3), (_B, 7)):
        receipt = await api.idem_begin(actor, *_REQUEST)
        assert receipt["response"] == {"seq": seq}
    # Старая версия должна отклонить любой запрос ещё при сравнении хеша.
    guard = json.loads(await api.redis.get(_OLD))
    assert len(guard["hash"]) != 64
    assert "response" not in guard
    assert await api.redis.ttl(_OLD) >= settings.idempotency_ttl - 2


async def test_renewal_protects_scoped_lease_and_legacy_key(redis_runtime, monkeypatch):
    api = redis_runtime
    monkeypatch.setattr(api, "_idem_pending_ttl", lambda: 6)
    await api.idem_begin(_A, *_REQUEST, owner="writer")
    keys = [k async for k in api.redis.scan_iter(match="fas:idem:*")]
    assert len(keys) == 2 and _OLD.encode() in keys
    for key in keys:
        await api.redis.pexpire(key, 4500)
    async with api.idem_keepalive(_A, *_REQUEST, "writer"):
        async with asyncio.timeout(5):
            for key in keys:
                while await api.redis.pttl(key) <= 4500:
                    await asyncio.sleep(0.02)
    with pytest.raises(RequestInProgress):
        await api.idem_begin(_A, *_REQUEST)
