"""Слой kernel. Модули без предметного решения и без импорта других пакетов domain."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .currency import (
        resolve_currencies as resolve_currencies,
    )
    from .deadline import (
        Deadline as Deadline,
    )
    from .deadline import (
        bind_request_deadline as bind_request_deadline,
    )
    from .deadline import (
        effective as effective,
    )
    from .deadline import (
        reset_request_deadline as reset_request_deadline,
    )
    from .deadline import (
        sync_wait as sync_wait,
    )
    from .errors import (
        AlreadyExists as AlreadyExists,
    )
    from .errors import (
        BindingConflict as BindingConflict,
    )
    from .errors import (
        BookBusy as BookBusy,
    )
    from .errors import (
        BuilderUnstable as BuilderUnstable,
    )
    from .errors import (
        DeadlineExceeded as DeadlineExceeded,
    )
    from .errors import (
        DecisionApplyFailed as DecisionApplyFailed,
    )
    from .errors import (
        DependencyUnavailable as DependencyUnavailable,
    )
    from .errors import (
        FasError as FasError,
    )
    from .errors import (
        Forbidden as Forbidden,
    )
    from .errors import (
        GlossaryBusy as GlossaryBusy,
    )
    from .errors import (
        GlossaryRegression as GlossaryRegression,
    )
    from .errors import (
        IdempotencyReused as IdempotencyReused,
    )
    from .errors import (
        InternalError as InternalError,
    )
    from .errors import (
        Interrupted as Interrupted,
    )
    from .errors import (
        InvalidArgument as InvalidArgument,
    )
    from .errors import (
        InvalidId as InvalidId,
    )
    from .errors import (
        InvalidTransition as InvalidTransition,
    )
    from .errors import (
        ModelDegraded as ModelDegraded,
    )
    from .errors import (
        NoAudit as NoAudit,
    )
    from .errors import (
        NotAcceptable as NotAcceptable,
    )
    from .errors import (
        NotFound as NotFound,
    )
    from .errors import (
        NotImplementedYet as NotImplementedYet,
    )
    from .errors import (
        Overloaded as Overloaded,
    )
    from .errors import (
        PreconditionFailed as PreconditionFailed,
    )
    from .errors import (
        PreconditionRequired as PreconditionRequired,
    )
    from .errors import (
        ProposalDecided as ProposalDecided,
    )
    from .errors import (
        RateLimited as RateLimited,
    )
    from .errors import (
        RequestInProgress as RequestInProgress,
    )
    from .errors import (
        SemanticRejected as SemanticRejected,
    )
    from .errors import (
        StaleParent as StaleParent,
    )
    from .errors import (
        StartupError as StartupError,
    )
    from .errors import (
        TooManyInflight as TooManyInflight,
    )
    from .errors import (
        UnsupportedBuilderShape as UnsupportedBuilderShape,
    )
    from .expression import (
        evaluate as evaluate,
    )
    from .expression import (
        literals_of as literals_of,
    )
    from .expression import (
        names_of as names_of,
    )
    from .expression import (
        parse_expression as parse_expression,
    )
    from .ids import (
        actor_token as actor_token,
    )
    from .ids import (
        build_key as build_key,
    )
    from .ids import (
        concept_id as concept_id,
    )
    from .ids import (
        dataset_name as dataset_name,
    )
    from .ids import (
        derive_key as derive_key,
    )
    from .ids import (
        fingerprint as fingerprint,
    )
    from .ids import (
        job_id as job_id,
    )
    from .ids import (
        profile_id as profile_id,
    )
    from .ids import (
        ulid as ulid,
    )
    from .paths import (
        configs_root as configs_root,
    )
    from .provenance import (
        FinancialFactProvenance as FinancialFactProvenance,
    )
    from .provenance import (
        ProvenanceIntegrityError as ProvenanceIntegrityError,
    )
    from .provenance import (
        ProvenanceJoinError as ProvenanceJoinError,
    )
    from .provenance import (
        UndefinedFinancialFact as UndefinedFinancialFact,
    )
    from .provenance import (
        assemble_financial_fact_provenance as assemble_financial_fact_provenance,
    )
    from .state import (
        fold as fold,
    )


__all__ = (
    "AlreadyExists",
    "BindingConflict",
    "BookBusy",
    "BuilderUnstable",
    "Deadline",
    "DeadlineExceeded",
    "DecisionApplyFailed",
    "DependencyUnavailable",
    "FasError",
    "FinancialFactProvenance",
    "Forbidden",
    "GlossaryBusy",
    "GlossaryRegression",
    "IdempotencyReused",
    "InternalError",
    "Interrupted",
    "InvalidArgument",
    "InvalidId",
    "InvalidTransition",
    "ModelDegraded",
    "NoAudit",
    "NotAcceptable",
    "NotFound",
    "NotImplementedYet",
    "Overloaded",
    "PreconditionFailed",
    "PreconditionRequired",
    "ProposalDecided",
    "ProvenanceIntegrityError",
    "ProvenanceJoinError",
    "RateLimited",
    "RequestInProgress",
    "SemanticRejected",
    "StaleParent",
    "StartupError",
    "TooManyInflight",
    "UndefinedFinancialFact",
    "UnsupportedBuilderShape",
    "actor_token",
    "assemble_financial_fact_provenance",
    "bind_request_deadline",
    "build_key",
    "concept_id",
    "configs_root",
    "dataset_name",
    "derive_key",
    "effective",
    "evaluate",
    "fingerprint",
    "fold",
    "job_id",
    "literals_of",
    "names_of",
    "parse_expression",
    "profile_id",
    "reset_request_deadline",
    "resolve_currencies",
    "sync_wait",
    "ulid",
)

_EXPORTS = {
    "AlreadyExists": "errors",
    "BindingConflict": "errors",
    "BookBusy": "errors",
    "BuilderUnstable": "errors",
    "Deadline": "deadline",
    "DeadlineExceeded": "errors",
    "DecisionApplyFailed": "errors",
    "DependencyUnavailable": "errors",
    "FasError": "errors",
    "FinancialFactProvenance": "provenance",
    "Forbidden": "errors",
    "GlossaryBusy": "errors",
    "GlossaryRegression": "errors",
    "IdempotencyReused": "errors",
    "InternalError": "errors",
    "Interrupted": "errors",
    "InvalidArgument": "errors",
    "InvalidId": "errors",
    "InvalidTransition": "errors",
    "ModelDegraded": "errors",
    "NoAudit": "errors",
    "NotAcceptable": "errors",
    "NotFound": "errors",
    "NotImplementedYet": "errors",
    "Overloaded": "errors",
    "PreconditionFailed": "errors",
    "PreconditionRequired": "errors",
    "ProposalDecided": "errors",
    "ProvenanceIntegrityError": "provenance",
    "ProvenanceJoinError": "provenance",
    "RateLimited": "errors",
    "RequestInProgress": "errors",
    "SemanticRejected": "errors",
    "StaleParent": "errors",
    "StartupError": "errors",
    "TooManyInflight": "errors",
    "UndefinedFinancialFact": "provenance",
    "UnsupportedBuilderShape": "errors",
    "actor_token": "ids",
    "assemble_financial_fact_provenance": "provenance",
    "bind_request_deadline": "deadline",
    "build_key": "ids",
    "concept_id": "ids",
    "configs_root": "paths",
    "dataset_name": "ids",
    "derive_key": "ids",
    "effective": "deadline",
    "evaluate": "expression",
    "fingerprint": "ids",
    "fold": "state",
    "job_id": "ids",
    "literals_of": "expression",
    "names_of": "expression",
    "parse_expression": "expression",
    "profile_id": "ids",
    "reset_request_deadline": "deadline",
    "resolve_currencies": "currency",
    "sync_wait": "deadline",
    "ulid": "ids",
}


_ALIASES: dict[str, str] = {}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"{__name__}.{module_name}")
    return getattr(module, _ALIASES.get(name, name))


def __dir__() -> list[str]:
    return sorted(__all__)
