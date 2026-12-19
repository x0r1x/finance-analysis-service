"""Сборка Target, scope, часы записи и предикаты сохранённой сборки."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from finance_analysis.application.acceptance import Accepted, Freshness
from finance_analysis.domain.audit import actuals_end_from_journal
from finance_analysis.domain.book import Actor, Head
from finance_analysis.domain.findings import AuditInput, Finding, Location
from finance_analysis.domain.kernel import InvalidArgument, NotFound
from finance_analysis.domain.kernel import build_key as check_build
from finance_analysis.domain.mapping import absent_in_journal, declared_concept

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import TargetContract

# `scope` из §3.2: списки и одиночные значения.
SCOPE_LISTS = ("sheets", "row_keys", "markers", "concepts")

SCOPE_TEXT = ("axis_id", "period_from", "period_to")


def _now() -> datetime:
    return datetime.now(UTC)


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock(value, fallback: datetime) -> str:
    if isinstance(value, datetime):
        return stamp(value)
    if isinstance(value, str) and value:
        return value
    return stamp(fallback)


def _dumps(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, default=str).encode()


def pinned(target) -> Head:
    derive = (
        target.head.derive_key
        if target.build == target.head.build_key
        else target.derived
    )
    if not derive:
        raise NotFound("производное состояние сборки не найдено")
    if target.build == target.head.build_key:
        return target.head
    return Head(
        build_key=target.build,
        state_seq=target.head.state_seq,
        derive_key=derive,
        versions=target.head.versions,
        mdl_version=target.head.mdl_version,
        fence=target.head.fence,
    )


@dataclass(frozen=True)
class Target:
    head: Head
    build: str
    manifest: dict
    fresh: bool
    derived: str | None = None
    # SMV определений, фактически использованных в анализе (live), не pin книги.
    analysis_semantic_model: str | None = None

    @property
    def is_latest(self) -> bool | None:
        if self.fresh:
            return None
        return self.build == self.head.build_key

    @property
    def derive_key(self) -> str | None:
        """Производное состояние этой сборки на текущем `state_seq`, если оно построено."""

        return (
            self.head.derive_key if self.build == self.head.build_key else self.derived
        )

    @property
    def semantic_model(self) -> str | None:
        """SMV прогона: live, иначе pin книги."""

        return self.analysis_semantic_model or (self.head.versions or {}).get(
            "semantic_model"
        )

    def versions_with_smv(self, **extra) -> dict:
        """versions ответа: live SMV прогона + исторический pin книги."""

        book_smv = (self.head.versions or {}).get("semantic_model")
        return {
            **(self.head.versions or {}),
            **extra,
            "semantic_model": self.semantic_model,
            "book_semantic_model": book_smv,
        }


def scope(body: dict) -> dict:
    raw = body.get("scope") or {}
    if not isinstance(raw, dict):
        raise InvalidArgument("scope должен быть объектом")
    unknown = sorted(set(raw) - set(SCOPE_LISTS) - set(SCOPE_TEXT))
    if unknown:
        raise InvalidArgument(
            "неизвестные поля scope",
            extra={"fields": unknown, "supported": [*SCOPE_LISTS, *SCOPE_TEXT]},
        )
    scope: dict = {}
    for key in SCOPE_LISTS:
        value = raw.get(key)
        if value in (None, []):
            continue
        if not (
            isinstance(value, list) and all(isinstance(item, str) for item in value)
        ):
            raise InvalidArgument(f"scope.{key} должен быть списком строк")
        scope[key] = set(value)
    for key in SCOPE_TEXT:
        value = raw.get(key)
        if value in (None, ""):
            continue
        if not isinstance(value, str):
            raise InvalidArgument(f"scope.{key} должен быть строкой")
        scope[key] = value
    return scope


class _Periods:
    """Периоды проекции для среза: порядок на оси и маркеры."""

    def __init__(self, periods: list[dict]) -> None:
        self.by_id = {(item["axis_id"], item["period_id"]): item for item in periods}
        self.keys: dict[str, dict[str, list[int]]] = {}
        for item in periods:
            index = int(item.get("period_index") or 0)
            names = self.keys.setdefault(item["axis_id"], {})
            for name in {item["period_id"], item.get("period_key_base")}:
                if name:
                    names.setdefault(name, []).append(index)

    def index(self, axis_id: str, period_id: str) -> int | None:
        found = self.by_id.get((axis_id, period_id))
        return None if found is None else int(found.get("period_index") or 0)

    def bound(self, axis_id: str, name: str, *, upper: bool) -> int | None:
        indexes = self.keys.get(axis_id, {}).get(name)
        if not indexes:
            return None
        return max(indexes) if upper else min(indexes)


# Коды `promote_needs_findings`: только они режутся по scope.concepts без locations.
_PROMOTED_NEED_CODES = frozenset({"insufficient_input", "binding_ambiguity"})


def in_scope(finding: Finding, scope: dict, data: AuditInput, bound: set[str]) -> bool:
    """Находка в срезе, если хоть одно её место проходит все условия `scope`.

    Находка уровня книги без locations (циклы, счётчики R1, `no_master_check`)
    не зависит от sheet/period/marker и от `scope.concepts`. По concepts без
    locations режутся **только** промотированные needs (`insufficient_input` /
    `binding_ambiguity`) через `params.subject` / `binding_key` — не любой
    пустой-location finding с binding_key. Место без периода не проходит
    условия по периоду.
    """

    if not scope:
        return True
    located = [item for item in finding.locations if item.row_key or item.cell_id]
    if not located:
        if "concepts" not in scope or finding.code not in _PROMOTED_NEED_CODES:
            return True
        subject = finding.params.get("subject")
        if isinstance(subject, str) and subject in scope["concepts"]:
            return True
        return bool(finding.binding_key and finding.binding_key in bound)
    periods = _Periods(data.periods)
    return any(
        _location_in_scope(item, scope, data, periods, bound) for item in located
    )


def _location_in_scope(
    location: Location,
    scope: dict,
    data: AuditInput,
    periods: _Periods,
    bound: set[str],
) -> bool:
    sheet = location.cell_id.split("!", 1)[0] if location.cell_id else None
    if not sheet and location.row_key:
        sheet = location.row_key.split("|", 1)[0]
    if "sheets" in scope and sheet not in scope["sheets"]:
        return False
    if "row_keys" in scope and location.row_key not in scope["row_keys"]:
        return False
    if "axis_id" in scope and location.axis_id != scope["axis_id"]:
        return False
    if "concepts" in scope:
        row = data.rows_by_key.get(location.row_key or "") or {}
        if row.get("binding_key") not in bound:
            return False
    if not ({"period_from", "period_to", "markers"} & set(scope)):
        return True
    return _period_in_scope(location, scope, periods)


def _period_in_scope(location: Location, scope: dict, periods: _Periods) -> bool:
    if location.axis_id is None or location.period_id is None:
        return False
    index = periods.index(location.axis_id, location.period_id)
    if index is None:
        return False
    if "period_from" in scope:
        low = periods.bound(location.axis_id, scope["period_from"], upper=False)
        if low is None or index < low:
            return False
    if "period_to" in scope:
        high = periods.bound(location.axis_id, scope["period_to"], upper=True)
        if high is None or index > high:
            return False
    if "markers" in scope:
        period = periods.by_id.get((location.axis_id, location.period_id)) or {}
        if (
            not {period.get("period_marker"), period.get("marker_class")}
            & scope["markers"]
        ):
            return False
    return True


def _page(
    items: list[dict], *, key: str, page_size: int, page_token: str | None
) -> tuple[list[dict], str | None]:
    if page_size < 1 or page_size > 1000:
        raise InvalidArgument("page_size должен быть от 1 до 1000")
    start = 0
    if page_token:
        identifiers = [item.get(key) for item in items]
        if page_token not in identifiers:
            raise InvalidArgument("неизвестный page_token")
        start = identifiers.index(page_token) + 1
    page = items[start : start + page_size]
    token = page[-1][key] if page and start + page_size < len(items) else None
    return page, token


def _page_size(raw) -> int:
    if raw in (None, ""):
        return 50
    try:
        return int(str(raw))
    except ValueError:
        raise InvalidArgument("page_size должен быть целым числом") from None


def _codes(raw: str | None) -> set[str] | None:
    if not raw:
        return None
    return {item.strip() for item in raw.split(",") if item.strip()}


def _saved_derive_key(record: dict) -> str | None:
    return record.get("derive_key") or (
        (record.get("result") or {}).get("versions") or {}
    ).get("derive_key")


def _same_build_state(record: dict, build: str, state_seq: int) -> bool:
    return record.get("build_key") == build and record.get("state_seq") == state_seq


_NULL_ABSENT = ("metrics", "rules", "render", "build_key", "scope")

_TARGET_KEYS = ("cell_id", "row_key", "concept")


def prepare_analysis_body(body: dict) -> dict:
    """null у необязательных полей и объект target из пустых значений — как отсутствие ключа."""

    prepared = dict(body)
    for key in _NULL_ABSENT:
        if key in prepared and prepared[key] is None:
            del prepared[key]
    target = prepared.get("target")
    if isinstance(target, dict) and not any(target.get(name) for name in _TARGET_KEYS):
        del prepared["target"]
    return prepared


if TYPE_CHECKING:
    _TargetBase = TargetContract
else:
    _TargetBase = object


class TargetMixin(_TargetBase):
    async def target(
        self,
        job_id: str,
        actor: Actor,
        build_key: str | None,
        *,
        wait_sec: float,
        require_published: bool = False,
        min_state_seq: int | None = None,
    ):
        svc = self.host
        wait_sec = min(wait_sec, svc.settings.load_sync_sec)
        if require_published:
            ensured = await svc.ensure_for_read(
                job_id,
                actor,
                wait_sec=wait_sec,
                min_state_seq=min_state_seq,
                latest_if_builder_unavailable=True,
            )
        else:
            ensured = await svc.ensure(job_id, actor, wait_sec=wait_sec)
        if isinstance(ensured, Accepted):
            return ensured
        fresh = isinstance(ensured, Freshness)
        head = ensured.head if isinstance(ensured, Freshness) else ensured
        if head is None:
            raise NotFound("книга не загружена")
        build = (
            head.build_key if build_key in (None, "") else check_build(str(build_key))
        )
        try:
            manifest = await self.books.manifest(job_id, build)
        except NotFound:
            raise NotFound("сборка не найдена") from None
        derived = None
        if build != head.build_key:
            derived = await self._derived_at(job_id, build, head.state_seq)
            if derived is None and head.derive_key:
                derived = await svc.derive_for_build(job_id, head, build)
        # Анализ пинит live SMV (актуальные metrics/rules + glossary книги).
        # Pin книги в head.versions.semantic_model не перезаписывается.
        live_smv = await svc.ensure_semantic_model(
            (head.versions or {}).get("glossary")
        )
        return Target(
            head=head,
            build=build,
            manifest=manifest,
            fresh=fresh,
            derived=derived,
            analysis_semantic_model=live_smv,
        )

    async def target_pinned(
        self,
        job_id: str,
        *,
        build_key: str,
        state_seq: int,
        derive_key: str | None,
        analysis_semantic_model: str | None,
    ) -> Target:
        """Собирает Target по снимку enqueue, не по текущей голове книги."""

        build = check_build(str(build_key))
        if not derive_key:
            raise NotFound("производное состояние сборки не найдено")
        try:
            manifest = await self.books.manifest(job_id, build)
        except NotFound:
            raise NotFound("сборка не найдена") from None
        try:
            await self.books.done(job_id, build, str(derive_key))
        except NotFound:
            raise NotFound("производное состояние сборки не найдено") from None
        live, _token = await self.books.read_head(job_id)
        if live is None:
            raise NotFound("книга не загружена")
        pinned = Head(
            build_key=build,
            state_seq=int(state_seq),
            derive_key=str(derive_key),
            versions=dict(live.versions or {}),
            mdl_version=live.mdl_version,
            fence=live.fence,
        )
        return Target(
            head=pinned,
            build=build,
            manifest=manifest,
            fresh=True,
            derived=None,
            analysis_semantic_model=analysis_semantic_model,
        )

    async def _derived_at(self, job_id: str, build: str, state_seq: int) -> str | None:
        async for item in self.store.list(f"books/{job_id}/{build}/derived/"):
            if not item.key.endswith("/_done.json"):
                continue
            done = json.loads(await self.store.get(item.key))
            if int(done.get("state_seq") or 0) == state_seq:
                return done.get("derive_key")
        return None

    async def _actuals_end(self, job_id: str, target: Target) -> str | None:
        """Граница факта из журнала на закреплённом `state_seq`."""

        events = await self.host.guard.read_all(job_id)
        return actuals_end_from_journal(events, target.head.state_seq)

    async def _absent(self, job_id: str, target: Target) -> frozenset[str]:
        """`concept.absent` журнала на закреплённом `state_seq` (ключ — книга и понятие, §5.10.5)."""

        events = await self.host.guard.read_all(job_id)
        return absent_in_journal(
            [event for event in events if int(event["seq"]) <= target.head.state_seq]
        )

    async def _profile(self, head: Head) -> dict:
        """Тело профиля книги: знак, маркер, варианты ADSCR и LLCR (§5.7)."""

        profile = head.versions.get("profile") or ""
        profile_id = profile.split("@", 1)[0] if "@" in profile else None
        return (
            await self.host.glossary.profile_body(profile_id) if profile_id else None
        ) or {}

    async def _bound_keys(
        self, job_id: str, target: Target, derive: str | None, concepts: set[str]
    ) -> set[str]:
        """Привязки той сборки и того состояния, на которых шёл аудит."""

        if not derive:
            raise InvalidArgument(
                "фильтр по понятиям: у сборки нет производного состояния на этом state_seq",
                extra={"build_key": target.build, "state_seq": target.head.state_seq},
            )
        pinned = Head(
            build_key=target.build,
            state_seq=target.head.state_seq,
            derive_key=derive,
            versions={},
        )
        bindings = await self.books.dataset_rows(job_id, pinned, "bindings")
        return {
            row["binding_key"] for row in bindings if declared_concept(row) in concepts
        }


clock = _clock
codes = _codes
dumps = _dumps
now = _now
page = _page
page_size = _page_size
same_build_state = _same_build_state
saved_derive_key = _saved_derive_key
