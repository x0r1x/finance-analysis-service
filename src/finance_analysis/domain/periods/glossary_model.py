"""glossary model."""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import (
    dataclass,
    field,
)
from types import MappingProxyType

from finance_analysis.domain.model_types import (
    RELATION_TYPES,
    coarse_kind,
    coarse_unit,
    default_aggregation,
    permits,
)

from .glossary_labels import LEADING_LINE as _LEADING_LINE
from .glossary_labels import LINE_FILLER as _LINE_FILLER
from .glossary_labels import TRAILING_LINE as _TRAILING_LINE
from .glossary_labels import Peeled as _Peeled
from .glossary_labels import fold as _fold
from .glossary_labels import inclusion_total_head, label_surface
from .glossary_labels import peel as _peel


class GlossaryInvalid(ValueError):
    """Битый пакет. labels — строки, из-за которых загрузка отказала."""

    def __init__(self, labels: list[str]) -> None:
        self.labels = list(labels)
        super().__init__("метки глоссария: " + ", ".join(self.labels))


@dataclass(frozen=True)
class LabelHit:
    concept: str
    kind: str
    text: str


@dataclass(frozen=True)
class ConceptRelation:
    """Ребро от понятия-источника к понятию-цели. Обратное ребро не достраивается."""

    type: str
    target: str


@dataclass(frozen=True)
class Concept:
    id: str
    semantic_role: str
    dimension: str
    temporal_nature: str
    expected_sign: str | None
    expects_formula: bool
    prefer: str | None
    relations: tuple[ConceptRelation, ...]
    validation_range: tuple[str, str] | None
    not_all_zero: bool
    plausible: tuple[object, ...]
    pref: Mapping[str, str]
    negative: tuple[str, ...]
    definition: Mapping[str, str]
    expand: Mapping[str, str]
    broader: str | None
    xref_ifrs: str | None = None
    xref_gaap: str | None = None
    aggregation: str | None = None
    pricing_basis: str | None = None
    billing_period: str | None = None
    object_aggregation: str | None = None
    weight: str | None = None

    def relation_targets(self, kind: str) -> tuple[str, ...]:
        """Цели рёбер, записанных на этом понятии. Входящие и обратные не достраиваются."""

        return tuple(item.target for item in self.relations if item.type == kind)

    @property
    def composed_of(self) -> tuple[str, ...]:
        return self.relation_targets("composed_of")

    @property
    def broader_than(self) -> tuple[str, ...]:
        return self.relation_targets("broader_than")

    @property
    def related_to(self) -> tuple[str, ...]:
        return self.relation_targets("related_to")

    def targets_for(self, use: str) -> tuple[str, ...]:
        """Цели связей, которым реестр разрешает этот расчётный режим.

        substitution — подставить понятие вместо другого. aggregation — сложить
        цели в значение источника. reconciliation — сверить состав. Смысловая
        связь, в том числе related_to, эти режимы не открывает.
        """

        return tuple(item.target for item in self.relations if permits(item.type, use))

    @property
    def kind(self) -> str:
        """Устаревшая ось. `assumption` читается как parameter, безразмерная мера — как ratio."""

        return coarse_kind(self.semantic_role, self.dimension)

    @property
    def unit(self) -> str:
        """Устаревшая грубая единица. Новая размерность не притворяется money, ratio или count."""

        return coarse_unit(self.dimension)

    @property
    def form(self) -> str:
        """Математическая форма: безразмерная размерность — ratio, остальное — amount."""

        return "ratio" if self.dimension == "ratio" else "amount"

    @property
    def effective_aggregation(self) -> str:
        """Свёртка по времени. Среднее только если оно написано. По объектам этот метод не ходит."""

        return self.aggregation or default_aggregation(self.temporal_nature)

    def sign_conflict(self, row_sign: str | None) -> bool:
        """Приток и отток сверяются со знаком. Запас не носит знак, но поток на запасе — конфликт."""

        if not row_sign:
            return False
        if self.expected_sign:
            return row_sign != self.expected_sign
        return self.temporal_nature == "stock" and row_sign in {"inflow", "outflow"}


def _incoming_index(
    concepts: Mapping[str, Concept],
) -> Mapping[tuple[str, str], tuple[str, ...]]:
    """Источники рёбер, указывающих на понятие. Порядок id фиксируется здесь."""

    buckets: dict[tuple[str, str], list[str]] = {}
    for source, concept in concepts.items():
        for relation in concept.relations:
            buckets.setdefault((relation.target, relation.type), []).append(source)
    return MappingProxyType(
        {key: tuple(sorted(sources)) for key, sources in buckets.items()}
    )


@dataclass(frozen=True)
class GlossaryPackage:
    taxonomy: str
    concepts: Mapping[str, Concept]
    flows: Mapping[str, tuple[str, ...]]
    markers: Mapping[str, tuple[str, ...]]
    _by_norm: Mapping[str, LabelHit]
    # Одна нормализованная метка на два понятия только с пометкой ambiguous у обеих.
    # Уверенного победителя у такой метки нет: кандидаты читает ambiguous_hits.
    _ambiguous: Mapping[str, tuple[LabelHit, ...]] = field(default_factory=dict)
    # Несколько исходных текстов одного ключа. Хвост в скобках ключ не меняет.
    _surfaces: Mapping[str, tuple[LabelHit, ...]] = field(default_factory=dict)
    # (цель, тип ребра) → источники. Собирается один раз, обратные рёбра не хранит.
    _incoming: Mapping[tuple[str, str], tuple[str, ...]] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "_incoming", _incoming_index(self.concepts))

    @property
    def ids(self) -> frozenset[str]:
        return frozenset(self.concepts)

    def semantic_targets(self, concept_id: str, kind: str) -> tuple[str, ...]:
        """Семантически доступные цели. Записанные рёбра пакета не меняются.

        Сначала цели, записанные на самом понятии, в их порядке. Для
        симметричного типа затем источники входящих рёбер того же типа.
        Если обратное имя другое, затем источники рёбер этого обратного типа,
        которые указывают сюда. Повторы отбрасываются, входящие источники
        идут по id. Индекс входящих рёбер собран при сборке пакета: этот
        метод понятия заново не перебирает. Транзитивное замыкание не строится.
        Расчётные права это чтение не даёт: их по-прежнему смотрит `targets_for`.
        """

        concept = self.concepts.get(concept_id)
        spec = RELATION_TYPES.get(kind)
        if concept is None or spec is None:
            return ()
        found: list[str] = []
        seen: set[str] = set()

        def add(name: str) -> None:
            if name == concept_id or name in seen:
                return
            seen.add(name)
            found.append(name)

        for target in concept.relation_targets(kind):
            add(target)
        incoming: list[str] = []
        if spec.symmetric:
            incoming.append(kind)
        inverse = spec.inverse
        if inverse and inverse != kind:
            incoming.append(inverse)
        if not incoming:
            return tuple(found)
        sources: set[str] = set()
        for edge_kind in incoming:
            sources.update(self._incoming.get((concept_id, edge_kind), ()))
        for other_id in sorted(sources):
            add(other_id)
        return tuple(found)

    def resolve(self, text: str) -> LabelHit | None:
        found = self.resolve_match(text)
        return found[0] if found else None

    def resolve_match(self, text: str) -> tuple[LabelHit, str] | None:
        """Одно понятие и сила: exact — тело подписи, abbrev — только скобка.

        Два ключа на разные понятия не привязываются. Тело, совпавшее вместе со
        своей аббревиатурой, остаётся exact. Голова подписи до пояснения в скобках
        тоже exact, если она совпала с меткой глоссария. Метка, помеченная
        ambiguous у нескольких понятий, сюда не попадает.
        """

        surface = label_surface(text)
        peeled = _peel(text)
        body = _fold(peeled.body)
        direct = self._by_norm.get(surface)
        if (
            direct is not None
            and label_surface(direct.text) == surface
            and surface != body
        ):
            return direct, "exact"
        if body and body in self._ambiguous:
            return None
        found: list[tuple[LabelHit, str]] = []
        if body:
            hit = self._select(body, text)
            # Скобка не должна оставлять одно короткое слово вместо более длинной метки.
            if hit is not None and not (peeled.stem and self._short_word(body, hit)):
                found.append((hit, "exact"))
        for abbrev in peeled.abbrevs:
            key = _fold(abbrev)
            if not key or key == body:
                continue
            hit = self._select(key, text)
            if hit is None or any(
                item.concept == hit.concept for item, _strength in found
            ):
                continue
            found.append((hit, "abbrev"))
        for code in peeled.codes:
            key = _fold(code)
            if not key or key == body:
                continue
            hit = self._select(key, text)
            if hit is None or any(
                item.concept == hit.concept for item, _strength in found
            ):
                continue
            found.append((hit, "exact"))
        if len({hit.concept for hit, _strength in found}) == 1:
            return found[0]
        if found:
            return None
        unlisted = self._unlisted_line(text, peeled)
        if unlisted is not None:
            return unlisted
        head = inclusion_total_head(peeled.body)
        if not head:
            return None
        nested = self.resolve_match(head)
        if nested is None or nested[1] != "exact":
            return None
        return nested[0], "exact"

    def _unlisted_line(self, text: str, peeled: _Peeled) -> tuple[LabelHit, str] | None:
        """Код формы в подписи или голое «Себестоимость», если словаря ещё нет.

        Остаток подписи должен быть тем же понятием, что и код. Чужое понятие
        и неизвестный остаток строку не привязывают. Год в хвосте кодом не
        считается. Скобка, которая изменила тело, короткое слово не открывает.
        """

        coded, hit = self._coded_line(text)
        if not coded:
            coded, hit = self._coded_line(peeled.body)
        if coded:
            return (hit, "exact") if hit is not None else None
        if peeled.stem:
            return None
        body = _fold(peeled.body)
        if body != "себестоимость" or body in self._by_norm or body in self._ambiguous:
            return None
        if "cogs" not in self.concepts:
            return None
        return LabelHit("cogs", "alt", "Себестоимость"), "exact"

    def _short_word(self, body: str, hit: LabelHit) -> bool:
        """Совпало само короткое слово, хотя у понятия есть более длинная метка."""

        if _fold(hit.text) != body:
            return False
        prefix = f"{body} "
        return any(
            other.concept == hit.concept and _fold(other.text).startswith(prefix)
            for other in self._by_norm.values()
        )

    def _coded_line(self, text: str) -> tuple[bool, LabelHit | None]:
        raw = unicodedata.normalize("NFC", text).strip()
        leading = _LEADING_LINE.search(raw)
        trailing = None if leading else _TRAILING_LINE.search(raw)
        match = leading or trailing
        if match is None:
            return False, None
        digits, rest = (
            (match.group(1), match.group(2))
            if leading
            else (match.group(2), match.group(1))
        )
        rest = rest.strip(" .")
        if not rest or rest == raw:
            return False, None
        owners = self.concepts_for_code(digits)
        if len(owners) != 1:
            return False, None
        code_hit = self.resolve(digits)
        if (
            code_hit is None
            or code_hit.concept != owners[0]
            or code_hit.kind != "hidden"
        ):
            return True, None
        if _fold(rest) in _LINE_FILLER:
            return True, code_hit
        rest_hit = self.resolve(rest)
        if rest_hit is None or rest_hit.concept != code_hit.concept:
            return True, None
        return True, rest_hit

    def _select(self, key: str, text: str) -> LabelHit | None:
        """Поверхность ключа, чей текст совпал со строкой. Иначе первая."""

        pool = self._surfaces.get(key)
        if not pool:
            return self._by_norm.get(key)
        wanted = label_surface(text)
        for hit in pool:
            if label_surface(hit.text) == wanted:
                return hit
        return pool[0]

    def ambiguous_hits(self, text: str) -> tuple[LabelHit, ...]:
        """Кандидаты метки, которую делят несколько понятий. Уверенного совпадения нет.

        Тело, уже занятое одним понятием, этот список не открывает: аббревиатура
        в скобке не спорит с точной меткой.
        """

        peeled = _peel(text)
        body = _fold(peeled.body)
        if body and body in self._by_norm:
            return ()
        keys: list[str] = []
        if body:
            keys.append(body)
        for abbrev in peeled.abbrevs:
            key = _fold(abbrev)
            if key and key not in keys:
                keys.append(key)
        for code in peeled.codes:
            key = _fold(code)
            if key and key not in keys:
                keys.append(key)
        found: list[LabelHit] = []
        seen: set[str] = set()
        wanted = label_surface(text)
        for key in keys:
            by_concept: dict[str, list[LabelHit]] = {}
            for hit in self._ambiguous.get(key, ()):
                by_concept.setdefault(hit.concept, []).append(hit)
            for concept, hits in by_concept.items():
                if concept in seen:
                    continue
                seen.add(concept)
                found.append(
                    next(
                        (item for item in hits if label_surface(item.text) == wanted),
                        hits[0],
                    )
                )
        return tuple(found)

    def concepts_for_code(self, digits: str) -> tuple[str, ...]:
        """Понятия, чья метка — этот код строки. Пусто, если кода в глоссарии нет."""

        if not isinstance(digits, str) or not digits.isdigit():
            return ()
        found: list[str] = []
        seen: set[str] = set()
        for text in (digits, f"стр. {digits}"):
            key = _fold(text)
            hit = self._by_norm.get(key)
            if hit is not None and hit.concept not in seen:
                seen.add(hit.concept)
                found.append(hit.concept)
            for item in self._ambiguous.get(key, ()):
                if item.concept not in seen:
                    seen.add(item.concept)
                    found.append(item.concept)
        return tuple(found)

    def display_label(self, concept: str, lang: str) -> str | None:
        return self.concepts[concept].pref.get(lang)


incoming_index = _incoming_index

__all__ = [
    "incoming_index",
]
