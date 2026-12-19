"""Порядок sync и конфликт сверки хранилища."""

from __future__ import annotations

import json

from finance_analysis.adapters.storage.store import LocalStore
from finance_analysis.adapters.storage.sync import sync_rank, sync_stores


def test_sync_rank_puts_manifest_and_head_last():
    keys = [
        "books/j/_head.json",
        "books/j/bbbbbbbbbbbbbbbb/manifest.json",
        "books/j/bbbbbbbbbbbbbbbb/a/01ARZ3NDEKTSV4RRFFQ69G5FAV/projection/fact_observation.parquet",
        "examples/a.parquet",
        "profiles/p/v/000001.yaml",
        "calibrators/c.parquet",
        "books/j/_state/log/00000000000000000001.json",
    ]
    ordered = sorted(keys, key=sync_rank)
    assert ordered[0].startswith("examples/")
    assert ordered[1].startswith("profiles/")
    assert ordered[2].startswith("calibrators/")
    assert (
        ordered[-2].endswith("/_state/log/00000000000000000001.json")
        or "/_state/log/" in ordered[-2]
    )
    assert ordered[-1].endswith("/_head.json")
    manifest_at = next(
        i for i, key in enumerate(ordered) if key.endswith("/manifest.json")
    )
    data_at = next(
        i for i, key in enumerate(ordered) if key.endswith(".parquet") and "/a/" in key
    )
    assert data_at < manifest_at


async def test_sync_dry_run_verify_and_conflict(tmp_path):
    source = LocalStore(tmp_path / "src")
    destination = LocalStore(tmp_path / "dst")
    await source.put("examples/a", b"a")
    await source.put("books/j/_head.json", b"head")
    manifest = {
        "files": {
            "a/01ARZ3NDEKTSV4RRFFQ69G5FAV/projection/fact_observation.parquet": {
                "sha256": "abc"
            }
        },
    }
    body = b"parquet"
    import hashlib

    manifest["files"][
        "a/01ARZ3NDEKTSV4RRFFQ69G5FAV/projection/fact_observation.parquet"
    ]["sha256"] = hashlib.sha256(body).hexdigest()
    await source.put(
        "books/j/bbbbbbbbbbbbbbbb/a/01ARZ3NDEKTSV4RRFFQ69G5FAV/projection/fact_observation.parquet",
        body,
    )
    await source.put(
        "books/j/bbbbbbbbbbbbbbbb/manifest.json", json.dumps(manifest).encode()
    )
    plan = await sync_stores(source, destination, dry_run=True)
    assert plan["objects"] == 4
    assert plan["bytes"] > 0
    assert plan["copied"] == 0
    assert [item.key async for item in destination.list("")] == []
    order: list[str] = []
    original = destination.put_if_absent

    async def tracking(key, data):
        order.append(key)
        return await original(key, data)

    destination.put_if_absent = tracking
    report = await sync_stores(source, destination, verify=True)
    assert report["copied"] == 4
    assert report["verify_errors"] == []
    assert report["verified"] == 1
    assert order[0].startswith("examples/")
    assert order[-1].endswith("_head.json")
    await destination.put("examples/a", b"other")
    again = await sync_stores(source, destination)
    assert again["conflicts"]
    assert again["conflicts"][0]["key"] == "examples/a"
    assert await destination.get("examples/a") == b"other"
