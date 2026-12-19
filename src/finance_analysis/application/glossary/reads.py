"""Чтение документов, понятий, меток и сверки релиза."""

from __future__ import annotations

import json

import yaml

from finance_analysis.application.catalog import load_git_document
from finance_analysis.application.glossary.persistence import state_of
from finance_analysis.domain.book import canonical_json
from finance_analysis.domain.kernel import (
    InvalidArgument,
    NotFound,
)
from finance_analysis.domain.mapping import (
    label_id,
    structure_pass,
)
from finance_analysis.domain.periods import (
    label_diff,
    label_phrase,
    label_surface,
    package_of,
    version_for,
    with_profile,
)


def _plain(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


async def events(self) -> dict:
    rows = []
    async for item in self.store.list("glossary/events/"):
        if item.key.endswith(".json"):
            rows.append(json.loads(await self.store.get(item.key)))
    rows.sort(key=lambda row: row["seq"])
    return {"events": rows, "state": state_of(await self.ensure())}


async def diff(self, source: str | None, target: str | None) -> dict:
    head = await self.ensure()
    left = source or head.get("previous") or head["active"]
    right = target or head["active"]
    changes = label_diff(await self._document(left), await self._document(right))
    return {"from": left, "to": right, "diff": changes, "state": state_of(head)}


async def concepts(self) -> dict:
    document = await self._active_document()
    names = sorted(str(name) for name in (document.get("concepts") or {}))
    return {"concepts": names, "state": state_of(await self.ensure())}


async def composed_of(self, version: str | None) -> dict[str, tuple[str, ...]]:
    """Проекция связей сверки релиза, с которым построено состояние книги.

    Реестр пускает в сверку только composed_of. related_to и прочие смысловые
    связи сюда не входят и одно понятие другим не подменяют. Сумму частей
    проекция не считает и во вход метрики не подставляет.
    """

    try:
        document = (
            await self._document(version) if version else await self._active_document()
        )
    except NotFound:
        document = await self._active_document()
    concepts = package_of(document).concepts
    found = {}
    for name, concept in concepts.items():
        parts = concept.targets_for("reconciliation")
        if parts:
            found[name] = parts
    return found


async def semantic_targets(
    self, concept_id: str, kind: str, version: str | None = None
) -> tuple[str, ...]:
    """Семантические цели понятия в релизе. Записанные рёбра не меняются.

    То же чтение, что `GlossaryPackage.semantic_targets`. В сверку и
    подстановку эти цели не входят.
    """

    try:
        document = (
            await self._document(version) if version else await self._active_document()
        )
    except NotFound:
        document = await self._active_document()
    return package_of(document).semantic_targets(concept_id, kind)


async def concept_dimensions(self, version: str | None) -> dict[str, str]:
    """Размерность каждого понятия релиза, с которым построено состояние книги."""

    try:
        document = (
            await self._document(version) if version else await self._active_document()
        )
    except NotFound:
        document = await self._active_document()
    concepts = package_of(document).concepts
    return {name: concept.dimension for name, concept in concepts.items()}


async def concept_price_facts(
    self, version: str | None
) -> tuple[dict[str, str], dict[str, str]]:
    """Основа тарифа и расчётный период мощности. Пусто, если у понятия их нет."""

    try:
        document = (
            await self._document(version) if version else await self._active_document()
        )
    except NotFound:
        document = await self._active_document()
    concepts = package_of(document).concepts
    pricing = {
        name: concept.pricing_basis
        for name, concept in concepts.items()
        if concept.pricing_basis
    }
    billing = {
        name: concept.billing_period
        for name, concept in concepts.items()
        if concept.billing_period
    }
    return pricing, billing


async def content(self, version: str | None, fmt: str) -> tuple[bytes, str]:
    if fmt not in {"json", "yaml"}:
        from finance_analysis.domain.kernel import NotAcceptable

        raise NotAcceptable("формат json или yaml", extra={"formats": ["json", "yaml"]})
    head = await self.ensure()
    chosen = version or head["active"]
    document = await self._document(chosen)
    if fmt == "yaml":
        return yaml.safe_dump(
            document, allow_unicode=True, sort_keys=True
        ).encode(), "application/yaml"
    return canonical_json(document).encode(), "application/json"


async def resolve(self, body: dict, *, rank=None) -> dict:
    """Стадии 1 и 4 одной строки. Модели вызывает rank, если лексика не дала понятие."""

    if not isinstance(body, dict):
        raise InvalidArgument("тело должно быть объектом")
    label = _plain(body.get("label")) or _plain(body.get("text"))
    path = _plain(body.get("path_text"))
    if label and path:
        raise InvalidArgument("нужен один из label и path_text")
    if path:
        label = path.split(" › ")[-1].strip()
    if not label:
        raise InvalidArgument("нужен label или path_text")
    version = _plain(body.get("version"))
    profile = _plain(body.get("profile_id"))
    unit = _plain(body.get("unit"))
    # Только чтение: чужая version — 404, пустая голова не публикует git-базу.
    head = await self.peek()
    document = (
        await self._document(version) if version else await self._active_document()
    )
    release_id = version or (head["active"] if head else version_for(1, document))
    package = package_of(document)
    if profile:
        package = with_profile(package, document, profile)
    row = {
        "binding_key": "resolve",
        "label": label,
        "label_path_text": path or label,
        "unit": unit or "",
        "kind": "fact",
    }
    hit = package.resolve(label)
    shared = () if hit is not None else package.ambiguous_hits(label)
    stages = ["lexical"]
    match = None
    candidates: list[dict] = []
    if hit is not None:
        stages.append("structure")
        concept = package.concepts.get(hit.concept)
        passed = concept is not None and structure_pass(row, concept, label=label)
        rejected = {
            "concept": hit.concept,
            "kind": hit.kind,
            "text": hit.text,
            "structure_pass": False,
        }
        if passed:
            match = {"concept": hit.concept, "kind": hit.kind, "text": hit.text}
            candidates = [dict(match)]
        else:
            candidates = [rejected]
    elif len(shared) >= 2:
        stages.append("structure")
        for item in shared:
            concept = package.concepts.get(item.concept)
            passed = concept is not None and structure_pass(row, concept, label=label)
            candidates.append(
                {
                    "concept": item.concept,
                    "kind": item.kind,
                    "text": item.text,
                    "structure_pass": passed,
                }
            )
    if hit is None and not shared and rank is not None:
        ranked = await rank(row, package, release_id)
        if ranked is not None:
            chosen, evidence = ranked
            stages = ["lexical", "model"]
            candidates = [item.as_dict() for item in evidence.candidates]
            match = (
                {"concept": chosen.concept, "status": chosen.status}
                if chosen.concept
                else None
            )
    return {
        "state": state_of(head) if head else None,
        "results": [
            {
                "input": {
                    "label": None if path else label,
                    "path_text": path,
                    "unit": unit,
                    "profile_id": profile,
                    "version": version,
                },
                "stages": stages,
                "match": match,
                "candidates": candidates,
            }
        ],
    }


async def labels(self, query: str) -> dict:
    document = await self._active_document()
    provenance = await self._active_provenance()
    needle = label_surface(query)
    found = []
    for concept, glossary in (document.get("glossaries") or {}).items():
        for kind in ("pref", "alt", "hidden"):
            bucket = glossary.get(kind) or {}
            if not isinstance(bucket, dict):
                continue
            for lang, value in bucket.items():
                texts = [value] if isinstance(value, str) else list(value or [])
                for text in texts:
                    phrase = label_phrase(text)
                    if phrase is None or (
                        needle and needle not in label_surface(phrase)
                    ):
                        continue
                    ident = label_id(concept, kind, phrase)
                    found.append(
                        {
                            "concept": concept,
                            "kind": kind,
                            "lang": lang,
                            "text": phrase,
                            "id": ident,
                            "provenance": provenance.get(ident),
                        }
                    )
    return {"labels": found}


async def _active_provenance(self) -> dict:
    head, _etag = await self._read()
    if head is None:
        return {}
    try:
        return dict(
            (await self._release_record(head["active"])).get("provenance") or {}
        )
    except NotFound:
        return {}


async def impact(self) -> dict:
    """Устаревший stub. Контракт — `GET …/releases/{version}/impact` (ещё не реализован)."""

    from finance_analysis.domain.kernel import NotImplementedYet

    raise NotImplementedYet(
        "GET /v1/glossary/impact устарел и не реализован; "
        "контракт — GET /v1/glossary/releases/{version}/impact"
    )


async def export_patch(self) -> str:
    git = load_git_document()
    head, _etag = await self._read()
    current = git if head is None else await self._document(head["active"])
    return yaml.safe_dump(
        {"changes": label_diff(git, current)}, allow_unicode=True, sort_keys=False
    )


async def active_document(self) -> dict:
    head, _etag = await self._read()
    if head is None:
        return load_git_document()
    return await self._document(head["active"])


async def document(self, version: str) -> dict:
    return await self._document(version)


_active_document = active_document
active_provenance = _active_provenance
