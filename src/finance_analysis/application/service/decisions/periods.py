from __future__ import annotations

import re

from finance_analysis.application.acceptance import (
    Accepted,
    freshness_warning,
    serve,
)
from finance_analysis.domain.book import (
    Actor,
)
from finance_analysis.domain.mapping import (
    resolve_operational_year,
)
from finance_analysis.domain.periods import (
    marker_class,
    split_period_key,
)

_YEAR_RANGE = re.compile(r"^(\d{4})\s*[-–—]\s*(\d{4})$")

_MARKED_YEAR = re.compile(
    r"^(факт|план|прогноз|actual|plan|estimate)\s+(\d{4})$", re.IGNORECASE
)

_YEAR_ONLY = re.compile(r"^(\d{4})$")


async def resolve_periods(
    self, job_id: str, body: dict, actor: Actor, *, wait_sec: float
) -> dict | Accepted:
    ensured = await self.ensure(
        job_id, actor, wait_sec=min(wait_sec, self.settings.load_sync_sec)
    )
    if isinstance(ensured, Accepted):
        return ensured
    head, fresh = serve(ensured)
    text = str(body.get("text") or body.get("query") or "")
    if text.strip().casefold() in {"первый операционный год", "first operational year"}:
        if head is None:
            resolved = {
                "periods": [],
                "needs_input": [
                    {
                        "kind": "concept",
                        "reason": "concept_unknown",
                        "subject": "debt_service",
                    }
                ],
            }
        else:
            resolved = resolve_operational_year(
                await self.books.dataset_rows(job_id, head, "dim_period"),
                await self.books.dataset_rows(job_id, head, "period_semantics"),
                await self.books.dataset_rows(job_id, head, "bindings"),
                await self.books.dataset_rows(job_id, head, "fact_observation"),
                events=await self.guard.read_all(job_id),
            )
        payload = {
            **resolved,
            "build_key": None if head is None else head.build_key,
            "is_latest": None if fresh or head is None else True,
        }
        if fresh:
            payload["warnings"] = freshness_warning()
        return payload
    if head is None:
        return {
            "periods": [],
            "build_key": None,
            "is_latest": None,
            "warnings": freshness_warning(),
        }
    pin = await self.books.pin(job_id, head)
    table = await self.query.sql(
        job_id,
        "SELECT axis_id, period_id, period_key_base, period_marker, period_start, period_end, "
        "calendar_year, phase, period_index FROM series WHERE axis_kind = 'time' ORDER BY period_index",
        pin=pin,
    )
    rows = _unique_periods(table.to_pylist())
    picked = _match_periods(text, rows)
    payload = {
        "periods": picked,
        "build_key": head.build_key,
        "is_latest": None if fresh else True,
    }
    if fresh:
        payload["warnings"] = freshness_warning()
    return payload


def _unique_periods(rows: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for row in rows:
        key = (row["axis_id"], row["period_id"])
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _match_periods(text: str, rows: list[dict]) -> list[dict]:
    query = text.strip()
    matched = _YEAR_RANGE.fullmatch(query)
    if matched:
        start, end = int(matched.group(1)), int(matched.group(2))
        return [
            _period_ref(row)
            for row in rows
            if (year := _year_of(row)) is not None and start <= year <= end
        ]
    matched = _MARKED_YEAR.fullmatch(query)
    if matched:
        klass = marker_class(matched.group(1))
        year = int(matched.group(2))
        return [
            _period_ref(row)
            for row in rows
            if _year_of(row) == year and marker_class(row.get("period_marker")) == klass
        ]
    matched = _YEAR_ONLY.fullmatch(query)
    if matched:
        year = int(matched.group(1))
        return [_period_ref(row) for row in rows if _year_of(row) == year]
    return []


def _year_of(row: dict) -> int | None:
    if row.get("calendar_year"):
        return int(row["calendar_year"])
    base, _marker = split_period_key(
        str(row.get("period_key_base") or row.get("period_id") or "")
    )
    if len(base) >= 4 and base[:4].isdigit():
        return int(base[:4])
    return None


def _period_ref(row: dict) -> dict:
    start = row.get("period_start")
    end = row.get("period_end")
    start_iso = getattr(start, "isoformat", None)
    end_iso = getattr(end, "isoformat", None)
    return {
        "axis_id": row["axis_id"],
        "period_id": row["period_id"],
        "period_key_base": row.get("period_key_base"),
        "period_marker": row.get("period_marker"),
        "period_start": start_iso() if callable(start_iso) else start,
        "period_end": end_iso() if callable(end_iso) else end,
    }
