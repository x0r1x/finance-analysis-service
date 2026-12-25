"""Построение ключей object store только из проверенных идентификаторов."""

from __future__ import annotations

from finance_analysis.domain.kernel import build_key as check_build
from finance_analysis.domain.kernel import dataset_name
from finance_analysis.domain.kernel import derive_key as check_derive
from finance_analysis.domain.kernel import job_id as check_job
from finance_analysis.domain.kernel import ulid as check_ulid

PROJECTION = {"dim_row", "dim_period", "fact_observation", "graph_links"}
DERIVED = {"row_semantics", "period_semantics", "bindings", "coverage"}
RESULT_FILES = {"result.json", "run.parquet", "findings.parquet", "ratios.parquet"}


def book(job_id: str) -> str:
    return f"books/{check_job(job_id)}"


def head_key(job_id: str) -> str:
    return f"{book(job_id)}/_head.json"


def initial_binding_build_key(job_id: str) -> str:
    return f"{book(job_id)}/_state/initial_binding_build"


def binding_sources_key(job_id: str) -> str:
    return f"{book(job_id)}/_state/binding_sources.json"


def manifest_key(job_id: str, build: str) -> str:
    return f"{book(job_id)}/{check_build(build)}/manifest.json"


def build_index_key(job_id: str, build: str) -> str:
    return f"{book(job_id)}/_builds/{check_build(build)}.json"


def projection_key(job_id: str, build: str, attempt: str, dataset: str) -> str:
    name = dataset_name(dataset)
    if name not in PROJECTION:
        from finance_analysis.domain.kernel import InvalidId

        raise InvalidId(f"набор {dataset} не проекция")
    return f"{book(job_id)}/{check_build(build)}/a/{check_ulid(attempt)}/projection/{name}.parquet"


def derived_file(
    job_id: str, build: str, derive: str, attempt: str, dataset: str
) -> str:
    name = dataset_name(dataset)
    if name not in DERIVED:
        from finance_analysis.domain.kernel import InvalidId

        raise InvalidId(f"набор {dataset} не derived")
    return (
        f"{book(job_id)}/{check_build(build)}/derived/{check_derive(derive)}"
        f"/a/{check_ulid(attempt)}/{name}.parquet"
    )


def derived_done(job_id: str, build: str, derive: str) -> str:
    return (
        f"{book(job_id)}/{check_build(build)}/derived/{check_derive(derive)}/_done.json"
    )


def result_rel(analysis_id: str, name: str) -> str:
    """Путь файла результата относительно папки сборки (так его перечисляет result.json)."""

    if name not in RESULT_FILES:
        from finance_analysis.domain.kernel import InvalidId

        raise InvalidId(f"файл результата {name} вне белого списка")
    return f"results/{check_ulid(analysis_id)}/{name}"


def result_key(job_id: str, build: str, analysis_id: str, name: str) -> str:
    return f"{book(job_id)}/{check_build(build)}/{result_rel(analysis_id, name)}"


def report_index_key(job_id: str, analysis_id: str) -> str:
    return f"{book(job_id)}/_reports/{check_ulid(analysis_id)}.json"


def report_index_prefix(job_id: str) -> str:
    return f"{book(job_id)}/_reports/"


def semantic_model_manifest(version: str) -> str:
    from finance_analysis.domain.kernel import derive_key as check_hex16

    return f"semantic_models/{check_hex16(version)}.json"


def semantic_model_head() -> str:
    return "semantic_models/_head.json"


def log_key(job_id: str, seq: int) -> str:
    if seq < 1 or seq > 10**20:
        from finance_analysis.domain.kernel import InvalidId

        raise InvalidId("номер журнала вне диапазона")
    return f"{book(job_id)}/_state/log/{seq:020d}.json"


def operation_key(op_id: str) -> str:
    return f"operations/{check_ulid(op_id)}/op.json"


def operation_event_key(op_id: str, seq: int) -> str:
    return f"operations/{check_ulid(op_id)}/events/{seq:06d}.json"


def operation_seal_key(op_id: str) -> str:
    """Решение «публиковать или отменить». В тело операции не входит."""

    return f"operations/{check_ulid(op_id)}/seal.json"


def operation_load_terminal_key(op_id: str) -> str:
    """Known load result awaiting the terminal-outcome seal; not an event."""

    return f"operations/{check_ulid(op_id)}/load-terminal.json"


def operation_stage_key(op_id: str, attempt: str, name: str) -> str:
    """Черновик одного прогона. В выдачу книги и в тело операции не входит."""

    if not attempt.isalnum() or "/" in name or name in {"", ".", ".."}:
        from finance_analysis.domain.kernel import InvalidId

        raise InvalidId("черновик операции")
    return f"operations/{check_ulid(op_id)}/stage/{attempt}/{name}"


def operation_stage_ready_key(op_id: str) -> str:
    """Какая попытка стала набором. В тело операции не входит."""

    return f"operations/{check_ulid(op_id)}/stage.json"
