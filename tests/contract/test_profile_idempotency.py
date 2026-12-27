"""Повтор PUT профиля возвращает квитанцию исходной записи."""

import asyncio
from uuid import uuid4

import pytest

from tests.contract.conftest import _client

pytestmark = pytest.mark.asyncio

_ACTOR = {"X-User-Id": "alex", "X-Client-Id": "desk"}
_CREATE = {**_ACTOR, "If-None-Match": "*", "Idempotency-Key": "k1"}
_BODY = {"sign_convention": "outflow_positive", "marker_class": "actual"}


async def test_profile_key_rejects_other_target_or_body_without_losing_receipt(app):
    async with _client(app) as client:

        async def create(name, headers=_CREATE, body=_BODY):
            return await client.put(f"/v1/profiles/{name}", headers=headers, json=body)

        first = await create("alpha")
        assert first.status_code == 200, first.text
        assert (await create("alpha")).json() == first.json()
        other = await create("beta")
        assert other.status_code == 422, other.text
        assert other.json()["code"] == "idempotency_key_reused"
        assert "alpha" not in other.text
        assert (await client.get("/v1/profiles/beta")).status_code == 404
        changed = await create("alpha", body={**_BODY, "marker_class": "plan"})
        assert changed.status_code == 422, changed.text
        assert changed.json()["code"] == "idempotency_key_reused"
        invalid = await create("bad-id")
        assert invalid.status_code == 400
        assert invalid.json()["code"] == "invalid_id"
        assert (await create("alpha")).json() == first.json()
        fresh = await create("beta", {**_CREATE, "Idempotency-Key": "k2"})
        assert fresh.status_code == 200, fresh.text
        for name, receipt in (("alpha", first), ("beta", fresh)):
            assert receipt.json()["id"] == name
            current = await client.get(f"/v1/profiles/{name}")
            assert current.json() == {
                "id": name,
                "version": f"{name}@p-1",
                "body": _BODY,
            }


async def test_profile_replay_keeps_original_etag_after_update(app):
    path = "/v1/profiles/report_2"
    update = {**_ACTOR, "If-Match": "p-1", "Idempotency-Key": "replace"}
    body = {"sheet_class": {"ДДС – факт": "отчётность", "Budget": "assumptions"}}
    async with _client(app) as client:
        first = await client.put(path, headers=_CREATE, json=_BODY)
        assert first.status_code == 200, first.text
        second = await client.put(path, headers=update, json=body)
        assert second.status_code == 200, second.text
        assert second.headers["etag"] == "p-2"
        stale = await client.put(
            path, headers={**update, "Idempotency-Key": "new"}, json=body
        )
        assert stale.status_code == 412
        assert stale.json()["etag"] == "p-2"
        for headers, payload, original in (
            (_CREATE, _BODY, first),
            (update, body, second),
        ):
            replay = await client.put(path, headers=headers, json=payload)
            assert replay.status_code == 200
            assert replay.json() == original.json()
            assert replay.headers.get("etag") == original.headers["etag"]
        current = await client.get(path)
        assert current.json()["version"] == "report_2@p-2"
        assert current.json()["body"]["sheet_class"] == {
            "ДДС – факт": "reporting",
            "Budget": "assumptions",
        }


async def test_profile_admin_gate_and_actor_scope_apply_before_replay(app, settings):
    settings.fas_admin_token = uuid4().hex
    admin = {**_CREATE, "X-Admin-Token": settings.fas_admin_token}
    path = "/v1/profiles/private"
    async with _client(app) as client:
        first = await client.put(path, headers=admin, json=_BODY)
        assert first.status_code == 200
        denied = await client.put(path, headers=_CREATE, json=_BODY)
        assert denied.status_code == 403
        assert denied.json()["code"] == "admin_token_required"
        for change in ({"X-User-Id": "sam"}, {"X-Client-Id": "mobile"}):
            independent = await client.put(
                path, headers={**admin, **change}, json=_BODY
            )
            assert independent.status_code == 412
        replay = await client.put(path, headers=admin, json=_BODY)
        assert replay.json() == first.json()


async def test_profile_pending_request_excludes_concurrent_write(
    app, local_service, monkeypatch
):
    started = asyncio.Event()
    release = asyncio.Event()
    original = local_service.glossary.put_profile
    calls = []

    async def hold(name, *args, **kwargs):
        calls.append(name)
        if len(calls) == 1:
            started.set()
            await release.wait()
        return await original(name, *args, **kwargs)

    monkeypatch.setattr(local_service.glossary, "put_profile", hold)
    async with _client(app) as client:

        async def create(name):
            return await client.put(f"/v1/profiles/{name}", headers=_CREATE, json=_BODY)

        writer = asyncio.create_task(create("annual"))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            pending = await create("annual")
            assert pending.status_code == 409
            assert pending.json()["code"] == "request_in_progress"
            other = await create("annual_2")
            assert other.status_code == 422
            assert other.json()["code"] == "idempotency_key_reused"
        finally:
            release.set()
            first = await writer
        assert first.status_code == 200
        assert (await create("annual")).json() == first.json()
        assert calls == ["annual"]


async def test_profile_actor_boundaries_do_not_depend_on_colon_placement(app):
    async with _client(app) as client:

        async def create(name, user, device):
            headers = {
                **_CREATE,
                "X-User-Id": user,
                "X-Client-Id": device,
                "Idempotency-Key": "budget:review:1",
            }
            return await client.put(f"/v1/profiles/{name}", headers=headers, json=_BODY)

        first = await create("annual", "north:ops", "desk")
        assert first.status_code == 200
        independent = await create("annual", "north", "ops:desk")
        assert independent.status_code == 412, independent.text
        second = await create("interim", "north", "ops:desk")
        assert second.status_code == 200, second.text
        assert second.json()["id"] == "interim"
        assert (await create("annual", "north:ops", "desk")).json() == first.json()
        assert (await create("interim", "north", "ops:desk")).json() == second.json()
