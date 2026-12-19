"""Таксономия и метки глоссария (§5.1, §5.2). Без ввода-вывода."""

from __future__ import annotations

from .glossary_build import (
    build_package,
    with_profile,
)
from .glossary_dict import parse_dictionary_groups
from .glossary_labels import (
    LabelFeatures,
    fold,
    generic_case_label,
    inclusion_total_head,
    label_features,
    label_keys,
    label_phrase,
    label_scan,
    label_surface,
    normalize_label,
    peel,
    stated_price_terms,
)
from .glossary_model import (
    Concept,
    ConceptRelation,
    GlossaryInvalid,
    GlossaryPackage,
    LabelHit,
)

__all__ = [
    "Concept",
    "ConceptRelation",
    "GlossaryInvalid",
    "GlossaryPackage",
    "LabelFeatures",
    "LabelHit",
    "build_package",
    "fold",
    "generic_case_label",
    "inclusion_total_head",
    "label_features",
    "label_keys",
    "label_phrase",
    "label_scan",
    "label_surface",
    "normalize_label",
    "parse_dictionary_groups",
    "peel",
    "stated_price_terms",
    "with_profile",
]
