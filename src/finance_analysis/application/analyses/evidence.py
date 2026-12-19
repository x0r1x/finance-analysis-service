"""Матрица улик и вспомогательные расчёты коэффициента."""

from __future__ import annotations

from finance_analysis.domain.calculation import STATEMENT_TRACE_METRICS, primaries
from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.kernel import InvalidArgument, NotFound

RATIO_METRICS = (
    "dscr",
    "icr",
    "icr_ebit",
    "adscr",
    "dscr_min",
    "dscr_avg",
    "llcr",
    "plcr",
    "net_debt_ebitda",
    "total_debt",
    "escrow_coverage",
    "escrow_blended_rate",
    "npv",
    "irr",
    "debt_incl_off_balance",
    "fcff",
    "ncf",
    "icr_lease",
    "total_debt_ebitda",
    "debt_off_balance_ebitda",
    "fcf_identity",
    "ncf_period",
    "current_ratio",
    "quick_ratio",
    "cash_ratio",
    "debt_to_equity",
    "debt_to_assets",
    "gross_margin",
    "operating_margin",
    "net_margin",
    "asset_turnover",
    "inventory_turnover",
    "receivables_turnover",
    "payables_turnover",
    "cfo_margin",
    "working_capital_turnover",
)

# Реализации, которые собирают EvidenceBook. Остальные каталожные — evidence_not_supported.
EVIDENCE_AVAILABLE = frozenset(
    {
        ("dscr", "dscr@1"),
        ("dscr", "dscr.pf@1"),
        ("icr", "icr@1"),
        ("icr_ebit", "icr_ebit@1"),
        ("adscr", "adscr@1"),
        ("dscr_min", "dscr_min@1"),
        ("dscr_avg", "dscr_avg@1"),
    }
)

# Поля строки метрики, которые уходят в `inputs_json` результата.
RATIO_EXTRAS = (
    "variant",
    "direction",
    "basis",
    "window",
    "over",
    "inputs",
    "ebitda_sign",
)

TRACE_CELLS = 4

TRACE_DEPTH = 8

TRACE_DEPTH_MAX = 32

_EVIDENCE_RANK = {"published": 0, "incomplete": 1, "absent": 2}


def _apply_rule_evidence(envelope: dict, records: list) -> None:
    """Полнота доказательства — отдельный контракт. Расчёт в находку не копируется."""

    if not records:
        return
    result = envelope.setdefault("result_data", {})
    result["rule_evidence"] = records
    grouped: dict[str, list] = {}
    for record in records:
        code = record.get("code")
        if isinstance(code, str):
            grouped.setdefault(code, []).append(record)
    for finding in result.get("findings") or []:
        items = grouped.get(finding.get("code"))
        if not items:
            continue
        complete = all(
            item["status"] == "published" and item["evidence_complete"]
            for item in items
        )
        worst = max(items, key=lambda item: _EVIDENCE_RANK[item["status"]])
        finding["evidence_complete"] = complete
        finding["evidence_status"] = "published" if complete else worst["status"]


def evidence_matrix() -> tuple[tuple[str, str, str], ...]:
    """Каждая реализация каталожной метрики: evidence_available или evidence_not_supported."""

    import finance_analysis.domain.calculation.coverage.covenant.bank
    import finance_analysis.domain.calculation.coverage.covenant.cash
    import finance_analysis.domain.calculation.coverage.covenant.reported
    import finance_analysis.domain.calculation.coverage.engine.cover_metrics
    import finance_analysis.domain.calculation.coverage.engine.housing_cover
    import finance_analysis.domain.calculation.coverage.engine.metrics
    import finance_analysis.domain.calculation.debt.debt_incl_off_balance
    import finance_analysis.domain.calculation.debt.total_debt  # noqa: F401
    from finance_analysis.domain.calculation import REGISTRY

    rows = []
    for (metric, formula), item in sorted(REGISTRY.items()):
        if metric not in RATIO_METRICS:
            continue
        version = item.implementation_version or formula
        status = (
            "evidence_available"
            if (metric, version) in EVIDENCE_AVAILABLE
            else "evidence_not_supported"
        )
        rows.append((metric, version, status))
    return tuple(rows)


def _digest_for(
    name: str,
    *,
    metric,
    variant,
    dscr_variant,
    catalog,
    digests,
    replace,
    formula_id_of,
    registry,
    compile_definition,
) -> str | None:
    own_variant = (
        dscr_variant if name == "dscr" else (variant if name == metric else None)
    )
    cache_key = f"{name}.{own_variant}" if own_variant else name
    if cache_key in digests:
        return digests[cache_key]
    digest = None
    if catalog:
        record = catalog.get(cache_key) or catalog.get(name)
        if record is not None:
            formula = formula_id_of(name, own_variant, {})
            impl = registry.get((name, formula))
            if impl is not None and impl.implementation_version:
                record = replace(
                    record,
                    executor_key=formula,
                    executor_id=formula,
                    executor_version=impl.implementation_version,
                )
            digest = compile_definition(record, catalog).definition_hash
    digests[cache_key] = digest
    return digest


def _bind_definition_hash(
    evidences, start: int, metric: str, catalog, variant, dscr_variant
) -> None:
    """Пишет хеш определения на улики этого прогона, у которых он ещё не задан.

    Уже записанный хеш не подменяется. Исполнитель запрошенной метрики берётся
    из реестра: ADSCR это ``adscr@1``. Родитель DSCR, которого посчитал
    ``calculate_coverage(metric="dscr")``, запечатан как ``dscr@1``. Если ``dscr``
    не запрашивали, плана DSCR нет и вариант книги в этот проход не входил.
    Такой родитель остаётся без ``definition_hash``: хеш ``dscr.pf`` при
    ``implementation`` ``dscr@1`` называл бы путь, который не шёл.
    Хеш — SHA-256 канонического определения, FIPS 180-4:
    https://csrc.nist.gov/publications/detail/fips/180/4/final
    Родитель — связь деятельности с деятельностью:
    https://www.w3.org/TR/prov-dm/#term-Communication
    """

    from dataclasses import replace

    from finance_analysis.domain.calculation import (
        REGISTRY,
        compile_definition,
        formula_id_of,
        seal,
    )

    if start < 0:
        return
    digests: dict[str, str | None] = {}

    def digest_for(name: str) -> str | None:
        return _digest_for(
            name,
            metric=metric,
            variant=variant,
            dscr_variant=dscr_variant,
            catalog=catalog,
            digests=digests,
            replace=replace,
            formula_id_of=formula_id_of,
            registry=REGISTRY,
            compile_definition=compile_definition,
        )

    changed: dict[str, str] = {}
    for index in range(start, len(evidences)):
        item = evidences[index]
        if item is None or item.definition_hash:
            continue
        if item.metric == "dscr" and metric != "dscr":
            continue
        digest = digest_for(item.metric)
        if not digest:
            continue
        nxt = seal(replace(item, definition_hash=digest))
        evidence_id = item.evidence_id
        next_id = nxt.evidence_id
        if evidence_id and next_id:
            changed[evidence_id] = next_id
        evidences[index] = nxt
    if not changed:
        return
    for index in range(start, len(evidences)):
        item = evidences[index]
        if item is None or not item.parent_evidence_ids:
            continue
        parents = tuple(
            changed.get(parent, parent) for parent in item.parent_evidence_ids
        )
        if parents == item.parent_evidence_ids:
            continue
        evidences[index] = seal(replace(item, parent_evidence_ids=parents))


def _apply_trace(evidences: list, trace, start: int, metric: str) -> None:
    """След ветви пишется в исходный список, только на улику этой метрики.

    Родитель с другим metric остаётся со своим идентификатором. Срез — новая
    коллекция, замена в ней теряется.
    """

    from dataclasses import replace

    from finance_analysis.domain.calculation import seal, trace_fields

    fields = trace_fields(trace)
    if not fields or start < 0:
        return
    for index in range(start, len(evidences)):
        item = evidences[index]
        if item is None or getattr(item, "metric", None) != metric:
            continue
        evidences[index] = seal(replace(item, **fields))


def _has_published_evidence(evidences: list, metric: str) -> bool:
    """Для коэффициентов отчётности диагностика отказа публикуется самостоятельно."""

    statuses = {"evidence_available"}
    if metric in STATEMENT_TRACE_METRICS:
        statuses.add("evidence_unavailable")
    return any(getattr(item, "evidence_status", None) in statuses for item in evidences)


def _llcr_ready(branch_traces) -> object | None:
    """Полная книга LLCR из разбора. В опубликованный список она не подменяет заглушку."""

    for item in branch_traces or []:
        if not isinstance(item, dict) or item.get("metric") != "llcr":
            continue
        evidence = item.get("evidence")
        if (
            evidence is not None
            and getattr(evidence, "metric", None) == "llcr"
            and evidence.evidence_status == "evidence_available"
        ):
            return evidence
    return None


def _unsupported(metric: str, sign_convention: str):
    from finance_analysis.domain.calculation import not_supported_evidence

    versions = [
        version
        for name, version, status in evidence_matrix()
        if name == metric and status == "evidence_not_supported"
    ]
    implementation = versions[0] if versions else f"{metric}@1"
    return not_supported_evidence(metric, implementation, sign_convention)


def full_metrics(body: dict) -> list[str]:
    """Нет ключа — DSCR. Пустой список и null проверяет `_check_metrics`."""

    metrics = body.get("metrics") if "metrics" in body else ["dscr"]
    return _check_metrics(metrics)


def _check_metrics(metrics) -> list[str]:
    if not isinstance(metrics, list) or not metrics:
        raise InvalidArgument(
            "нужен список metrics", extra={"supported": list(RATIO_METRICS)}
        )
    unknown = [item for item in metrics if item not in RATIO_METRICS]
    if unknown:
        raise InvalidArgument(
            "неизвестная метрика",
            extra={"supported": list(RATIO_METRICS), "metrics": unknown},
        )
    return list(metrics)


def impact_target(raw) -> dict:
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if "|" in text:
            return {"row_key": text}
        if "!" in text:
            return {"cell_id": text}
        return {"concept": text}
    if isinstance(raw, dict):
        keys = [name for name in ("cell_id", "row_key", "concept") if raw.get(name)]
        if len(keys) == 1:
            return {keys[0]: str(raw[keys[0]])}
    raise InvalidArgument("target: одно из cell_id, row_key, concept")


def origins(data: AuditInput, spec: dict) -> list[str]:
    row_key = spec.get("row_key")
    if spec.get("cell_id"):
        cell = str(spec["cell_id"])
        if cell not in data.facts_by_cell and cell not in data.link_cells:
            raise NotFound("ячейка не найдена", extra={"cell_id": cell})
        return [cell]
    if spec.get("concept"):
        primary = primaries(data.bindings).get(spec["concept"])
        if primary is None:
            raise NotFound("понятие не привязано", extra={"concept": spec["concept"]})
        row_key = primary["row_key"]
    cells: list[str] = []
    for fact in data.facts:
        fact_cell = fact.get("cell_id")
        if (
            fact.get("row_key") == row_key
            and isinstance(fact_cell, str)
            and fact_cell
            and fact_cell not in cells
        ):
            cells.append(fact_cell)
    if not cells:
        for cell, link in data.link_cells.items():
            if link.row_key == row_key and cell not in cells:
                cells.append(cell)
    if not cells:
        raise NotFound("строка не найдена", extra={"row_key": row_key})
    return cells[:TRACE_CELLS]


async def _dim_rows(books, job_id: str, pinned) -> list[dict]:
    try:
        return await books.dataset_rows(job_id, pinned, "dim_row")
    except (NotFound, StopIteration):
        return []


def _with_row_scale(facts: list[dict], rows: list[dict]) -> list[dict]:
    """Масштаб строки нужен коэффициенту: в факте его нет, он лежит в `dim_row`.

    Конкретная единица каталога копируется на факт тем же шагом. Масштаб из
    формулы здесь не подставляется: его наследует обход источников.
    """

    from finance_analysis.application.catalog import load_dimensions
    from finance_analysis.domain.calculation import stamp_facts

    return stamp_facts(facts, rows, load_dimensions().units)


def _trace_depth(raw, finding: dict) -> int:
    if raw in (None, ""):
        # Цикл обходится целиком: глубина не меньше числа его ячеек.
        members = (finding.get("params") or {}).get("members")
        return min(TRACE_DEPTH_MAX, max(TRACE_DEPTH, int(members or 0) + 1))
    try:
        depth = int(str(raw))
    except ValueError:
        raise InvalidArgument("depth должен быть целым числом") from None
    if depth < 1 or depth > TRACE_DEPTH_MAX:
        raise InvalidArgument(f"depth должен быть от 1 до {TRACE_DEPTH_MAX}")
    return depth


apply_rule_evidence = _apply_rule_evidence
apply_trace = _apply_trace
bind_definition_hash = _bind_definition_hash
check_metrics = _check_metrics
dim_rows = _dim_rows
has_published_evidence = _has_published_evidence
llcr_ready = _llcr_ready
trace_depth = _trace_depth
unsupported = _unsupported
with_row_scale = _with_row_scale
