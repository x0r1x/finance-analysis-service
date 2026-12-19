from __future__ import annotations

import json
from datetime import datetime

from finance_analysis.application import keys
from finance_analysis.application.gc import gc_incomplete
from finance_analysis.domain.kernel import (
    InvalidArgument,
    NotFound,
)
from finance_analysis.domain.kernel import job_id as check_job


async def list_builds(
    self, job_id: str, *, page_size: int = 50, page_token: str | None = None
) -> dict:
    prefix = f"books/{check_job(job_id)}/_builds/"
    records = []
    async for item in self.store.list(prefix):
        if not item.key.endswith(".json"):
            continue
        records.append(json.loads(await self.store.get(item.key)))
    records.sort(
        key=lambda row: (row.get("created_at_utc") or "", row.get("build_key") or ""),
        reverse=True,
    )
    head, _token = await self.books.read_head(job_id)
    current = head.build_key if head else None
    views = []
    for record in records:
        view = dict(record)
        view["current"] = record.get("build_key") == current
        views.append(view)
    start = 0
    if page_token:
        identifiers = [row.get("build_key") for row in views]
        if page_token not in identifiers:
            raise InvalidArgument("неизвестный page_token")
        start = identifiers.index(page_token) + 1
    page = views[start : start + page_size]
    next_token = None
    if page and start + page_size < len(views):
        next_token = page[-1]["build_key"]
    return {"items": page, "next_page_token": next_token}


async def get_build(self, job_id: str, build: str) -> dict:
    try:
        index = json.loads(await self.store.get(keys.build_index_key(job_id, build)))
    except NotFound:
        raise NotFound("сборка не найдена") from None
    manifest = await self.books.manifest(job_id, build)
    derived = []
    async for item in self.store.list(f"books/{job_id}/{build}/derived/"):
        if not item.key.endswith("/_done.json"):
            continue
        body = json.loads(await self.store.get(item.key))
        derived.append(
            {"derive_key": body.get("derive_key"), "state_seq": body.get("state_seq")}
        )
    analyses = []
    async for item in self.store.list(f"books/{job_id}/{build}/results/"):
        if item.key.endswith("/result.json") or item.key.endswith("/_done.json"):
            analyses.append({"key": item.key})
    head, _token = await self.books.read_head(job_id)
    index = dict(index)
    index["current"] = bool(head and head.build_key == build)
    return {
        "index": index,
        "manifest": manifest,
        "derived": derived,
        "analyses": analyses,
    }


async def gc(
    self, *, now: datetime | None = None, max_age_s: int | None = None
) -> dict:
    age = self.settings.gc_age_seconds() if max_age_s is None else max_age_s

    async def locked(job: str) -> bool:
        return await self.support.held(f"book:{job}")

    return await gc_incomplete(self.store, now=now, max_age_s=age, is_locked=locked)
