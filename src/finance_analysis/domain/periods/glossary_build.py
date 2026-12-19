"""glossary build."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from finance_analysis.domain.kernel import concept_id as check_concept_id
from finance_analysis.domain.model_types import (
    RELATION_TYPES,
    constraint_errors,
    resolve_axes,
    weight_fits,
)

from .glossary_dict import groups as _groups
from .glossary_labels import fold as _fold
from .glossary_labels import label_keys, label_surface
from .glossary_labels import peel as _peel
from .glossary_model import (
    Concept,
    ConceptRelation,
    GlossaryInvalid,
    GlossaryPackage,
    LabelHit,
)


def with_profile(
    package: GlossaryPackage, document: dict, profile_id: str | None
) -> GlossaryPackage:
    """Метки профиля бьют глобальные только у этой книги. Чужой ключ не перезаписывается."""

    if not profile_id:
        return package
    overlay = dict(package._by_norm)
    surfaces = dict(package._surfaces)
    for concept, glossary in (document.get("glossaries") or {}).items():
        scoped = (
            (glossary.get("scoped") or {}).get(profile_id)
            if isinstance(glossary, dict)
            else None
        )
        if not isinstance(scoped, dict):
            continue
        for kind in ("alt", "hidden"):
            bucket = scoped.get(kind) or {}
            if not isinstance(bucket, dict):
                continue
            for texts in bucket.values():
                items = [texts] if isinstance(texts, str) else list(texts or [])
                for text in items:
                    if not isinstance(text, str) or not text:
                        continue
                    for norm in label_keys(text):
                        if norm in package._ambiguous:
                            continue
                        previous = overlay.get(norm)
                        if previous is not None and previous.concept != str(concept):
                            continue
                        overlay[norm] = LabelHit(str(concept), kind, text)
                        surfaces.pop(norm, None)
    return GlossaryPackage(
        taxonomy=package.taxonomy,
        concepts=package.concepts,
        flows=package.flows,
        markers=package.markers,
        _by_norm=MappingProxyType(overlay),
        _ambiguous=package._ambiguous,
        _surfaces=MappingProxyType(surfaces),
    )


def build_package(
    document: dict, glossaries: Mapping[str, dict], dictionaries: dict
) -> GlossaryPackage:
    raw = document.get("concepts")
    if not isinstance(raw, dict) or not raw:
        raise GlossaryInvalid(["concepts"])
    taxonomy = document.get("taxonomy")
    if not isinstance(taxonomy, str) or not taxonomy:
        raise GlossaryInvalid(["taxonomy"])
    concepts: dict[str, Concept] = {}
    slots: dict[str, list[tuple[LabelHit, bool]]] = {}
    known = {check_concept_id(str(key)) for key in raw}
    for key, body in raw.items():
        name = check_concept_id(str(key))
        glossary = glossaries.get(name)
        if not isinstance(glossary, dict):
            raise GlossaryInvalid([name])
        concepts[name] = _concept(
            name, body if isinstance(body, dict) else {}, glossary, slots, known
        )
    owned, ambiguous, surfaces = _publish(slots)
    bad_weight = [
        concept.id
        for concept in concepts.values()
        if concept.object_aggregation == "weighted_average"
        and (
            concept.weight not in concepts
            or concept.weight == concept.id
            or not weight_fits(concept.dimension, concepts[concept.weight].dimension)
        )
    ]
    if bad_weight:
        raise GlossaryInvalid(bad_weight)
    _check_relations(concepts)
    return GlossaryPackage(
        taxonomy=taxonomy,
        concepts=MappingProxyType(concepts),
        flows=MappingProxyType(_groups(dictionaries.get("flows"), "flows")),
        markers=MappingProxyType(_groups(dictionaries.get("markers"), "markers")),
        _by_norm=MappingProxyType(owned),
        _ambiguous=MappingProxyType(ambiguous),
        _surfaces=MappingProxyType(surfaces),
    )


def _concept(
    name: str,
    body: dict,
    glossary: dict,
    slots: dict[str, list[tuple[LabelHit, bool]]],
    known: set[str],
) -> Concept:
    declared = glossary.get("concept")
    if declared != name:
        raise GlossaryInvalid([str(declared), name])
    try:
        axes = resolve_axes(body)
    except (TypeError, ValueError):
        raise GlossaryInvalid([name]) from None
    pref = _pref(glossary.get("pref"), name)
    if "ru" not in pref or "en" not in pref:
        raise GlossaryInvalid([name])
    _take(slots, name, "pref", {lang: [(text, False)] for lang, text in pref.items()})
    alt = _bucket(glossary.get("alt"), name)
    for lang, texts in alt.items():
        if lang not in pref:
            raise GlossaryInvalid([text for text, _flag in texts])
    _take(slots, name, "alt", alt)
    _take(slots, name, "hidden", _bucket(glossary.get("hidden"), name))
    validation = body.get("validation") or {}
    if not isinstance(validation, dict):
        raise GlossaryInvalid([name])
    return Concept(
        id=name,
        semantic_role=str(axes["semantic_role"]),
        dimension=str(axes["dimension"]),
        temporal_nature=str(axes["temporal_nature"]),
        expected_sign=axes["expected_sign"]
        if isinstance(axes["expected_sign"], str)
        else None,
        aggregation=axes["aggregation"]
        if isinstance(axes["aggregation"], str)
        else None,
        pricing_basis=axes["pricing_basis"]
        if isinstance(axes["pricing_basis"], str)
        else None,
        billing_period=axes["billing_period"]
        if isinstance(axes["billing_period"], str)
        else None,
        object_aggregation=axes["object_aggregation"]
        if isinstance(axes["object_aggregation"], str)
        else None,
        weight=axes["weight"] if isinstance(axes["weight"], str) else None,
        expects_formula=bool(body.get("expects_formula", False)),
        prefer=_optional_str(body.get("prefer"), name),
        relations=_relations(body, name, known),
        validation_range=_range(validation.get("range"), name),
        not_all_zero=bool(validation.get("not_all_zero", False)),
        plausible=tuple(body.get("plausible") or ()),
        pref=MappingProxyType(pref),
        negative=tuple(_strings(glossary.get("negative"), name)),
        definition=MappingProxyType(_string_map(glossary.get("definition"), name)),
        expand=MappingProxyType(_string_map(glossary.get("expand"), name)),
        broader=_optional_str(glossary.get("broader"), name),
        xref_ifrs=_xref(glossary, name)[0],
        xref_gaap=_xref(glossary, name)[1],
    )


def _xref(glossary: dict, name: str) -> tuple[str | None, str | None]:
    """Необязательные имена того же понятия в IFRS и US GAAP. Пустое поле пакет не ломает."""

    raw = glossary.get("xref")
    if raw is None:
        return None, None
    if not isinstance(raw, dict) or set(raw) - {"ifrs", "gaap"}:
        raise GlossaryInvalid([name])

    def one(key: str) -> str | None:
        value = raw.get(key)
        if value is None:
            return None
        if not isinstance(value, str) or not value:
            raise GlossaryInvalid([name, key])
        return value

    return one("ifrs"), one("gaap")


def _pref(raw: object, name: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise GlossaryInvalid([name])
    out: dict[str, str] = {}
    for lang, value in raw.items():
        if isinstance(value, list):
            raise GlossaryInvalid([str(item) for item in value])
        if not isinstance(lang, str) or not isinstance(value, str) or not value:
            raise GlossaryInvalid([name, str(value)])
        out[lang] = value
    return out


def _bucket(raw: object, name: str) -> dict[str, list[tuple[str, bool]]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise GlossaryInvalid([name])
    out: dict[str, list[tuple[str, bool]]] = {}
    for lang, value in raw.items():
        if not isinstance(lang, str):
            raise GlossaryInvalid([name])
        out[lang] = _labels(value, name)
    return out


def _labels(raw: object, name: str) -> list[tuple[str, bool]]:
    """Строка — обычная метка. Объект `{text, ambiguous: true}` делится между понятиями."""

    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise GlossaryInvalid([name])
    out: list[tuple[str, bool]] = []
    for item in raw:
        if isinstance(item, str) and item:
            out.append((item, False))
            continue
        if not isinstance(item, dict) or set(item) != {"text", "ambiguous"}:
            raise GlossaryInvalid([name])
        text = item.get("text")
        if not isinstance(text, str) or not text or item.get("ambiguous") is not True:
            raise GlossaryInvalid([name, str(text)])
        out.append((text, True))
    return out


def _owns_bare(group: list[tuple[LabelHit, bool]], name: str, key: str) -> bool:
    """Тело уже занято подписью без скобки-аббревиатуры."""

    return any(
        hit.concept != name and label_surface(hit.text) == key for hit, _flag in group
    )


def _abbrev_claims(group: list[tuple[LabelHit, bool]], key: str) -> bool:
    """Все чужие записи этого ключа — подписи с аббревиатурой в скобках."""

    return bool(group) and all(
        _peel(hit.text).abbrevs and label_surface(hit.text) != key
        for hit, _flag in group
    )


def _yield_body(
    slots: dict[str, list[tuple[LabelHit, bool]]], claims: list[tuple[LabelHit, bool]]
) -> None:
    """Отдаёт голое тело короткой подписи. Длинная остаётся по полному тексту."""

    for hit, flag in claims:
        for slot_key, bucket in list(slots.items()):
            kept = [item for item in bucket if item[0] != hit]
            if kept:
                slots[slot_key] = kept
            else:
                del slots[slot_key]
        slots.setdefault(label_surface(hit.text), []).append((hit, flag))


def _place(
    slots: dict[str, list[tuple[LabelHit, bool]]],
    norm: str,
    hit: LabelHit,
    *,
    ambiguous: bool,
    text: str,
    body: str,
    yield_body: bool,
) -> None:
    group = slots.setdefault(norm, [])
    surface = label_surface(hit.text)
    exact = next(
        (
            item
            for item in group
            if item[0].concept == hit.concept
            and item[0].kind == hit.kind
            and label_surface(item[0].text) == surface
        ),
        None,
    )
    if exact is not None:
        if not ambiguous and exact[1]:
            group[group.index(exact)] = (exact[0], False)
        return
    others = [
        item
        for item in group
        if item[0].concept != hit.concept or item[0].kind != hit.kind
    ]
    if others and (not ambiguous or any(not flag for _found, flag in others)):
        if yield_body and norm == body and _abbrev_claims(others, norm):
            _yield_body(slots, others)
            group = slots.setdefault(norm, [])
            others = [
                item
                for item in group
                if item[0].concept != hit.concept or item[0].kind != hit.kind
            ]
        if others and (not ambiguous or any(not flag for _found, flag in others)):
            raise GlossaryInvalid([others[0][0].text, text])
    group.append((hit, ambiguous))


def _take(
    slots: dict[str, list[tuple[LabelHit, bool]]],
    name: str,
    kind: str,
    groups: Mapping[str, list[tuple[str, bool]]],
) -> None:
    seen: set[tuple[str, str]] = set()
    for lang, texts in groups.items():
        for text, ambiguous in texts:
            if (lang, text) in seen:
                raise GlossaryInvalid([text])
            seen.add((lang, text))
            keys = label_keys(text)
            if not keys:
                raise GlossaryInvalid([text])
            hit = LabelHit(name, kind, text)
            surface = label_surface(text)
            peeled = _peel(text)
            body = _fold(peeled.body) if peeled.body else ""
            skipped_body = False
            for norm in keys:
                if (
                    peeled.abbrevs
                    and body
                    and _owns_bare(slots.get(body, []), name, body)
                    and norm != surface
                ):
                    skipped_body = True
                    continue
                _place(
                    slots,
                    norm,
                    hit,
                    ambiguous=ambiguous,
                    text=text,
                    body=body,
                    yield_body=not peeled.abbrevs,
                )
            if skipped_body:
                _place(
                    slots,
                    surface,
                    hit,
                    ambiguous=ambiguous,
                    text=text,
                    body=body,
                    yield_body=False,
                )


def _publish(
    slots: dict[str, list[tuple[LabelHit, bool]]],
) -> tuple[
    dict[str, LabelHit],
    dict[str, tuple[LabelHit, ...]],
    dict[str, tuple[LabelHit, ...]],
]:
    single: dict[str, LabelHit] = {}
    ambiguous: dict[str, tuple[LabelHit, ...]] = {}
    surfaces: dict[str, tuple[LabelHit, ...]] = {}
    for norm, group in slots.items():
        concepts = []
        for hit, _flag in group:
            if hit.concept not in concepts:
                concepts.append(hit.concept)
        kept = _unique_hits(group)
        if len(concepts) == 1:
            single[norm] = kept[0]
            if len(kept) > 1:
                surfaces[norm] = tuple(kept)
            continue
        if any(not flag for _hit, flag in group):
            raise GlossaryInvalid([hit.text for hit, _flag in group])
        ambiguous[norm] = tuple(kept)
    return single, ambiguous, surfaces


def _unique_hits(group: list[tuple[LabelHit, bool]]) -> list[LabelHit]:
    kept: list[LabelHit] = []
    seen: set[tuple[str, str, str]] = set()
    for hit, _flag in group:
        marker = (hit.concept, hit.kind, label_surface(hit.text))
        if marker in seen:
            continue
        seen.add(marker)
        kept.append(hit)
    return kept


def _strings(raw: object, name: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if (
        not isinstance(raw, list)
        or not raw
        or not all(isinstance(item, str) and item for item in raw)
    ):
        raise GlossaryInvalid([name])
    return list(raw)


def _string_map(raw: object, name: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise GlossaryInvalid([name])
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise GlossaryInvalid([name])
        out[key] = value
    return out


def _relations(body: dict, name: str, known: set[str]) -> tuple[ConceptRelation, ...]:
    """Новая карта `relations` или прежние ключи уже выпущенного документа.

    `composition` читается как `composed_of`. Из `related` остаются только понятия пакета:
    прежний список cfads называл ещё идентификаторы метрик. Рядом с `relations` старые ключи отвергаются.
    """

    raw = _relation_source(body, name, known)
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise GlossaryInvalid([name, "relations"])
    return _collect_relations(raw, name)


def _relation_source(body: dict, name: str, known: set[str]) -> object:
    legacy = [key for key in ("composition", "related") if key in body]
    if legacy and "relations" in body:
        raise GlossaryInvalid([name, "legacy:relations"])
    if not legacy:
        return body.get("relations")
    raw: dict = {}
    if "composition" in body:
        raw["composed_of"] = body["composition"]
    related = body.get("related")
    if isinstance(related, list):
        kept = [item for item in related if isinstance(item, str) and item in known]
        if kept:
            raw["related_to"] = kept
    elif "related" in body:
        raise GlossaryInvalid([name, "related"])
    return raw or None


def _collect_relations(raw: dict, name: str) -> tuple[ConceptRelation, ...]:
    found: list[ConceptRelation] = []
    seen: set[tuple[str, str]] = set()
    for kind, targets in raw.items():
        label = str(kind)
        _check_relation_kind(name, label, targets)
        for item in targets:
            found.append(_one_relation(name, label, item, seen))
    return tuple(found)


def _check_relation_kind(name: str, label: str, targets: object) -> None:
    if label not in RELATION_TYPES:
        raise GlossaryInvalid(
            [
                name,
                f"unknown:{label}",
                f"понятие «{name}»: неизвестный тип отношения «{label}»",
            ]
        )
    if not RELATION_TYPES[label].active:
        raise GlossaryInvalid(
            [
                name,
                f"reserved:{label}",
                f"понятие «{name}»: тип «{label}» зарезервирован и в данных не принимается",
            ]
        )
    if not isinstance(targets, list) or not targets:
        raise GlossaryInvalid(
            [name, label, f"понятие «{name}»: у отношения «{label}» нет целей"]
        )


def _one_relation(
    name: str, label: str, item: object, seen: set[tuple[str, str]]
) -> ConceptRelation:
    if not isinstance(item, str):
        raise GlossaryInvalid([name, label])
    target = check_concept_id(item)
    if target == name:
        raise GlossaryInvalid(
            [
                name,
                f"cycle:{label}",
                target,
                f"отношение «{label}» не может указывать «{name}» на себя",
            ]
        )
    if (label, target) in seen:
        raise GlossaryInvalid(
            [
                name,
                f"duplicate:{label}",
                target,
                f"отношение «{label}» у «{name}» повторяет «{target}»",
            ]
        )
    seen.add((label, target))
    return ConceptRelation(label, target)


def _check_relations(concepts: Mapping[str, Concept]) -> None:
    """Цель, роль, размерность и направление берутся из реестра типов.

    Иерархия — один граф от родителя к ребёнку. broader_than идёт как записано,
    narrower_than разворачивается, опубликованный broader добавляет то же ребро.
    Обратные рёбра сами не создаются. Цикл запрещён у типа, которому схема его не разрешает.
    """

    bad: list[str] = []
    nodes = {
        concept.id: (concept.semantic_role, concept.dimension)
        for concept in concepts.values()
    }
    edges = [
        (concept.id, relation.type, relation.target)
        for concept in concepts.values()
        for relation in concept.relations
    ]
    bad.extend(constraint_errors(nodes, edges))
    children: dict[str, set[str]] = {}
    parents: dict[str, set[str]] = {}

    def link(parent: str, child: str) -> None:
        children.setdefault(parent, set()).add(child)

    for concept in concepts.values():
        for target in concept.broader_than:
            link(concept.id, target)
            parents.setdefault(target, set()).add(concept.id)
        for parent_name in concept.relation_targets("narrower_than"):
            if parent_name not in concepts:
                continue
            link(parent_name, concept.id)
            parents.setdefault(concept.id, set()).add(parent_name)
        parent = concept.broader
        if parent is None:
            continue
        if parent == concept.id or parent not in concepts:
            bad.append(concept.id)
            continue
        link(parent, concept.id)
        declared = parents.get(concept.id)
        if declared is not None and declared != {parent}:
            bad.append(concept.id)
    for spec in RELATION_TYPES.values():
        if (
            not spec.active
            or spec.cycles_allowed
            or spec.name in {"broader_than", "narrower_than"}
        ):
            continue
        found = {
            concept.id: concept.relation_targets(spec.name)
            for concept in concepts.values()
            if concept.relation_targets(spec.name)
        }
        member = _cycle_member(found)
        if member:
            bad.append(f"cycle:{spec.name}")
            bad.append(member)
            bad.append(f"цикл отношения «{spec.name}» проходит через «{member}»")
    hierarchy = {node: tuple(sorted(kids)) for node, kids in children.items()}
    member = _cycle_member(hierarchy)
    if member:
        bad.append("cycle:broader")
        bad.append(member)
        bad.append(f"цикл иерархии понятий проходит через «{member}»")
    if bad:
        raise GlossaryInvalid(_unique(bad))


def _cycle_member(edges: Mapping[str, tuple[str, ...]]) -> str | None:
    color: dict[str, int] = {}

    def walk(node: str) -> str | None:
        color[node] = 1
        for nxt in edges.get(node, ()):
            state = color.get(nxt, 0)
            if state == 1:
                return nxt
            if state == 0:
                found = walk(nxt)
                if found:
                    return found
        color[node] = 2
        return None

    for node in edges:
        if color.get(node, 0) == 0:
            found = walk(node)
            if found:
                return found
    return None


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _optional_str(raw: object, name: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw:
        raise GlossaryInvalid([name])
    return raw


def _range(raw: object, name: str) -> tuple[str, str] | None:
    if raw is None:
        return None
    if (
        isinstance(raw, list)
        and len(raw) == 2
        and all(isinstance(item, str) for item in raw)
    ):
        return (raw[0], raw[1])
    raise GlossaryInvalid([name])


abbrev_claims = _abbrev_claims


bucket = _bucket


check_relations = _check_relations


concept = _concept


cycle_member = _cycle_member


labels = _labels


optional_str = _optional_str


owns_bare = _owns_bare


place = _place


pref = _pref


publish = _publish


range = _range


relations = _relations


string_map = _string_map


strings = _strings


take = _take


unique = _unique


unique_hits = _unique_hits


xref = _xref


yield_body = _yield_body

__all__ = [
    "abbrev_claims",
    "bucket",
    "check_relations",
    "concept",
    "cycle_member",
    "labels",
    "optional_str",
    "owns_bare",
    "place",
    "pref",
    "publish",
    "range",
    "relations",
    "string_map",
    "strings",
    "take",
    "unique",
    "unique_hits",
    "xref",
    "yield_body",
]
