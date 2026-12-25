"""Голова книги, версии, актор и ответы чтения."""

from __future__ import annotations

from dataclasses import dataclass, field

from .keys import FAS_VERSION, derive_key_for


@dataclass(frozen=True)
class Actor:
    user_id: str = "anonymous"
    client_id: str = "anonymous"


@dataclass(frozen=True)
class BuilderRef:
    job_id: str
    summary_etag: str
    context_schema_version: str
    graph_schema_version: str

    def as_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "summary_etag": self.summary_etag,
            "context_schema_version": self.context_schema_version,
            "graph_schema_version": self.graph_schema_version,
        }


@dataclass(frozen=True)
class Versions:
    glossary: str = "none"
    taxonomy: str = "core-1"
    calibrator: str = "none"
    profile: str = "p-0"
    embed_model: str = ""
    rerank_model: str = ""
    clm_model: str = ""
    fas: str = FAS_VERSION
    model_types: str = "none"
    model_type_seq: int = 0
    sheet_roles: str = "none"

    def as_dict(self) -> dict:
        return {
            "glossary": self.glossary,
            "taxonomy": self.taxonomy,
            "calibrator": self.calibrator,
            "profile": self.profile,
            "models": {
                "embed": self.embed_model,
                "rerank": self.rerank_model,
                "clm": self.clm_model,
            },
            "fas": self.fas,
            "model_types": self.model_types,
            "model_type_seq": self.model_type_seq,
            "sheet_roles": self.sheet_roles,
        }

    def derive(self, state_seq: int) -> str:
        return derive_key_for(
            state_seq=state_seq,
            glossary_version=self.glossary,
            taxonomy_version=self.taxonomy,
            calibrator_version=self.calibrator,
            embed_model=self.embed_model,
            rerank_model=self.rerank_model,
            clm_model=self.clm_model,
            profile_version=self.profile,
            model_types_version=self.model_types,
            model_type_seq=self.model_type_seq,
            sheet_roles_version=self.sheet_roles,
        )


@dataclass
class Head:
    build_key: str
    state_seq: int
    derive_key: str
    versions: dict
    mdl_version: str = "1"
    fence: int = 0
    token: str | None = None
    next_binding_occurrence: int = 0
    retired_binding_keys: tuple[str, ...] = ()
    binding_review: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "build_key": self.build_key,
            "state_seq": self.state_seq,
            "derive_key": self.derive_key,
            "versions": self.versions,
            "mdl_version": self.mdl_version,
            "fence": self.fence,
            "next_binding_occurrence": self.next_binding_occurrence,
            "retired_binding_keys": list(self.retired_binding_keys),
            "binding_review": list(self.binding_review),
        }


@dataclass(frozen=True)
class Summary:
    etag: str
    context_schema_version: str
    graph_schema_version: str
    status: str
    warnings: tuple[str, ...] = ()
    counters: dict = field(default_factory=dict)


@dataclass(frozen=True)
class NotModified:
    """304. Тела нет, ETag тот же."""

    etag: str


@dataclass(frozen=True)
class Changed:
    """HEAD/GET ответили другим ETag."""

    etag: str


@dataclass(frozen=True)
class ReportNotReady:
    """409, пока builder пересобирает публикацию."""

    error: str = "report_not_ready"

    def as_dict(self) -> dict:
        return {"error": self.error}
