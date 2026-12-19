"""GC не удаляет зафиксированную сборку и чинит индекс."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from finance_analysis.adapters.storage.store import LocalStore
from finance_analysis.application.gc import gc_incomplete
from finance_analysis.domain.kernel import job_id as check_job
from tests.conftest import JOB


async def test_gc_keeps_committed_and_repairs_index(tmp_path):
    store = LocalStore(tmp_path / "store")
    job = JOB
    check_job(job)
    build = "abcdefabcdefabcd"
    attempt = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    data_key = f"books/{job}/{build}/a/{attempt}/projection/fact_observation.parquet"
    manifest_key = f"books/{job}/{build}/manifest.json"
    head_key = f"books/{job}/_head.json"
    orphan = (
        f"books/{job}/{build}/a/01HZZZZZZZZZZZZZZZZZZZZZZZ/projection/orphan.parquet"
    )
    derived = f"books/{job}/{build}/derived/abcdefabcdefabce/_done.json"
    dangling = (
        f"books/{job}/{build}/derived/abcdefabcdefabcf/a/{attempt}/bindings.parquet"
    )
    result = f"books/{job}/{build}/results/01ARZ3NDEKTSV4RRFFQ69G5FAV/partial.parquet"
    index_orphan = f"books/{job}/_builds/1234567890abcdef.json"
    manifest = {
        "build_key": build,
        "loaded_at": "2026-10-21T00:00:00Z",
        "fas_schema_version": "1.0",
        "builder_ref": {"job_id": job},
        "files": {
            f"a/{attempt}/projection/fact_observation.parquet": {
                "sha256": "x",
                "rows": 3,
                "bytes": 4,
            }
        },
    }
    await store.put(data_key, b"data")
    await store.put(manifest_key, json.dumps(manifest).encode())
    await store.put(head_key, b"{}")
    await store.put(orphan, b"orphan")
    await store.put(
        derived, json.dumps({"derive_key": "abcdefabcdefabce", "files": {}}).encode()
    )
    await store.put(dangling, b"old")
    await store.put(result, b"partial")
    await store.put(index_orphan, b"{}")
    old = (datetime.now(UTC) - timedelta(hours=3)).timestamp()
    for key in (orphan, dangling, result):
        import os

        os.utime(store.physical(key), (old, old))
    report = await gc_incomplete(store, now=datetime.now(UTC), max_age_s=3600)
    assert await store.stat(data_key)
    assert await store.stat(manifest_key)
    assert await store.stat(head_key)
    assert await store.stat(derived)
    assert await store.stat(index_orphan)
    assert await store.stat(orphan) is None
    assert await store.stat(dangling) is None
    assert await store.stat(result) is None
    index = json.loads(await store.get(f"books/{job}/_builds/{build}.json"))
    assert index["build_key"] == build
    assert report["index_repaired"] == 1
    assert index_orphan in report["index_without_manifest"]
    assert report["removed"] >= 1
