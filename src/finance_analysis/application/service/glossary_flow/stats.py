from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime, timedelta

from finance_analysis.application import keys
from finance_analysis.application.metrics import (
    GLOSSARY_AUTO_ROLLBACK,
    GLOSSARY_REVIEW_OPEN,
    GLOSSARY_UNKNOWN_SHARE,
)
from finance_analysis.domain.kernel import (
    InvalidArgument,
    NotFound,
    effective,
)
from finance_analysis.domain.mapping import (
    Calibrator,
    decide,
    lf_accuracy,
)
from finance_analysis.domain.periods import (
    normalize_label,
    package_of,
    summarize_stats,
)


async def _calibrator_ok(self, body: dict) -> bool:
    state = await self.glossary.peek()
    package = self.catalog
    if state and state.get("active"):
        with contextlib.suppress(NotFound):
            package = package_of(await self.glossary.document(state["active"]))
    before = (await self.evaluator.run(package)).get("summary") or {}
    after = (await self.evaluator.run(package, calibrator=Calibrator.of(body))).get(
        "summary"
    ) or {}
    old, new = before.get("false_binding_rate"), after.get("false_binding_rate")
    return new is not None and (old is None or new <= old)


async def glossary_stats(
    self, *, start: str | None, end: str | None, profile_id: str | None
) -> dict:
    for value in (start, end):
        if value and not _day(value):
            raise InvalidArgument("from и to: YYYY-MM-DD")
    coverage = [
        row
        for row in await self._stats_coverage()
        if _stat_keep(row, start, end, profile_id)
    ]
    proposals = (await self.glossary.proposals())["proposals"]
    auto_labels, auto_rejected = await self._auto_label_counts()
    body = summarize_stats(
        coverage=coverage,
        proposals=proposals,
        auto_labels=auto_labels,
        auto_rejected=auto_rejected,
        shadow=await self._last_shadow(),
        lf_accuracy=lf_accuracy(await self.learning.signals.rows()),
    )
    months = body["unknown_by_month"]
    if not start and not end and not profile_id and months:
        GLOSSARY_UNKNOWN_SHARE.set(list(months.values())[-1] or 0)
    if body["auto"]["rollback_rate"] is not None:
        GLOSSARY_AUTO_ROLLBACK.set(body["auto"]["rollback_rate"])
    GLOSSARY_REVIEW_OPEN.set(body["review"]["open"])
    return body


async def _stats_coverage(self) -> list[dict]:
    rows = []
    async for item in self.store.list("books/"):
        parts = item.key.split("/")
        if len(parts) != 3 or parts[2] != "_head.json":
            continue
        job_id = parts[1]
        head = json.loads(await self.store.get(item.key))
        month = await self._first_month(job_id)
        profile = str((head.get("versions") or {}).get("profile") or "").split("@", 1)[
            0
        ]
        if profile == "p-0":
            profile = ""
        build, derive = head.get("build_key"), head.get("derive_key")
        if not build or not derive:
            continue
        try:
            done = json.loads(
                await self.store.get(keys.derived_done(job_id, build, derive))
            )
        except NotFound:
            continue
        files = done.get("files") or {}
        names = list(files)
        rel = next(
            (name for name in names if str(name).endswith("coverage.parquet")), None
        )
        if rel is None:
            continue
        for row in await self.parquet.read(
            await self.store.get(f"books/{job_id}/{build}/{rel}")
        ):
            rows.append(
                {
                    "month": month,
                    "profile": profile,
                    "status": row.get("status"),
                    "rows": row.get("rows"),
                }
            )
    return rows


async def _first_month(self, job_id: str) -> str:
    earliest = ""
    async for item in self.store.list(f"books/{job_id}/_builds/"):
        if not item.key.endswith(".json"):
            continue
        body = json.loads(await self.store.get(item.key))
        stamp = str(body.get("created_at_utc") or "")
        if stamp and (not earliest or stamp < earliest):
            earliest = stamp
    return earliest[:7]


async def _auto_label_counts(self) -> tuple[int, int]:
    head = await self.glossary.peek()
    if not head:
        return 0, 0
    when = {}
    async for item in self.store.list("glossary/events/"):
        if not item.key.endswith(".json"):
            continue
        event = json.loads(await self.store.get(item.key))
        if event.get("type") == "release" and event.get("version"):
            when[event["version"]] = event.get("at_utc") or ""
    labels = []
    seen: set[str] = set()
    for item in head.get("history") or []:
        version = item.get("version")
        if item.get("source") != "auto" or not version or version in seen:
            continue
        seen.add(version)
        try:
            record = json.loads(
                await self.store.get(
                    f"glossary/releases/{item['version']}/release.json"
                )
            )
        except NotFound:
            continue
        for change in record.get("ops") or []:
            if change.get("op") == "add_label" and change.get("text"):
                labels.append(
                    (
                        normalize_label(change["text"]).strip(),
                        when.get(item["version"]) or "",
                    )
                )
    rejected = 0
    signals = await self.learning.signals.rows()
    for norm, at in labels:
        if not at:
            continue
        start = datetime.strptime(at[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
        end = start + timedelta(days=30)
        for row in signals:
            if (
                row.get("polarity") != "-"
                or row.get("kind") != "human.rejected"
                or row.get("at_utc") is None
            ):
                continue
            label = normalize_label(
                row.get("label_text") or row.get("label_norm") or ""
            ).strip()
            if label == norm and start <= _aware(row["at_utc"]) <= end:
                rejected += 1
                break
    return len(labels), rejected


async def _last_shadow(self) -> dict | None:
    key = None
    async for item in self.store.list("glossary/releases/"):
        if item.key.endswith("/shadow.json") and (key is None or item.key > key):
            key = item.key
    if key is None:
        return None
    return json.loads(await self.store.get(key))


async def resolve_concept(self, body: dict) -> dict:
    rank = self._rank_label if self.pipeline.enabled else None
    return await self.glossary.resolve(body, rank=rank)


async def _rank_label(self, row: dict, package, version: str):
    scored = await self.pipeline.score(
        "resolve",
        "resolve",
        [row],
        package,
        glossary_version=version,
        deadline=effective(self.settings.mapping_deadline_ms),
        clm=False,
    )
    evidence = scored.evidence.get(row["binding_key"])
    if evidence is None:
        return None
    chosen = decide(row, evidence, package, await self.calibrators.active())
    return chosen, evidence


def _day(value: str) -> bool:
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _stat_keep(
    row: dict, start: str | None, end: str | None, profile_id: str | None
) -> bool:
    if profile_id and row.get("profile") != profile_id:
        return False
    month = str(row.get("month") or "")
    if start and month and month < start[:7]:
        return False
    return not (end and month and month > end[:7])


def _aware(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)


auto_label_counts = _auto_label_counts
calibrator_ok = _calibrator_ok
first_month = _first_month
last_shadow = _last_shadow
rank_label = _rank_label
stats_coverage = _stats_coverage
