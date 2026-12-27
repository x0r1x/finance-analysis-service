"""Reuse only immutable, compatible projection and derived attempts."""

from __future__ import annotations

from finance_analysis.application import keys
from finance_analysis.application.service.context import dumps
from finance_analysis.domain.book import canonical_json, sha256_bytes
from finance_analysis.domain.kernel import AlreadyExists, PreconditionFailed


async def _verified_files(service, job, build, marker, *, derived=False):
    attempt = marker["attempt"]
    for name in sorted(keys.DERIVED if derived else keys.PROJECTION):
        key = (
            keys.derived_file(job, build, marker["derive_key"], attempt, name)
            if derived
            else keys.projection_key(job, build, attempt, name)
        )
        rel = key.removeprefix(f"{keys.book(job)}/{build}/")
        meta = marker.get("files", {}).get(rel)
        if not meta:
            raise PreconditionFailed(f"маркер не содержит {name}")
        raw = await service.store.get(key)
        if sha256_bytes(raw) != meta.get("sha256"):
            raise PreconditionFailed(f"контрольная сумма {name} не совпала")
        yield name, raw


async def published_projection(service, job, build, manifest=None):
    """Do not combine the old catalogue with freshly projected facts or periods."""
    if manifest is None:
        manifest = await service.books.manifest(job, build)
    if manifest.get("build_key") != build:
        raise PreconditionFailed("манифест другой сборки")
    tables = {
        name: await service.parquet.read(raw)
        async for name, raw in _verified_files(service, job, build, manifest)
    }
    return tables, manifest


async def commit_derived(service, job, build, done, *, manifest=None):
    """Bind _done to the exact table set, including paths and content digests."""
    if manifest is None:
        manifest = await service.books.manifest(job, build)
    done["projection_sha256"] = sha256_bytes(canonical_json(manifest["files"]).encode())
    derive = done["derive_key"]
    try:
        await service.store.put_if_absent(
            keys.derived_done(job, build, derive), dumps(done)
        )
    except AlreadyExists:
        saved = await service.books.done(job, build, derive)
        if any(
            saved.get(k) != done[k]
            for k in ("state_seq", "derive_key", "projection_sha256")
        ):
            raise PreconditionFailed(
                "производные данные не соответствуют сборке"
            ) from None
        async for _ in _verified_files(service, job, build, saved, derived=True):
            pass
