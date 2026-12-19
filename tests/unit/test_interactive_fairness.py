"""Лимит справедливости интерактивной очереди."""

import pytest


async def test_interactive_fairness_limit(redis_runtime):
    from finance_analysis.adapters.queue.broker.fairness import (
        admit,
        complete,
        push_waiting,
    )
    from finance_analysis.domain.kernel import RateLimited

    redis = redis_runtime.redis
    user = "fair-user"
    queue = "fas:interactive"
    first = await admit(redis, queue, user, 2)
    second = await admit(redis, queue, user, 2)
    assert (first, second) == (1, 2)
    with pytest.raises(RateLimited):
        await admit(redis, queue, user, 2)
    await push_waiting(
        redis,
        queue,
        user,
        {"op_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV", "queue": queue, "user_id": user},
    )
    nxt = await complete(redis, queue, user)
    assert nxt["op_id"] == "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    assert await complete(redis, queue, user) is None
    await redis.delete(f"fas:fair:n:{queue}:{user}", f"fas:fair:wait:{queue}:{user}")
