"""Shadow-гейт не активирует релиз, который роняет покрытие или переносит понятие на другую строку."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from finance_analysis.adapters.api.app import create_app
from finance_analysis.domain.book import Actor
from tests.books import job_id

pytestmark = pytest.mark.asyncio
RVI = job_id("rvi")
HEADERS = {"X-User-Id": "alex", "X-Client-Id": "desk"}


async def test_shadow_gate_blocks_regression_over_http(
    settings, local_service, redis_runtime, task_workers
):
    await local_service.glossary.bootstrap()
    await local_service.perform_load(RVI, actor=Actor(), fence=1)
    await local_service.settle()
    app = create_app(settings, service=local_service, support=redis_runtime)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://fas"
    ) as client:
        state = (await client.get("/v1/glossary", headers=HEADERS)).json()
        # «Total debt service» — единственная основная строка debt_service. Снятие alt роняет покрытие.
        released = await client.post(
            "/v1/glossary/releases",
            headers={**HEADERS, "If-Match": state["etag"]},
            json={
                "ops": [
                    {
                        "op": "remove_label",
                        "concept": "debt_service",
                        "kind": "alt",
                        "lang": "en",
                        "text": "Total debt service",
                    }
                ]
            },
        )
        assert released.status_code == 200, released.text
        version, etag = released.json()["version"], released.json()["etag"]
        blocked = await client.post(
            "/v1/glossary/transitions",
            headers={**HEADERS, "If-Match": etag},
            json={"version": version, "status": "active"},
        )
        assert blocked.status_code == 202, blocked.text
        failed = await local_service.ops.wait_op(blocked.json()["id"], 120_000)
        assert failed["status"] == "failed", failed
        assert failed["error"]["code"] == "glossary_regression"
        assert failed["error"]["type"] == "urn:fas:problem:glossary_regression"
        assert f"coverage_down:{RVI}" in failed["error"]["shadow"]["reasons"]
        view = await client.get(f"/v1/glossary/releases/{version}", headers=HEADERS)
        assert view.json()["shadow"]["passed"] is False
        no_reason = await client.post(
            "/v1/glossary/transitions",
            headers={**HEADERS, "If-Match": etag},
            json={"version": version, "status": "active", "force": True},
        )
        assert no_reason.status_code == 400
        forced = await client.post(
            "/v1/glossary/transitions",
            headers={**HEADERS, "If-Match": etag},
            json={
                "version": version,
                "status": "active",
                "force": True,
                "reason": "методолог: метка снята осознанно",
            },
        )
        assert forced.status_code == 202, forced.text
        done = await local_service.ops.wait_op(forced.json()["id"], 120_000)
        assert done["status"] == "succeeded", done
        events = (await client.get("/v1/glossary/events", headers=HEADERS)).json()[
            "events"
        ]
        assert events[-1]["force"] is True and events[-1]["reason"]
        labels = (
            await client.get(
                "/v1/glossary/labels", headers=HEADERS, params={"q": "денежный поток"}
            )
        ).json()["labels"]
        assert labels and all(
            item["provenance"]["origin"] == "base_git" for item in labels
        )


async def test_shadow_gate_blocks_metric_concept_moving_to_another_row(local_service):
    await local_service.perform_load(RVI, actor=Actor(), fence=1)
    await local_service.settle()
    state = await local_service.glossary.bootstrap()
    released = await local_service.glossary.release(
        [
            {
                "op": "remove_label",
                "concept": "debt_service",
                "kind": "alt",
                "lang": "en",
                "text": "Total debt service",
            },
            {
                "op": "add_label",
                "concept": "debt_service",
                "kind": "alt",
                "lang": "en",
                "text": "Total uses of funds",
            },
        ],
        f"h-{state['seq']}",
    )
    report = await local_service.evaluator.shadow(released["version"])
    assert report["passed"] is False
    assert f"primary_moved:{RVI}" in report["reasons"]
    moved = report["books"][0]["metric_concepts_moved"]
    assert moved[0]["concept"] == "debt_service" and moved[0]["path"].endswith(
        "Total uses of funds"
    )
