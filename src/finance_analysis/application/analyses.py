"""Анализы книги фазы 1: аудит, история, находки (§3.2, §4.2, §6.1).

Результат пишется в `{build_key}/results/{analysis_id}/`: `findings.parquet`,
`run.parquet`, затем маркер `result.json` (`put_if_absent`, последним). После
маркера — запись индекса `_reports/{analysis_id}.json`: по нему строятся
история анализов и поиск последнего отчёта с находками без листинга папок сборок.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime

import anyio
from ulid import ULID

from finance_analysis.application import keys
from finance_analysis.application.explain import narrate, template_text
from finance_analysis.application.impact import impact_view
from finance_analysis.application.report import render_json, render_markdown
from finance_analysis.application.rule_engine import (
    execute_rules,
    load_rules,
    requirements,
    select_rules,
)
from finance_analysis.application.sheet_roles import load_sheet_roles
from finance_analysis.domain.audit import (
    AuditInput,
    Finding,
    Location,
    actuals_end_from_journal,
    promote_needs_findings,
)
from finance_analysis.domain.binding_resolution import declared_concept
from finance_analysis.domain.book import (
    FAS_VERSION,
    Actor,
    Head,
    ReportNotReady,
    sha256_bytes,
)
from finance_analysis.domain.book_cite import cite_type_book_rows
from finance_analysis.domain.covenant import (
    _AVERAGE_STOCK_METRICS,
    STATEMENT_TRACE_METRICS,
)
from finance_analysis.domain.cover_metrics import (
    BASES,
    DIRECTIONS,
    METRIC_INPUTS,
    ratio_cells,
)
from finance_analysis.domain.deadline import effective
from finance_analysis.domain.errors import (
    AlreadyExists,
    DependencyUnavailable,
    FasError,
    InvalidArgument,
    NoAudit,
    NotAcceptable,
    NotFound,
)
from finance_analysis.domain.execution_contract import MetricExecutionContext
from finance_analysis.domain.formula_origin import origin_view
from finance_analysis.domain.ids import build_key as check_build
from finance_analysis.domain.ids import fingerprint as check_fingerprint
from finance_analysis.domain.ids import ulid as check_ulid
from finance_analysis.domain.lbo_cite import cite_lbo_book_rows
from finance_analysis.domain.mapping import absent_in_journal
from finance_analysis.domain.metric_dispatch import (
    CalculationRequest,
    route_for,
    run_calculation,
)
from finance_analysis.domain.metrics import _primaries
from finance_analysis.domain.model_type import (
    applicability,
    applicable_metrics,
    confirmed_variants,
    decision_labels,
)
from finance_analysis.domain.semantic_input import plans_for
from finance_analysis.plugins.rules.coverage import (
    MISSING_TOTAL_ROW,
    PERIOD_GRAIN_MISMATCH,
)

ANALYSIS_TYPES = ("audit", "ratios", "impact", "full")
_INTERACTIVE = "fas:interactive"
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
RATIO_EXTRAS = ("variant", "direction", "basis", "window", "over", "inputs", "ebitda_sign")
# `scope` из §3.2: списки и одиночные значения.
SCOPE_LISTS = ("sheets", "row_keys", "markers", "concepts")
SCOPE_TEXT = ("axis_id", "period_from", "period_to")
COUNTER_RULES_INPUT = "counters"
TRACE_CELLS = 4
TRACE_DEPTH = 8
TRACE_DEPTH_MAX = 32


def _dscr_variant(catalog, verdict, profile: dict | None = None) -> str | None:
    named = (profile or {}).get("dscr_variant")
    if isinstance(named, str) and named:
        return named
    return confirmed_variants(catalog, verdict).get("dscr")


def _profile_dscr(profile: dict | None):
    from finance_analysis.domain.covenant import profile_dscr_expression

    return profile_dscr_expression(profile)


def _coverage_definitions(
    metrics,
    expressions,
    *,
    dscr_variant,
    variant_of,
    profile,
    profile_ref,
    concepts: frozenset[str] = frozenset(),
    money: frozenset[str] = frozenset(),
    warnings: list | None = None,
    catalog: dict | None = None,
    variants: frozenset[str] | None = None,
    semantic_model_version: str | None = None,
):
    """Определения только для базовых DSCR, DSCR pf, ICR и ICR EBIT.

    Профиль проходит тот же ``profile_formula``, что и ``resolve_covenant``.
    Ошибка оставляет каталог. Пустая версия профиля не заменяется именем ``profile``.
    Имя варианта сверяется со списком каталога. Состав, который этот исполнитель
    не считает, не становится определением.
    """

    from finance_analysis.domain.covenant import profile_formula
    from finance_analysis.domain.execution_contract import (
        CatalogMetricRecord,
        ProfileDscrRecord,
        compile_definition,
    )
    from finance_analysis.domain.metrics import coverage_expression_supported

    found = {}
    profile_for_dscr = None
    raw = profile.get("dscr_definition") if isinstance(profile, dict) else None
    if isinstance(raw, dict):
        expression, window, basis, problem = profile_formula(
            raw, concepts=concepts, money=money, variants=variants
        )
        if problem and warnings is not None and "dscr" in metrics and dscr_variant in {None, "pf"}:
            warnings.append({"code": "dscr_definition_invalid", "params": {"reason": problem}})
        elif (
            expression is not None
            and dscr_variant in {None, "pf"}
            and not coverage_expression_supported(expression)
            and warnings is not None
            and "dscr" in metrics
        ):
            warnings.append(
                {
                    "code": "dscr_definition_invalid",
                    "params": {
                        "reason": "dscr_definition: исполнитель считает одно слагаемое на сторону, без вычитания"
                    },
                }
            )
        elif expression is not None and dscr_variant in {None, "pf"} and coverage_expression_supported(expression):
            profile_for_dscr = ProfileDscrRecord(
                expression=expression,
                profile_ref=profile_ref if isinstance(profile_ref, str) and profile_ref else None,
                window=window,
                basis_ref=basis,
            )
    for metric in metrics:
        variant = dscr_variant if metric == "dscr" else (variant_of or {}).get(metric)
        if metric == "dscr":
            if variant not in {None, "pf"}:
                continue
        elif metric == "icr":
            if variant is not None:
                continue
        elif metric != "icr_ebit" or variant is not None:
            continue
        key = f"{metric}.{variant}" if variant else metric
        expression = (expressions or {}).get(key)
        record = None if catalog is None else catalog.get(key)
        if record is None:
            if expression is None:
                continue
            record = CatalogMetricRecord(
                metric_id=metric,
                expression=expression,
                executor_key="coverage",
                executor_id="calculate_coverage",
                executor_version="calculate_coverage@1",
                variant=variant,
            )
        elif expression is None:
            continue
        found[metric] = compile_definition(
            record,
            catalog,
            profile=profile_for_dscr if metric == "dscr" else None,
            semantic_model_version=semantic_model_version,
        )
    return found, None if profile_for_dscr is None else profile_for_dscr.expression


def _coverage_catalog(model_types, financial) -> dict:
    """Записи каталога целиком: формула, версия, окно и база. Исполнитель покрытия свой."""

    from finance_analysis.application.model_types import load_coverage_document
    from finance_analysis.domain.execution_contract import CatalogMetricRecord

    document = load_coverage_document().get("metrics") or {}
    indicators = getattr(financial, "indicators", None) or {}
    found = {}
    for key, expression in (model_types.metric_expressions or {}).items():
        metric_id, _, variant_name = key.partition(".")
        variant = variant_name or None
        body = document.get(metric_id) or {}
        if variant:
            variants = body.get("variants") if isinstance(body, dict) else None
            body = variants.get(variant) if isinstance(variants, dict) else None
            body = body or {}
        formula_id = body.get("formula_id") if isinstance(body.get("formula_id"), str) else None
        version = body.get("definition_version") if isinstance(body.get("definition_version"), str) else None
        indicator = indicators.get(metric_id)
        window = None
        if indicator is not None:
            if variant and variant in indicator.variants:
                window = indicator.variants[variant].window
            elif variant is None:
                window = indicator.window
        found[key] = CatalogMetricRecord(
            metric_id=metric_id,
            expression=expression,
            executor_key="coverage",
            executor_id="calculate_coverage",
            executor_version="calculate_coverage@1",
            variant=variant,
            formula_id=formula_id,
            definition_version=version,
            window=window,
        )
    return found


_COMPOSED_METRICS = frozenset(
    {
        "net_debt_ebitda",
        "escrow_coverage",
        "total_debt_ebitda",
        "debt_off_balance_ebitda",
    }
) | _AVERAGE_STOCK_METRICS | STATEMENT_TRACE_METRICS


def _composed_definitions(
    model_types,
    financial,
    outflows: frozenset[str] | None = None,
    semantic_model_version: str | None = None,
) -> dict:
    """Составные формулы каталога. Версия определения не выдумывается, исполнитель свой.

    ``outflows`` — понятия с ``expected_sign: outflow``. Нормализация кладёт их
    плюс-термы на определение. Имя метрики знак не выбирает.
    """

    from finance_analysis.application.model_types import load_coverage_document
    from finance_analysis.domain.execution_contract import (
        CatalogMetricRecord,
        compile_definition,
    )

    document = load_coverage_document().get("metrics") or {}
    indicators = getattr(financial, "indicators", None) or {}
    expressions = getattr(model_types, "metric_expressions", None) or {}
    composed = getattr(model_types, "composed", None) or {}
    found = {}
    for metric in _COMPOSED_METRICS:
        expression = expressions.get(metric)
        if expression is None or metric not in composed:
            continue
        body = document.get(metric) or {}
        formula_id = body.get("formula_id") if isinstance(body.get("formula_id"), str) else None
        version = body.get("definition_version") if isinstance(body.get("definition_version"), str) else None
        indicator = indicators.get(metric)
        window = indicator.window if indicator is not None and indicator.window else composed[metric].window
        found[metric] = compile_definition(
            CatalogMetricRecord(
                metric_id=metric,
                expression=expression,
                executor_key="composed",
                executor_id="composed_ratio",
                executor_version="composed_ratio@1",
                formula_id=formula_id,
                definition_version=version,
                window=window,
            ),
            outflows=outflows,
            semantic_model_version=semantic_model_version,
        )
    return found


def _attach_book_rows(envelope: dict, got: dict) -> None:
    """Кладёт цитаты строк книги в результат, только когда список не пуст.

    Пустой список у другого типа и у нерешённого типа ключ не добавляет:
    набор полей этих книг остаётся прежним.
    """

    rows = got.get("book_rows") or []
    if rows:
        envelope["result_data"]["book_rows"] = rows


def _identity_variant_absent(result: dict) -> bool:
    warnings = result.get("warnings") or []
    return (
        result.get("status") == "not_computed"
        and len(warnings) == 1
        and warnings[0].get("code") == "fcf_identity_variant_absent"
    )


def _absent_params(metric: str, result: dict) -> dict:
    """Параметры пропуска необязательной метрики.

    Для DSCR в параметры входят конкретные недостающие понятия и фраза,
    которая их называет. Остальные метрики по-прежнему называют только себя.
    """

    params: dict = {"metric": metric}
    if metric != "dscr":
        return params
    names = [str(name) for name in result.get("missing_inputs") or [] if name]
    if not names:
        names = [str(item["subject"]) for item in result.get("needs_input") or [] if item.get("subject")]
    if not names:
        return params
    params["inputs"] = names
    params["message"] = f"Для расчёта DSCR не хватает понятий: {', '.join(names)}."
    return params


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock(value, fallback: datetime) -> str:
    if isinstance(value, datetime):
        return _stamp(value)
    if isinstance(value, str) and value:
        return value
    return _stamp(fallback)


def _dumps(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, default=str).encode()


def _decimal_text(value) -> str | None:
    if value is None:
        return None
    text = format(value, "f") if hasattr(value, "as_tuple") else str(value)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _pinned(target) -> Head:
    derive = target.head.derive_key if target.build == target.head.build_key else target.derived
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

        return self.head.derive_key if self.build == self.head.build_key else self.derived

    @property
    def semantic_model(self) -> str | None:
        """SMV прогона: live, иначе pin книги."""

        return self.analysis_semantic_model or (self.head.versions or {}).get("semantic_model")

    def versions_with_smv(self, **extra) -> dict:
        """versions ответа: live SMV прогона + исторический pin книги."""

        book_smv = (self.head.versions or {}).get("semantic_model")
        return {
            **(self.head.versions or {}),
            **extra,
            "semantic_model": self.semantic_model,
            "book_semantic_model": book_smv,
        }


def _scope(body: dict) -> dict:
    raw = body.get("scope") or {}
    if not isinstance(raw, dict):
        raise InvalidArgument("scope должен быть объектом")
    unknown = sorted(set(raw) - set(SCOPE_LISTS) - set(SCOPE_TEXT))
    if unknown:
        raise InvalidArgument("неизвестные поля scope", extra={"fields": unknown, "supported": [*SCOPE_LISTS, *SCOPE_TEXT]})
    scope: dict = {}
    for key in SCOPE_LISTS:
        value = raw.get(key)
        if value in (None, []):
            continue
        if not (isinstance(value, list) and all(isinstance(item, str) for item in value)):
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


def _in_scope(finding: Finding, scope: dict, data: AuditInput, bound: set[str]) -> bool:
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
    return any(_location_in_scope(item, scope, data, periods, bound) for item in located)


def _location_in_scope(location: Location, scope: dict, data: AuditInput, periods: _Periods, bound: set[str]) -> bool:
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
        if not {period.get("period_marker"), period.get("marker_class")} & scope["markers"]:
            return False
    return True


def _citation(data: AuditInput, location: Location) -> dict | None:
    fact = data.facts_by_cell.get(location.cell_id or "")
    if fact is None:
        return None
    sheet, cell = fact["cell_id"].split("!", 1)
    row = data.rows_by_key.get(fact["row_key"]) or {}
    return {
        "cell_id": fact["cell_id"],
        "sheet": sheet,
        "cell": cell,
        "row_key": fact["row_key"],
        "axis_id": fact["axis_id"],
        "period_id": fact["period_id"],
        "label": row.get("label"),
        "value": _decimal_text(fact.get("value_dec")),
        "value_status": fact.get("value_status"),
        "normalized_value": _decimal_text(fact.get("normalized_value")),
        "scale_factor": fact.get("scale_factor"),
        "binding_key": row.get("binding_key"),
    }


def _fact_citation(fact: dict, row: dict) -> dict:
    """Цитата ячейки коэффициента: тот же конверт, что `_citation`, подпись — из привязки строки."""

    sheet, cell = fact["cell_id"].split("!", 1)
    return {
        "cell_id": fact["cell_id"],
        "sheet": sheet,
        "cell": cell,
        "row_key": fact["row_key"],
        "axis_id": fact["axis_id"],
        "period_id": fact["period_id"],
        "label": row.get("label"),
        "value": _decimal_text(fact.get("value_dec")),
        "value_status": fact.get("value_status"),
        "normalized_value": _decimal_text(fact.get("normalized_value")),
        "scale_factor": fact.get("scale_factor"),
        "binding_key": row.get("binding_key"),
    }


def _stamp_actuals(cited: dict, params: dict) -> dict:
    """Цитата сверки называет, откуда взята граница факта."""

    source = params.get("actuals_source")
    if not source:
        return cited
    stamped = {**cited, "actuals_source": source}
    end = params.get("actuals_end")
    if isinstance(end, str) and end:
        stamped["actuals_end"] = end
    traced = params.get("traced_cells")
    if traced:
        stamped["traced_cells"] = list(traced)
    return stamped


def _finding_citations(data: AuditInput, locations: list[Location], params: dict) -> list[dict]:
    seen: set[str] = set()
    out = []
    for location in locations:
        if not location.cell_id or location.cell_id in seen:
            continue
        cited = _citation(data, location)
        if cited is None:
            continue
        seen.add(location.cell_id)
        out.append(_stamp_actuals(cited, params))
    if not params.get("actuals_source"):
        return out
    for cell in params.get("cells") or []:
        if not isinstance(cell, str) or cell in seen:
            continue
        cited = _citation(data, Location(cell, None, None, None))
        if cited is None:
            continue
        seen.add(cell)
        out.append(_stamp_actuals(cited, params))
    return out


def _citations(data: AuditInput, findings: list[Finding]) -> list[dict]:
    seen: set[str] = set()
    out = []
    for finding in findings:
        for cited in _finding_citations(data, list(finding.locations), finding.params):
            if cited["cell_id"] in seen:
                continue
            seen.add(cited["cell_id"])
            out.append(cited)
    return out


def _finding_row(job_id: str, build: str, state_seq: int, analysis_id: str, finding: Finding) -> dict:
    first = finding.locations[0] if finding.locations else Location(None, None, None, None)
    return {
        "analysis_id": analysis_id,
        "model_id": job_id,
        "build_key": build,
        "state_seq": state_seq,
        "code": finding.code,
        "rule_version": finding.version,
        "error_class": finding.error_class,
        "severity": finding.severity,
        "fingerprint": finding.fingerprint,
        "binding_key": finding.binding_key,
        "row_key": first.row_key,
        "axis_id": first.axis_id,
        "period_id": first.period_id,
        "cell_id": first.cell_id,
        "params_json": json.dumps(finding.params, ensure_ascii=False, sort_keys=True, default=str),
        "basis_json": json.dumps(list(finding.basis), ensure_ascii=False),
        "locations_json": json.dumps([item.as_dict() for item in finding.locations], ensure_ascii=False),
        "truncated": finding.truncated,
        "finding_kind": finding.finding_kind,
    }


def _page(items: list[dict], *, key: str, page_size: int, page_token: str | None) -> tuple[list[dict], str | None]:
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


class _AttachedFindings(list):
    """Находки метрик и отдельная полнота публикации их доказательств."""

    def __init__(self, findings, publications) -> None:
        super().__init__(findings)
        self.publications = list(publications)


def _execution_id(source: str, metric: str, index: int) -> str:
    if source.startswith("rule:"):
        return f"{source}:{metric}-{index}"
    return f"{metric}-{index}"


def _branch_trace(trace: dict) -> str:
    """Полный след ветви есть только у узла, который сам её выбрал.

    Родитель хранит формулу и результаты периодов. Его ``branch_id`` не
    достраивается: иначе цепь выглядит как полный прогон каждого узла.
    Связь родителя — https://www.w3.org/TR/prov-dm/#term-Communication
    """

    if trace.get("branch_id") and trace.get("actual_inputs"):
        return "complete"
    return "incomplete"


def _trace_item(execution_id: str, trace: dict) -> dict:
    return {
        "execution_id": execution_id,
        "evidence_id": trace.get("evidence_id"),
        "metric": trace.get("metric"),
        "branch_trace": _branch_trace(trace),
    }


def _publication(analysis_id: str, source: str, execution_id: str, metric: str, *, status: str, complete: bool) -> dict:
    return {
        "analysis_id": analysis_id,
        "code": source.removeprefix("rule:") if source.startswith("rule:") else None,
        "source": source,
        "execution_id": execution_id,
        "metric": metric,
        "evidence_complete": complete,
        "status": status,
    }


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
        complete = all(item["status"] == "published" and item["evidence_complete"] for item in items)
        worst = max(items, key=lambda item: _EVIDENCE_RANK[item["status"]])
        finding["evidence_complete"] = complete
        finding["evidence_status"] = "published" if complete else worst["status"]


def _index_counts(marker: dict) -> tuple[int, list]:
    if marker.get("analysis_type") == "audit":
        result = marker.get("result") or {}
        findings = (result.get("result_data") or {}).get("findings") or []
        rules = ((result.get("versions") or {}).get("rules")) or []
        return len(findings), sorted(rules)
    return 0, []


def findings_complete(body: dict) -> bool:
    """Полный `full`: после нормализации нет `rules` и scope ничего не режет.

    `target` и набор `metrics` полноту находок не снимают. `rules: []` остаётся
    списком и полным прогоном не считается.
    """

    prepared = _prepare_analysis_body(body)
    return prepared.get("rules") is None and _scope(prepared) == {}


def findings_request(body: dict) -> dict:
    """Снимок запроса: `rules: null` — ключа не было, scope ещё списки, не множества."""

    prepared = _prepare_analysis_body(body)
    return {"rules": prepared.get("rules"), "scope": _requested_scope(prepared)}


def _requested_scope(body: dict) -> dict:
    """Scope после нормализации, но списки остаются списками.

    Пустой список и пустая строка находки не режут, поэтому в снимке их нет.
    Нет ключа и пустой объект — оба `{}`.
    """

    raw = body.get("scope") or {}
    if not isinstance(raw, dict):
        return {}
    scope: dict = {}
    for key in SCOPE_LISTS:
        value = raw.get(key)
        if isinstance(value, list) and value:
            scope[key] = list(value)
    for key in SCOPE_TEXT:
        value = raw.get(key)
        if isinstance(value, str) and value:
            scope[key] = value
    return scope


def restoration_from_operation(operation: dict, marker: dict) -> dict | None:
    """Поля полного `full`, если операция подтверждает тело без режущих правил и scope.

    Нет тела, чужой анализ или частичный запрос — `None`, не объект с `false`:
    его нельзя отличить от прогона, который ещё не оценивали.
    """

    if operation.get("status") != "succeeded" or marker.get("status") != "succeeded":
        return None
    if marker.get("analysis_type") != "full":
        return None
    payload = operation.get("payload")
    stage = payload.get("stage_args") if isinstance(payload, dict) else None
    if not isinstance(stage, dict) or "body" not in stage:
        return None
    body = stage.get("body")
    if not isinstance(body, dict) or stage.get("analysis_id") != marker.get("analysis_id"):
        return None
    if stage.get("build_key") != marker.get("build_key") or stage.get("state_seq") != marker.get("state_seq"):
        return None
    if not isinstance(stage.get("job_id"), str) or not stage["job_id"]:
        return None
    if not findings_complete(body):
        return None
    return {"findings_complete": True, "findings_request": findings_request(body)}


async def restore_findings_source(store, job_id: str, analysis_id: str, operation: dict) -> dict | None:
    """Дописывает признак в уже лежащие маркер и индекс. Сам из запроса не вызывается.

    Читает оба объекта. Чужой `job_id`, сборка или `state_seq` ничего не меняют.
    В индексе меняется только `findings_complete`: actor, даты, `revoked` и счёт
    остаются. Повтор пишет те же байты.
    """

    index_key = keys.report_index_key(job_id, analysis_id)
    try:
        index = json.loads(await store.get(index_key))
    except NotFound:
        return None
    if not isinstance(index, dict) or index.get("analysis_id") != analysis_id:
        return None
    build = index.get("build_key")
    if not isinstance(build, str):
        return None
    payload = operation.get("payload") if isinstance(operation, dict) else None
    stage = payload.get("stage_args") if isinstance(payload, dict) else None
    if not isinstance(stage, dict) or stage.get("job_id") != job_id:
        return None
    marker_key = keys.result_key(job_id, build, analysis_id, "result.json")
    try:
        marker = json.loads(await store.get(marker_key))
    except NotFound:
        return None
    if not isinstance(marker, dict) or marker.get("analysis_id") != analysis_id:
        return None
    if marker.get("build_key") != build or marker.get("state_seq") != index.get("state_seq"):
        return None
    patch = restoration_from_operation(operation, marker)
    if patch is None:
        return None
    updated_marker = {**marker, **patch}
    updated_index = {**index, "findings_complete": patch["findings_complete"]}
    await store.put(marker_key, _dumps(updated_marker))
    await store.put(index_key, _dumps(updated_index))
    return updated_index


def _is_findings_source(report: dict) -> bool:
    """Succeeded audit, либо succeeded full с `findings_complete`. Индекс уже новее сверху."""

    if report.get("status") != "succeeded":
        return False
    if report.get("analysis_type") == "audit":
        return True
    return report.get("analysis_type") == "full" and report.get("findings_complete") is True


def _saved_derive_key(record: dict) -> str | None:
    return record.get("derive_key") or ((record.get("result") or {}).get("versions") or {}).get("derive_key")


def _same_build_state(record: dict, build: str, state_seq: int) -> bool:
    return record.get("build_key") == build and record.get("state_seq") == state_seq


def _report_index(marker: dict, actor: Actor, *, finding_count: int, rules: list) -> dict:
    index = {
        "analysis_id": marker["analysis_id"],
        "analysis_type": marker["analysis_type"],
        "status": marker["status"],
        "build_key": marker["build_key"],
        "state_seq": marker["state_seq"],
        "derive_key": marker["derive_key"],
        "issued_at": marker["finished_at_utc"],
        "created_at_utc": marker["created_at_utc"],
        "finding_count": finding_count,
        "rules": rules,
        "actor": {"user_id": actor.user_id, "client_id": actor.client_id},
        "revoked": False,
    }
    if "findings_complete" in marker:
        index["findings_complete"] = marker["findings_complete"]
    return index


def _error_from_operation(error: dict) -> FasError:
    """Поднимает ту же ошибку, что воркер записал в операцию."""

    detail = str(error.get("detail") or error.get("title") or "операция не выполнена")
    exc = FasError(detail)
    exc.code = str(error.get("code") or "failed")
    exc.status = int(error.get("status") or 500)
    exc.title = str(error.get("title") or "Ошибка операции")
    exc.retryable = bool(error.get("retryable"))
    skip = {"type", "title", "status", "detail", "code", "retryable"}
    exc.extra = {key: value for key, value in error.items() if key not in skip}
    return exc


class Analyses:
    """Сценарии `…/analyses` и `…/findings`. Чтение книги — через `FasService`."""

    def __init__(self, service) -> None:
        self.service = service
        self.rules = load_rules()

    @property
    def store(self):
        return self.service.store

    def capabilities(self) -> list[dict]:
        return [rule.describe() for rule in self.rules.values()]

    async def _target(self, job_id: str, actor: Actor, build_key: str | None, *, wait_sec: float):
        from finance_analysis.application.service import Accepted, Freshness

        svc = self.service
        ensured = await svc.ensure(job_id, actor, wait_sec=min(wait_sec, svc.settings.load_sync_sec))
        if isinstance(ensured, Accepted):
            return ensured
        fresh = isinstance(ensured, Freshness)
        head = ensured.head if isinstance(ensured, Freshness) else ensured
        if head is None:
            raise NotFound("книга не загружена")
        build = head.build_key if build_key in (None, "") else check_build(str(build_key))
        try:
            manifest = await svc._manifest(job_id, build)
        except NotFound:
            raise NotFound("сборка не найдена") from None
        derived = None
        if build != head.build_key:
            derived = await self._derived_at(job_id, build, head.state_seq)
            if derived is None and head.derive_key:
                derived = await svc.derive_for_build(job_id, head, build)
        # Анализ пинит live SMV (актуальные metrics/rules + glossary книги).
        # Pin книги в head.versions.semantic_model не перезаписывается.
        live_smv = await svc.ensure_semantic_model((head.versions or {}).get("glossary"))
        return Target(
            head=head,
            build=build,
            manifest=manifest,
            fresh=fresh,
            derived=derived,
            analysis_semantic_model=live_smv,
        )

    async def _target_pinned(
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
            manifest = await self.service._manifest(job_id, build)
        except NotFound:
            raise NotFound("сборка не найдена") from None
        try:
            await self.service._done(job_id, build, str(derive_key))
        except NotFound:
            raise NotFound("производное состояние сборки не найдено") from None
        live, _token = await self.service._read_head(job_id)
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

    async def _input(self, job_id: str, target: Target, needed: frozenset[str]) -> AuditInput:
        files = target.manifest.get("files") or {}

        async def rows(dataset: str) -> list[dict]:
            rel = next((item for item in files if str(item).endswith(f"/{dataset}.parquet")), None)
            if rel is None:
                return []
            raw = await self.store.get(f"books/{job_id}/{target.build}/{rel}")
            return await self.service.parquet.read(raw)

        dim_rows = await rows("dim_row")
        for row in dim_rows:
            raw = row.get("formula_exceptions_json")
            row["formula_exceptions"] = json.loads(raw) if raw else []
        periods = await rows("dim_period")
        bindings: list[dict] = []
        row_semantics: list[dict] = []
        try:
            pinned = _pinned(target)
            bindings = await self.service._dataset_rows(job_id, pinned, "bindings")
            semantics = await self.service._dataset_rows(job_id, pinned, "period_semantics")
            if "semantics" in needed:
                row_semantics = await self.service._dataset_rows(job_id, pinned, "row_semantics")
        except (NotFound, StopIteration):
            semantics = []
        phases = {(row["axis_id"], row["period_id"]): row.get("phase") for row in semantics if row.get("phase")}
        for period in periods:
            phase = phases.get((period["axis_id"], period["period_id"]))
            if phase:
                period["phase"] = phase
        verdict = await self.service.resolve_model_type(job_id, target.head)
        live = applicable_metrics(self.service.model_types, decision_labels(verdict), RATIO_METRICS)
        from finance_analysis.application.catalog import load_dimensions

        catalog = load_dimensions()
        pricing, billing = await self.service.glossary.concept_price_facts(target.head.versions.get("glossary"))
        profile = await self._profile(target.head)
        link_file = next((item for item in files if str(item).endswith("/graph_links.parquet")), None)
        links_loaded = "links" in needed and link_file is not None
        return AuditInput(
            rows=dim_rows,
            periods=periods,
            facts=await rows("fact_observation"),
            links=await rows("graph_links") if links_loaded else [],
            graph_links_available=links_loaded,
            counters=dict(target.manifest.get("builder_counters") or {}),
            bindings=bindings,
            semantics=row_semantics,
            composed_of=await self.service.glossary.composed_of(target.head.versions.get("glossary")),
            concept_dimensions=await self.service.glossary.concept_dimensions(target.head.versions.get("glossary")),
            dimension_exponents={name: dict(powers) for name, powers in catalog.exponents.items()},
            unit_dimensions=dict(catalog.units),
            concept_pricing=pricing,
            concept_billing=billing,
            dimension_pricing=dict(catalog.pricing_basis),
            unit_currency=dict(catalog.unit_currency),
            unit_billing=dict(catalog.unit_billing_period),
            profile=profile,
            absent=await self._absent(job_id, target),
            applicable_metrics=live,
            dscr_variant=_dscr_variant(self.service.model_types, verdict, profile),
            statement_sheets=frozenset(load_sheet_roles().statement),
            actuals_end=await self._actuals_end(job_id, target),
            glossary=(
                await self.service._package_for(target.head.versions.get("glossary"))
                if "glossary" in needed else None
            ),
        )

    async def _actuals_end(self, job_id: str, target: Target) -> str | None:
        """Граница факта из журнала на закреплённом `state_seq`."""

        events = await self.service.guard.read_all(job_id)
        return actuals_end_from_journal(events, target.head.state_seq)

    async def _absent(self, job_id: str, target: Target) -> frozenset[str]:
        """`concept.absent` журнала на закреплённом `state_seq` (ключ — книга и понятие, §5.10.5)."""

        events = await self.service.guard.read_all(job_id)
        return absent_in_journal([event for event in events if int(event["seq"]) <= target.head.state_seq])

    async def _profile(self, head: Head) -> dict:
        """Тело профиля книги: знак, маркер, варианты ADSCR и LLCR (§5.7)."""

        profile = head.versions.get("profile") or ""
        profile_id = profile.split("@", 1)[0] if "@" in profile else None
        return (await self.service.glossary.profile_body(profile_id) if profile_id else None) or {}

    async def _annotate(self, envelope: dict) -> None:
        """Текст сводки и находок пишется в результат один раз. GET его не пересчитывает."""

        summary = envelope.get("summary") or {}
        findings = (envelope.get("result_data") or {}).get("findings") or []
        items = [
            {
                "id": "summary",
                "code": summary.get("code") or "analysis",
                "params": summary.get("params") or {},
                "title": None,
            }
        ]
        for item in findings:
            items.append(
                {
                    "id": item.get("fingerprint") or item.get("code"),
                    "code": item.get("code") or "",
                    "params": item.get("params") or {},
                    "title": item.get("code"),
                }
            )
        texts = await narrate(getattr(self.service.models, "llm", None), items, effective(self.service.settings.llm_timeout_sec * 1000))
        summary["text"] = texts.get("summary")
        envelope["summary"] = summary
        for item in findings:
            item["explanation"] = texts.get(item.get("fingerprint") or item.get("code"))

    async def report(self, job_id: str, analysis_id: str, fmt: str) -> tuple[bytes, str]:
        result = await self.result(job_id, analysis_id)
        if fmt == "md":
            return render_markdown(result).encode(), "text/markdown; charset=utf-8"
        if fmt == "json":
            return render_json(result), "application/json"
        raise NotAcceptable("формат json или md", extra={"formats": ["json", "md"]})

    async def run(self, job_id: str, body: dict, actor: Actor, *, wait_sec: float, queue: str | None = None):
        from finance_analysis.application.service import Accepted

        if "include" in body and body["include"] is not None:
            raise InvalidArgument("поле include не принимается")
        if "include" in body:
            body = {key: value for key, value in body.items() if key != "include"}
        body = _prepare_analysis_body(body)
        kind = body.get("type")
        render = body.get("render")
        if render not in (None, "json", "md"):
            raise NotAcceptable("render: json или md", extra={"formats": ["json", "md"]})
        if kind == "ratios":
            return await self._ratios(job_id, body, actor, wait_sec=wait_sec, queue=queue)
        if kind == "impact":
            return await self._impact(job_id, body, actor, wait_sec=wait_sec, queue=queue)
        if kind == "full":
            return await self._full(job_id, body, actor, wait_sec=wait_sec, queue=queue)
        if kind != "audit":
            raise InvalidArgument("type должен быть audit", extra={"supported": list(ANALYSIS_TYPES)})
        select_rules(self.rules, body.get("rules"))
        _scope(body)
        target = await self._target(job_id, actor, body.get("build_key"), wait_sec=wait_sec)
        if isinstance(target, Accepted):
            return target
        analysis_id = str(ULID())
        return await self._enqueue_and_maybe_wait(
            job_id, body, actor, target, analysis_id, kind="audit", wait_sec=wait_sec, queue=queue, wide=False
        )

    async def _impact(self, job_id: str, body: dict, actor: Actor, *, wait_sec: float, queue: str | None = None):
        from finance_analysis.application.service import Accepted

        _impact_target(body.get("target"))
        target = await self._target(job_id, actor, body.get("build_key"), wait_sec=wait_sec)
        if isinstance(target, Accepted):
            return target
        analysis_id = str(ULID())
        wide = await self._wider_than_sync(job_id, target)
        return await self._enqueue_and_maybe_wait(
            job_id, body, actor, target, analysis_id, kind="impact", wait_sec=wait_sec, queue=queue, wide=wide
        )

    async def _full(self, job_id: str, body: dict, actor: Actor, *, wait_sec: float, queue: str | None = None):
        """Всегда 202. Ставит полный отчёт в очередь Taskiq (`fas:interactive`)."""

        from finance_analysis.application.service import Accepted

        if body.get("target"):
            _impact_target(body.get("target"))
        metrics = _full_metrics(body)
        target = await self._target(job_id, actor, body.get("build_key"), wait_sec=wait_sec)
        if isinstance(target, Accepted):
            return target
        if not queue:
            raise InvalidArgument("очередь для type=full не задана")
        analysis_id = str(ULID())
        return await self.service.begin_analysis_full(
            job_id,
            analysis_id,
            list(metrics),
            body,
            actor=actor,
            queue=queue,
            build_key=target.build,
            state_seq=target.head.state_seq,
            derive_key=target.derive_key,
            analysis_semantic_model=target.analysis_semantic_model,
        )

    async def _ratios(self, job_id: str, body: dict, actor: Actor, *, wait_sec: float, queue: str | None = None):
        from finance_analysis.application.service import Accepted

        metrics = _check_metrics(body.get("metrics"))
        target = await self._target(job_id, actor, body.get("build_key"), wait_sec=wait_sec)
        if isinstance(target, Accepted):
            return target
        analysis_id = str(ULID())
        wide = await self._wider_than_sync(job_id, target)
        return await self._enqueue_and_maybe_wait(
            job_id,
            body,
            actor,
            target,
            analysis_id,
            kind="ratios",
            wait_sec=wait_sec,
            queue=queue,
            wide=wide,
            metrics=list(metrics),
        )

    async def _wider_than_sync(self, job_id: str, target: Target) -> bool:
        try:
            periods = await self.service._dataset_rows(job_id, target.head, "dim_period")
        except (NotFound, StopIteration):
            return False
        return len(periods) > self.service.settings.sync_max_periods

    async def _enqueue_and_maybe_wait(
        self,
        job_id: str,
        body: dict,
        actor: Actor,
        target: Target,
        analysis_id: str,
        *,
        kind: str,
        wait_sec: float,
        queue: str | None,
        wide: bool,
        metrics: list[str] | None = None,
    ):
        """Ставит задачу в брокер и только потом ждёт бюджет. До kick ответа нет."""

        accepted = await self.service.begin_analysis_stage(
            kind,
            job_id,
            analysis_id,
            body,
            actor=actor,
            queue=queue or _INTERACTIVE,
            build_key=target.build,
            state_seq=target.head.state_seq,
            derive_key=target.derive_key,
            analysis_semantic_model=target.analysis_semantic_model,
            metrics=metrics,
        )
        if body.get("async") is True or wide:
            return accepted
        budget = max(0.1, min(wait_sec, self.service.settings.sync_deadline_ms / 1000) * 0.8)
        done = await self.service.wait_op(accepted.operation["id"], int(budget * 1000))
        if done["status"] == "succeeded":
            return await self.result(job_id, analysis_id)
        if done["status"] == "failed":
            raise _error_from_operation(done.get("error") or {})
        return accepted

    async def compute_metrics(self, job_id: str, target: Target, metrics: list[str]) -> dict:
        """Строки метрик на закреплённой сборке и состоянии; общий код `ratios` и `:compare`."""

        svc = self.service
        pinned = _pinned(target)
        bindings = await svc._dataset_rows(job_id, pinned, "bindings")
        facts = await svc._dataset_rows(job_id, pinned, "fact_observation")
        periods = await svc._dataset_rows(job_id, pinned, "dim_period")
        dim_rows = await _dim_rows(svc, job_id, pinned)
        facts = _with_row_scale(facts, dim_rows)
        try:
            semantics = await svc._dataset_rows(job_id, pinned, "period_semantics")
        except (NotFound, StopIteration):
            semantics = []
        try:
            links = await svc._dataset_rows(job_id, pinned, "graph_links")
        except (NotFound, StopIteration):
            links = []
        phase_of = {(row["axis_id"], row["period_id"]): row.get("phase") for row in semantics}
        explicit = any(phase_of.values())
        body = await self._profile(target.head)
        direction = body.get("adscr_direction") or "lookback"
        basis = body.get("llcr_basis") or "period_end"
        if direction not in DIRECTIONS or basis not in BASES:
            raise InvalidArgument(
                "профиль: adscr_direction или llcr_basis вне списка",
                extra={"directions": list(DIRECTIONS), "bases": list(BASES)},
            )
        common = {
            "facts": facts,
            "bindings": bindings,
            "periods": periods,
            "period_phase": phase_of,
            "explicit_phases": explicit,
            "sign_convention": body.get("sign_convention") or "outflow_negative",
            "marker_class": body.get("marker_class"),
            "absent": await self._absent(job_id, target),
        }
        statement_sheets = frozenset(load_sheet_roles().statement)
        verdict = await svc.resolve_model_type(job_id, target.head)
        labels = decision_labels(verdict)
        computed = []
        needs = []
        warnings = []
        uses = []
        evidences: list = []
        branch_traces: list[dict] = []
        money = frozenset(name for name, item in svc.catalog.concepts.items() if item.unit == "money")
        aggregations = {
            name: item.effective_aggregation for name, item in svc.catalog.concepts.items()
        }
        outflows = frozenset(
            name for name, item in svc.catalog.concepts.items() if item.expected_sign == "outflow"
        )
        profile_ref = target.head.versions.get("profile")
        variant_of = confirmed_variants(svc.model_types, verdict)
        dscr_variant = _dscr_variant(svc.model_types, verdict, body)
        from finance_analysis.domain.covenant import _variant_ids

        coverage_catalog = _coverage_catalog(svc.model_types, getattr(svc, "financial_catalog", None))
        definitions, profile_expression = _coverage_definitions(
            metrics,
            svc.model_types.metric_expressions,
            dscr_variant=dscr_variant,
            variant_of=variant_of,
            profile=body,
            profile_ref=profile_ref if isinstance(profile_ref, str) else None,
            concepts=svc.catalog.ids,
            money=money,
            warnings=warnings,
            catalog=coverage_catalog,
            variants=_variant_ids(svc.model_types.composed),
            semantic_model_version=target.semantic_model,
        )
        definitions.update(
            _composed_definitions(
                svc.model_types,
                getattr(svc, "financial_catalog", None),
                outflows=outflows,
                semantic_model_version=target.semantic_model,
            )
        )
        plans = plans_for(
            metrics,
            bindings,
            svc.model_types.metric_expressions,
            variant_of=variant_of,
            dscr_variant=dscr_variant,
            interest_order=svc.model_types.interest_order,
            row_fallbacks=svc.model_types.row_fallbacks,
            absent=common["absent"],
            facts=facts,
            links=links,
            statement_sheets=statement_sheets,
            catalog_version=getattr(getattr(svc, "financial_catalog", None), "version", None),
            semantic_model_version=target.semantic_model,
            build_key=target.build,
            model_id=job_id,
            dscr_expression=profile_expression if dscr_variant in {None, "pf"} else _profile_dscr(body),
            definitions=definitions,
        )
        for metric in metrics:
            before = len(evidences)
            use = applicability(svc.model_types, labels, metric)
            if use == "not_applicable":
                uses.append(
                    {
                        "metric": metric,
                        "applicability": "not_applicable",
                        "reason": "model_type",
                        "model_type": verdict.primary,
                    }
                )
                continue
            route = route_for(
                metric,
                metric_variant=variant_of.get(metric),
                dscr_variant=dscr_variant,
                profile=body,
            )
            plan = plans.get("dscr") if route in {"reduced", "adscr"} else plans.get(metric)
            metric_inputs = common
            if metric in {"gross_margin", "net_margin", "operating_margin"}:
                units = {
                    row["row_key"]: {"unit": row.get("unit"), "currency": row.get("currency")}
                    for row in dim_rows if row.get("row_key")
                }
                metric_inputs = {
                    **common,
                    "bindings": [{**row, **units.get(row.get("row_key"), {})} for row in bindings],
                }
            elif metric == "total_debt":
                # Bindings не хранят иерархию и меры строки проекции. Передаём
                # их отдельно: единицы расчёта уже учтены в фактах.
                debt_rows = {row["row_key"]: row for row in dim_rows if row.get("row_key")}
                metric_inputs = {
                    **common,
                    "bindings": [
                        {**row, "debt_row_metadata": debt_rows.get(row.get("row_key"))}
                        for row in bindings
                    ],
                }
            if metric in _AVERAGE_STOCK_METRICS:
                currencies = {
                    row["row_key"]: row["currency"] for row in dim_rows
                    if row.get("row_key") and row.get("currency")
                }
                metric_inputs = {
                    **common,
                    "bindings": [
                        {**row, "currency": row.get("currency") or currencies.get(row.get("row_key"))}
                        for row in bindings
                    ],
                }
            outcome = run_calculation(
                route,
                CalculationRequest(
                    metric=metric,
                    variant=dscr_variant if metric == "dscr" else variant_of.get(metric),
                    metric_variant=variant_of.get(metric),
                    dscr_variant=dscr_variant,
                    common=metric_inputs,
                    basis=basis,
                    direction=direction,
                    profile=body,
                    profile_ref=profile_ref if isinstance(profile_ref, str) else None,
                    composed=svc.model_types.composed,
                    concepts=svc.catalog.ids,
                    money=money,
                    aggregations=aggregations,
                    interest_order=svc.model_types.interest_order,
                    row_fallbacks=svc.model_types.row_fallbacks,
                    links=links,
                    statement_sheets=statement_sheets,
                    collect=evidences,
                    outflows=outflows,
                ),
                MetricExecutionContext(
                    definition=definitions.get(metric),
                    plan=plan,
                    calculation_origin="calculated",
                ),
            )
            result = outcome.result
            if outcome.trace is not None:
                # Улика остаётся рядом со следом. В список публикации она не входит:
                # для LLCR там по-прежнему заглушка evidence_not_supported.
                entry = {"metric": metric, "trace": outcome.trace}
                if outcome.evidence is not None:
                    entry["evidence"] = outcome.evidence
                branch_traces.append(entry)
                _apply_trace(evidences, outcome.trace, before, metric)
            _bind_definition_hash(
                evidences,
                before,
                metric,
                coverage_catalog,
                dscr_variant if metric == "dscr" else variant_of.get(metric),
                dscr_variant,
            )
            if result.get("reason") in {
                "missing_executor",
                "incompatible_executor",
                "definition_mismatch",
                "metric_mismatch",
                "variant_mismatch",
            }:
                warnings.append({"code": result["reason"], "params": {"metric": metric}})
            if use == "optional" and result["status"] in {"needs_input", "missing_input"}:
                uses.append({"metric": metric, "applicability": "optional", "skipped": "input_absent"})
                warnings.append({"code": "input_absent", "params": _absent_params(metric, result)})
                continue
            if use == "optional" and _identity_variant_absent(result):
                uses.append({"metric": metric, "applicability": "optional", "skipped": "variant_absent"})
                warnings.extend(result["warnings"])
                continue
            needs.extend(result["needs_input"])
            warnings.extend(result["warnings"])
            published = [{**row, "metric": metric} for row in result["rows"]]
            computed.extend(published)
            if published and not _has_published_evidence(evidences[before:], metric):
                evidences.append(_unsupported(metric, common["sign_convention"]))
                if outcome.trace is not None:
                    _apply_trace(evidences, outcome.trace, len(evidences) - 1, metric)
                _bind_definition_hash(
                    evidences,
                    len(evidences) - 1,
                    metric,
                    coverage_catalog,
                    dscr_variant if metric == "dscr" else variant_of.get(metric),
                    dscr_variant,
                )
            entry = {"metric": metric, "applicability": use}
            if result.get("definition_source"):
                entry["definition_source"] = result["definition_source"]
            if result.get("definition_ref"):
                entry["definition_ref"] = result["definition_ref"]
            uses.append(entry)
        if verdict.source == "unresolved":
            warnings.append(
                {
                    "code": "model_type_unresolved",
                    "params": {
                        "reason": verdict.reason,
                        "candidates": [item.type_id for item in verdict.candidates],
                    },
                }
            )
        return {
            "rows": computed,
            "needs_input": needs,
            "warnings": warnings,
            "bindings": bindings,
            "facts": facts,
            "periods": periods,
            "phase_of": phase_of,
            "profile": body,
            "absent": common["absent"],
            "applicability": uses,
            "model_type": verdict.as_dict(),
            "dscr_variant": dscr_variant,
            "plans": plans,
            "evidences": evidences,
            "branch_traces": branch_traces,
            "book_rows": cite_lbo_book_rows(
                source=verdict.source,
                primary=verdict.primary,
                bindings=bindings,
                facts=facts,
                absent=common["absent"],
            )
            or cite_type_book_rows(
                source=verdict.source,
                primary=verdict.primary,
                bindings=bindings,
                facts=facts,
                absent=common["absent"],
            ),
        }

    async def _execute_ratios(
        self,
        job_id: str,
        target: Target,
        analysis_id: str,
        metrics: list[str],
        body: dict,
        actor: Actor,
        op_id: str | None = None,
    ) -> dict:
        started = _now()
        head = target.head
        scope = _scope(body)
        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return ready["result"]
        got = await self.compute_metrics(job_id, target, metrics)
        if await self._seal_before_publish(op_id) is False:
            return {"skipped": True}
        await self._publish_traces(
            analysis_id,
            got.get("evidences") or [],
            got.get("applicability"),
            execution_source="ratios",
            actor=actor,
            state_seq=head.state_seq,
            bindings=got.get("bindings"),
            branch_traces=got.get("branch_traces"),
        )
        computed, needs, warnings = got["rows"], got["needs_input"], got["warnings"]
        text_rows, citations = _ratio_rows(got)
        attached = await self._metric_findings(
            job_id,
            target,
            metrics,
            got["bindings"],
            got["facts"],
            got["periods"],
            got["phase_of"],
            got["profile"],
            got["absent"],
            got.get("plans"),
            analysis_id=analysis_id,
            actor=actor,
        )
        rule_evidence = list(getattr(attached, "publications", ()))
        candidates = list(attached) + promote_needs_findings(needs)
        bound: set[str] = set()
        if "concepts" in scope:
            bound = await self._bound_keys(job_id, target, target.derive_key, scope["concepts"])
        data = AuditInput(
            periods=got["periods"],
            facts=got["facts"],
            bindings=got["bindings"],
            dscr_variant=got.get("dscr_variant"),
            plans=got.get("plans"),
        )
        attached = [item for item in candidates if _in_scope(item, scope, data, bound)]
        envelope = {
            "analysis_id": analysis_id,
            "status": "succeeded",
            "builder_ref": target.manifest.get("builder_ref"),
            "versions": target.versions_with_smv(
                fas=FAS_VERSION, state_seq=head.state_seq, derive_key=target.derive_key
            ),
            "build_key": target.build,
            "is_latest": target.is_latest,
            "summary": {"code": "ratios_completed", "params": {"rows": len(computed)}, "text": None},
            "result_data": {
                "findings": [item.as_dict(target.manifest.get("builder_ref")) for item in attached],
                "ratios": text_rows,
                "series": [],
                "expression": None,
                "impact": None,
            },
            "tables": [],
            "charts": [],
            "citations": citations,
            "needs_input": needs,
            "warnings": warnings,
            "model_type": got["model_type"],
        }
        envelope["versions"]["model_types"] = self.service.model_types.version
        envelope["result_data"]["metrics"] = got["applicability"]
        _attach_book_rows(envelope, got)
        _apply_rule_evidence(envelope, rule_evidence)
        await self._annotate(envelope)
        stored = _ratio_stored(job_id, target, analysis_id, head, computed)
        if (
            await self._save_tables(
                job_id, target, analysis_id, "ratios", {"ratios": stored}, envelope, actor, started, op_id=op_id
            )
            is False
        ):
            return {"skipped": True}
        return envelope

    async def _execute_impact(
        self,
        job_id: str,
        target: Target,
        analysis_id: str,
        spec: dict,
        body: dict,
        actor: Actor,
        op_id: str | None = None,
    ) -> dict:
        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return ready["result"]
        started = _now()
        view, warnings = await self._impact_of(job_id, target, spec, body)
        head = target.head
        envelope = {
            "analysis_id": analysis_id,
            "status": "succeeded",
            "builder_ref": target.manifest.get("builder_ref"),
            "versions": target.versions_with_smv(
                fas=FAS_VERSION, state_seq=head.state_seq, derive_key=target.derive_key
            ),
            "build_key": target.build,
            "is_latest": target.is_latest,
            "summary": {"code": "impact_completed", "params": {"drivers": len(view["drivers"])}, "text": None},
            "result_data": {"findings": [], "ratios": [], "series": [], "expression": None, "impact": view},
            "tables": [],
            "charts": [],
            "citations": [],
            "needs_input": [],
            "warnings": warnings,
        }
        await self._annotate(envelope)
        if op_id and await self._cancelled(op_id):
            return {"skipped": True}
        if (
            await self._save_tables(job_id, target, analysis_id, "impact", {}, envelope, actor, started, op_id=op_id)
            is False
        ):
            return {"skipped": True}
        return envelope

    async def _impact_of(
        self,
        job_id: str,
        target: Target,
        spec: dict,
        body: dict,
        findings: list[dict] | None = None,
    ) -> tuple[dict, list[dict]]:
        direction = body.get("direction") or "precedents"
        if direction not in {"precedents", "dependents"}:
            raise InvalidArgument("direction: precedents или dependents")
        depth = _trace_depth(body.get("depth"), {})
        data = await self._input(job_id, target, frozenset({"links"}))
        origins = _origins(data, spec)
        locations = [Location(cell, None, None, None) for cell in origins]
        trace = await self._trace(job_id, target, data, locations, direction=direction, depth=depth)
        if findings is None:
            try:
                marker = await self._last_findings_report(job_id, target)
                findings = list(marker["result"]["result_data"]["findings"])
            except NoAudit:
                findings = []
        origin = spec.get("cell_id") or spec.get("row_key") or spec.get("concept")
        view = impact_view(trace, data.link_cells, findings, str(origin), data.facts_by_cell)
        return view, list(view["warnings"])

    async def _execute_full(
        self,
        job_id: str,
        target: Target,
        analysis_id: str,
        metrics: list[str],
        spec: dict | None,
        body: dict,
        actor: Actor,
        op_id: str,
    ) -> dict:
        """Считает полный отчёт. Успех и провал операции закрывает воркер Taskiq."""

        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return {"analysis_id": analysis_id, "resource": f"/v1/books/{job_id}/analyses/{analysis_id}"}
        if op_id and await self._cancelled(op_id):
            return {"skipped": True}
        started = _now()
        rules = select_rules(self.rules, body.get("rules"))
        scope = _scope(body)
        if op_id:
            await self.service.progress_op(op_id, "loading")
        data = await self._input(job_id, target, requirements(rules) | {"links"})
        if op_id and await self._cancelled(op_id):
            return {"skipped": True}
        if op_id:
            await self.service.progress_op(op_id, "semantics")
            await self.service.progress_op(op_id, "mapping")
            await self.service.progress_op(op_id, "evaluating")
        got = await self.compute_metrics(job_id, target, metrics)
        if await self._seal_before_publish(op_id) is False:
            return {"skipped": True}
        await self._publish_traces(
            analysis_id,
            got.get("evidences") or [],
            got.get("applicability"),
            execution_source="full",
            actor=actor,
            state_seq=target.head.state_seq,
            bindings=got.get("bindings"),
            branch_traces=got.get("branch_traces"),
        )
        data.plans = got.get("plans") or {}
        self._trace_plans(data, metrics)
        ruled = await anyio.to_thread.run_sync(lambda: execute_rules(rules, data), limiter=self.service._cpu)
        rule_evidence = await self._publish_ruled(
            analysis_id,
            ruled,
            actor=actor,
            state_seq=target.head.state_seq,
            bindings=data.bindings,
        )
        found = ruled.findings
        bound: set[str] = set()
        if "concepts" in scope:
            bound = await self._bound_keys(job_id, target, target.derive_key, scope["concepts"])
        candidates = list(found) + promote_needs_findings(got["needs_input"])
        findings = [item for item in candidates if _in_scope(item, scope, data, bound)]
        warnings = list(got["warnings"])
        impact = None
        if spec:
            current = [item.as_dict(target.manifest.get("builder_ref")) for item in findings]
            impact, extra = await self._impact_of(job_id, target, spec, body, findings=current)
            warnings.extend(extra)
        if op_id:
            await self.service.progress_op(op_id, "rendering")
        text_rows, citations = _ratio_rows(got)
        head = target.head
        envelope = {
            "analysis_id": analysis_id,
            "status": "succeeded",
            "builder_ref": target.manifest.get("builder_ref"),
            "versions": target.versions_with_smv(
                rules={rule.code: rule.version for rule in rules},
                fas=FAS_VERSION,
                state_seq=head.state_seq,
                derive_key=target.derive_key,
            ),
            "build_key": target.build,
            "is_latest": target.is_latest,
            "summary": {"code": "full_completed", "params": {"metrics": metrics, "findings": len(findings)}, "text": None},
            "result_data": {
                "findings": [item.as_dict(target.manifest.get("builder_ref")) for item in findings],
                "ratios": text_rows,
                "series": [],
                "expression": None,
                "impact": impact,
            },
            "tables": [],
            "charts": [],
            "citations": citations,
            "needs_input": got["needs_input"],
            "warnings": warnings,
            "model_type": got["model_type"],
        }
        envelope["versions"]["model_types"] = self.service.model_types.version
        envelope["result_data"]["metrics"] = got["applicability"]
        envelope["result_data"]["formula_origin"] = self._formula_origin(data, findings)
        _attach_book_rows(envelope, got)
        _apply_rule_evidence(envelope, rule_evidence)
        await self._annotate(envelope)
        stored = [_finding_row(job_id, target.build, head.state_seq, analysis_id, item) for item in findings]
        ratio_stored = _ratio_stored(job_id, target, analysis_id, head, got["rows"])
        tables = {}
        if stored:
            tables["findings"] = stored
        if ratio_stored:
            tables["ratios"] = ratio_stored
        if (
            await self._save_tables(
                job_id,
                target,
                analysis_id,
                "full",
                tables,
                envelope,
                actor,
                started,
                op_id=op_id,
                body=body,
            )
            is False
        ):
            return {"skipped": True}
        return {"analysis_id": analysis_id, "resource": f"/v1/books/{job_id}/analyses/{analysis_id}"}

    async def _cancelled(self, op_id: str) -> bool:
        current = await self.service.get_op(op_id)
        if current["status"] in {"succeeded", "failed", "cancelled"}:
            return True
        if not await self.service.support.cache_get(f"fas:op:{op_id}:cancel"):
            return False
        await self.service.finish_op(op_id, "cancelled")
        return True

    def _trace_plans(self, data, metrics: list[str]) -> None:
        """След читает тот же объект плана, что расчёт и аудит. metricTrace не публикуется."""

        from finance_analysis.domain.graphs import trace_metric

        catalog = self.service.model_types
        plans = data.plans or {}
        for metric in metrics:
            plan = plans.get(metric)
            if plan is None:
                continue
            trace_metric(
                metric,
                inputs=None,
                bindings=data.bindings,
                facts=data.facts,
                graph_links=data.links,
                expressions=catalog.metric_expressions,
                interest_order=catalog.interest_order,
                row_fallbacks=catalog.row_fallbacks,
                absent=data.absent,
                statement_sheets=data.statement_sheets,
                plan=plan,
            )

    async def _metric_findings(
        self,
        job_id,
        target: Target,
        metrics,
        bindings,
        facts,
        periods,
        phase_of,
        profile,
        absent,
        plans=None,
        *,
        analysis_id: str | None = None,
        actor: Actor | None = None,
    ) -> list[Finding]:
        """Находки, которые прикрепляются к результату метрики (§6.2): статус метрики они не меняют.

        `period_grain_mismatch` — к метрикам семейства DSCR; `missing_total_row` —
        если понятие, нужное запрошенной метрике, отмечено `concept.absent`.
        """

        verdict = await self.service.resolve_model_type(job_id, target.head)
        live = applicable_metrics(self.service.model_types, decision_labels(verdict), RATIO_METRICS)
        wanted = set(metrics) & live
        rules = []
        if wanted & set(METRIC_INPUTS["debt_service"]):
            rules.append(PERIOD_GRAIN_MISMATCH)
        absent_needed = {concept for concept, users in METRIC_INPUTS.items() if wanted & set(users)}
        if absent_needed:
            rules.append(MISSING_TOTAL_ROW)
        if not rules:
            return []
        dim_rows = await self.service._dataset_rows(job_id, _pinned(target), "dim_row")
        staged = [{**period, "phase": phase_of.get((period["axis_id"], period["period_id"]))} for period in periods]
        data = AuditInput(
            rows=dim_rows,
            periods=staged,
            facts=facts,
            bindings=bindings,
            composed_of=await self.service.glossary.composed_of(target.head.versions.get("glossary")),
            profile=profile or {},
            absent=absent,
            applicable_metrics=live,
            dscr_variant=_dscr_variant(self.service.model_types, verdict, profile),
            statement_sheets=frozenset(load_sheet_roles().statement),
            plans=plans,
        )
        found = execute_rules(rules, data)
        publications: list = []
        if analysis_id is not None:
            publications = await self._publish_ruled(
                analysis_id,
                found,
                actor=actor,
                state_seq=target.head.state_seq,
                bindings=bindings,
            )
        kept = [item for item in found.findings if item.code != "missing_total_row" or item.params.get("concept") in absent_needed]
        return _AttachedFindings(kept, publications)

    async def _save_tables(
        self,
        job_id,
        target: Target,
        analysis_id,
        kind,
        tables,
        envelope,
        actor,
        started,
        op_id: str | None = None,
        body: dict | None = None,
    ) -> bool:
        if not await self._claim_publish(op_id):
            return False
        head = target.head
        finished = _now()
        run_row = {
            "analysis_id": analysis_id,
            "model_id": job_id,
            "build_key": target.build,
            "state_seq": head.state_seq,
            "analysis_type": kind,
            "status": envelope["status"],
            "glossary_version": head.versions.get("glossary"),
            "taxonomy_version": head.versions.get("taxonomy"),
            "calibrator_version": head.versions.get("calibrator"),
            "rules_version": "{}",
            "metrics_version": kind,
            "profile_id": head.versions.get("profile"),
            "profile_version": head.versions.get("profile"),
            "derive_key": target.derive_key,
            "semantic_model_version": target.semantic_model
            or envelope.get("versions", {}).get("semantic_model"),
            "fas_version": FAS_VERSION,
            "created_at_utc": started,
            "finished_at_utc": finished,
        }
        tables = {**tables, "run": [run_row]}
        marker = {
            "analysis_id": analysis_id,
            "analysis_type": kind,
            "status": envelope["status"],
            "build_key": target.build,
            "state_seq": head.state_seq,
            "derive_key": target.derive_key,
            "result": envelope,
        }
        if kind == "full" and envelope.get("status") == "succeeded" and body is not None:
            marker["findings_complete"] = findings_complete(body)
            marker["findings_request"] = findings_request(body)
        await self._commit_one_set(
            job_id, target.build, analysis_id, tables, marker, actor, started, finished, op_id, finding_count=0, rules=[]
        )
        return True

    async def _seal_before_publish(self, op_id: str | None) -> bool:
        """Расчёт уже есть. Отмена до первой записи следа ничего не публикует."""

        if op_id and await self._cancelled(op_id):
            return False
        return await self._claim_publish(op_id)

    async def _claim_publish(self, op_id: str | None) -> bool:
        """Забирает право публиковать. Проигравшая отмене запись ничего не кладёт."""

        if not op_id:
            return True
        from finance_analysis.application.operations import claim_outcome

        if await claim_outcome(self.service.store, op_id, "commit") == "commit":
            return True
        await self.service.finish_op(op_id, "cancelled")
        return False

    async def _commit_one_set(
        self,
        job_id: str,
        build: str,
        analysis_id: str,
        tables: dict,
        marker: dict,
        actor: Actor,
        started: datetime,
        finished: datetime,
        op_id: str | None,
        *,
        finding_count: int,
        rules: list,
    ) -> None:
        """Один прогон пишет весь набор. Повтор публикует уже зафиксированную попытку.

        Черновик лежит под операцией и в выдачу не входит. Имя попытки занимает
        `stage.json` один раз: после этого публичные файлы копируются только из неё.
        """

        attempt = str(ULID()) if op_id else None
        files: dict = {}
        created_at = _stamp(started)
        finished_at = _stamp(finished)
        for dataset, rows in tables.items():
            payload, _count = await self.service.parquet.write(dataset, rows, build_key=build)
            name = f"{dataset}.parquet"
            if attempt:
                await self.store.put_if_absent(keys.operation_stage_key(op_id or "", attempt, name), payload)
                stored = payload
            else:
                stored = await self._keep_first(keys.result_key(job_id, build, analysis_id, name), payload)
            read_back = await self.service.parquet.read(stored)
            files[keys.result_rel(analysis_id, name)] = {
                "sha256": sha256_bytes(stored),
                "rows": len(read_back),
                "bytes": len(stored),
                "schema": await self.service.parquet.schema_tag(dataset),
            }
            if dataset == "run" and read_back:
                created_at = _clock(read_back[0].get("created_at_utc"), started)
                finished_at = _clock(read_back[0].get("finished_at_utc"), finished)
        marker = {**marker, "created_at_utc": created_at, "finished_at_utc": finished_at, "files": files}
        if not attempt:
            await self._commit_result(
                job_id, analysis_id, marker, actor, finding_count=finding_count, rules=rules
            )
            return
        await self.store.put_if_absent(keys.operation_stage_key(op_id, attempt, "result.json"), _dumps(marker))
        try:
            await self.store.put_if_absent(
                keys.operation_stage_ready_key(op_id), _dumps({"attempt": attempt})
            )
        except AlreadyExists:
            pass
        await self._publish_ready(op_id, job_id, analysis_id, actor)

    async def _publish_ready(self, op_id: str | None, job_id: str, analysis_id: str, actor: Actor) -> dict | None:
        """Копирует уже зафиксированный набор. Новый расчёт его не подменяет."""

        store = getattr(self.service, "store", None)
        if store is None or not op_id or await store.stat(keys.operation_stage_ready_key(op_id)) is None:
            return None
        ready = json.loads(await store.get(keys.operation_stage_ready_key(op_id)))
        winner = str(ready["attempt"])
        marker = json.loads(await self.store.get(keys.operation_stage_key(op_id, winner, "result.json")))
        build = marker["build_key"]
        for rel in marker["files"]:
            name = rel.rsplit("/", 1)[-1]
            staged = await self.store.get(keys.operation_stage_key(op_id, winner, name))
            await self._keep_first(keys.result_key(job_id, build, analysis_id, name), staged)
        finding_count, rules = _index_counts(marker)
        await self._commit_result(
            job_id, analysis_id, marker, actor, finding_count=finding_count, rules=rules
        )
        return marker

    async def _keep_first(self, key: str, payload: bytes) -> bytes:
        try:
            await self.store.put_if_absent(key, payload)
        except AlreadyExists:
            return await self.store.get(key)
        return payload

    async def _commit_result(
        self,
        job_id: str,
        analysis_id: str,
        marker: dict,
        actor: Actor,
        *,
        finding_count: int,
        rules: list,
    ) -> None:
        """Пишет объект результата, затем индекс. Повтор не создаёт второй объект."""

        key = keys.result_key(job_id, marker["build_key"], analysis_id, "result.json")
        try:
            await self.store.put_if_absent(key, _dumps(marker))
        except AlreadyExists:
            marker = json.loads(await self.store.get(key))
            finding_count, rules = _index_counts(marker)
        await self._put_report_index(
            job_id, analysis_id, marker, actor, finding_count=finding_count, rules=rules
        )

    async def _put_report_index(
        self,
        job_id: str,
        analysis_id: str,
        marker: dict,
        actor: Actor,
        *,
        finding_count: int,
        rules: list,
    ) -> None:
        index = _report_index(marker, actor, finding_count=finding_count, rules=rules)
        try:
            await self.store.put_if_absent(keys.report_index_key(job_id, analysis_id), _dumps(index))
        except AlreadyExists:
            pass

    async def _repair_published(self, job_id: str, build: str, analysis_id: str, actor: Actor) -> dict | None:
        """Если объект результата уже есть, дописывает индекс и новый объект не пишет."""

        try:
            marker = json.loads(await self.store.get(keys.result_key(job_id, build, analysis_id, "result.json")))
        except NotFound:
            return None
        finding_count, rules = _index_counts(marker)
        await self._put_report_index(
            job_id, analysis_id, marker, actor, finding_count=finding_count, rules=rules
        )
        return {"analysis_id": analysis_id, "resource": f"/v1/books/{job_id}/analyses/{analysis_id}"}

    async def _execute(
        self,
        job_id: str,
        target: Target,
        analysis_id: str,
        rules: list,
        scope: dict,
        notes: list[dict],
        actor: Actor,
        op_id: str | None = None,
    ) -> dict:
        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return ready["result"]
        started = _now()
        needed = requirements(rules)
        data = await self._input(job_id, target, needed)
        catalog = self.service.model_types
        names = (
            sorted(data.applicable_metrics)
            if data.applicable_metrics is not None
            else sorted(name for name in catalog.metric_expressions if "." not in name)
        )
        data.plans = plans_for(
            names,
            data.bindings,
            catalog.metric_expressions,
            dscr_variant=data.dscr_variant,
            interest_order=catalog.interest_order,
            row_fallbacks=catalog.row_fallbacks,
            absent=data.absent,
            facts=data.facts,
            links=data.links,
            statement_sheets=data.statement_sheets,
            catalog_version=self.service.financial_catalog.version,
            semantic_model_version=target.semantic_model,
            build_key=target.build,
            model_id=job_id,
            dscr_expression=_profile_dscr(data.profile),
        )
        ruled = await anyio.to_thread.run_sync(lambda: execute_rules(rules, data), limiter=self.service._cpu)
        if await self._seal_before_publish(op_id) is False:
            return {"skipped": True}
        rule_evidence = await self._publish_ruled(
            analysis_id,
            ruled,
            actor=actor,
            state_seq=target.head.state_seq,
            bindings=data.bindings,
        )
        found = ruled.findings
        bound: set[str] = set()
        if "concepts" in scope:
            bound = await self._bound_keys(job_id, target, target.derive_key, scope["concepts"])
        findings = [item for item in found if _in_scope(item, scope, data, bound)]
        warnings = list(notes)
        if target.fresh:
            warnings.insert(0, {"code": "freshness_unknown", "params": {}})
        if COUNTER_RULES_INPUT in needed and not target.manifest.get("builder_counters"):
            skipped = sorted(rule.code for rule in rules if COUNTER_RULES_INPUT in rule.requires)
            warnings.append({"code": "builder_counters_missing", "params": {"rules": skipped}})
        envelope = self._envelope(job_id, target, analysis_id, rules, data, findings, warnings)
        _apply_rule_evidence(envelope, rule_evidence)
        await self._annotate(envelope)
        if await self._save(job_id, target, analysis_id, rules, findings, envelope, actor, started, op_id=op_id) is False:
            return {"skipped": True}
        return envelope

    def _envelope(self, job_id, target: Target, analysis_id, rules, data, findings, warnings) -> dict:
        ref = target.manifest.get("builder_ref")
        severity = Counter(item.severity for item in findings)
        by_rule = Counter((item.code, item.severity) for item in findings)
        head = target.head
        envelope = {
            "analysis_id": analysis_id,
            "status": "succeeded",
            "builder_ref": ref,
            "versions": target.versions_with_smv(
                latest_glossary=head.versions.get("glossary"),
                rules={rule.code: rule.version for rule in rules},
                fas=FAS_VERSION,
                state_seq=head.state_seq,
                derive_key=target.derive_key,
            ),
            "build_key": target.build,
            "is_latest": target.is_latest,
            "summary": {
                "code": "audit_completed",
                "params": {"findings": len(findings), "by_severity": dict(sorted(severity.items()))},
                "text": None,
            },
            "result_data": {
                "findings": [item.as_dict(ref) for item in findings],
                "ratios": [],
                "series": [],
                "expression": None,
                "impact": None,
            },
            "tables": [
                {
                    "id": "findings_by_rule",
                    "columns": ["code", "severity", "count"],
                    "rows": [[code, sev, count] for (code, sev), count in sorted(by_rule.items())],
                }
            ],
            "charts": [],
            "citations": _citations(data, findings),
            "needs_input": [],
            "warnings": warnings,
        }
        envelope["result_data"]["formula_origin"] = self._formula_origin(data, findings)
        return envelope

    def _formula_origin(self, data, findings) -> dict:
        catalog = self.service.model_types
        return origin_view(
            data,
            findings,
            catalog.metric_expressions,
            interest_order=catalog.interest_order,
            row_fallbacks=catalog.row_fallbacks,
        )

    async def _save(
        self, job_id, target: Target, analysis_id, rules, findings, envelope, actor, started, op_id: str | None = None
    ) -> bool:
        if not await self._claim_publish(op_id):
            return False
        head = target.head
        finished = _now()
        tables = {
            "findings": [_finding_row(job_id, target.build, head.state_seq, analysis_id, item) for item in findings],
            "run": [
                {
                    "analysis_id": analysis_id,
                    "model_id": job_id,
                    "build_key": target.build,
                    "state_seq": head.state_seq,
                    "analysis_type": "audit",
                    "status": envelope["status"],
                    "glossary_version": head.versions.get("glossary"),
                    "taxonomy_version": head.versions.get("taxonomy"),
                    "calibrator_version": head.versions.get("calibrator"),
                    "rules_version": json.dumps(envelope["versions"]["rules"], sort_keys=True),
                    "metrics_version": None,
                    "profile_id": head.versions.get("profile"),
                    "profile_version": head.versions.get("profile"),
                    "derive_key": target.derive_key,
                    "semantic_model_version": target.semantic_model
                    or envelope["versions"].get("semantic_model"),
                    "fas_version": FAS_VERSION,
                    "created_at_utc": started,
                    "finished_at_utc": finished,
                }
            ],
        }
        marker = {
            "analysis_id": analysis_id,
            "analysis_type": "audit",
            "status": envelope["status"],
            "build_key": target.build,
            "state_seq": head.state_seq,
            "derive_key": target.derive_key,
            "result": envelope,
        }
        await self._commit_one_set(
            job_id,
            target.build,
            analysis_id,
            tables,
            marker,
            actor,
            started,
            finished,
            op_id,
            finding_count=len(findings),
            rules=sorted(rule.code for rule in rules),
        )
        return True

    async def _reports(self, job_id: str) -> list[dict]:
        found = []
        async for item in self.store.list(keys.report_index_prefix(job_id)):
            if item.key.endswith(".json"):
                found.append(json.loads(await self.store.get(item.key)))
        found.sort(key=lambda item: item.get("analysis_id") or "", reverse=True)
        return found

    async def history(
        self,
        job_id: str,
        *,
        kind: str | None = None,
        status: str | None = None,
        page_size: int = 50,
        page_token: str | None = None,
    ) -> dict:
        head, _token = await self.service._read_head(job_id)
        items = []
        for report in await self._reports(job_id):
            if kind and report.get("analysis_type") != kind:
                continue
            if status and report.get("status") != status:
                continue
            items.append(report)
        page, token = _page(items, key="analysis_id", page_size=page_size, page_token=page_token)
        return {"items": [await self._history_item(job_id, item, head) for item in page], "next_page_token": token}

    async def _history_item(self, job_id: str, report: dict, head: Head | None) -> dict:
        """Поля старого индекса восстанавливаются из result.json на текущей странице."""

        same_state = head is not None and _same_build_state(report, head.build_key, head.state_seq)
        derive = _saved_derive_key(report)
        needs_count = report.get("analysis_type") in {"audit", "full"} and report.get("finding_count") in (None, 0)
        item = dict(report)
        if needs_count or (same_state and derive is None):
            try:
                marker = await self._marker(job_id, report)
            except NotFound:
                marker = {}
            derive = derive or _saved_derive_key(marker)
            if needs_count:
                data = (marker.get("result") or {}).get("result_data")
                findings = data.get("findings") if isinstance(data, dict) else None
                if isinstance(findings, list):
                    item["finding_count"] = len(findings)
        item["current"] = bool(head and same_state and derive == head.derive_key)
        return item

    async def _marker(self, job_id: str, report: dict) -> dict:
        key = keys.result_key(job_id, report["build_key"], report["analysis_id"], "result.json")
        return json.loads(await self.store.get(key))

    async def delete(self, job_id: str, analysis_id: str) -> dict:
        """Удаляет анализ целиком: карточку отчёта и его следы.

        Чужой `analysis_id` — тот же `NotFound`, что у чтения. Следы до проверки
        карточки не трогаются. Авторизация маршрута та же, что у GET.
        """

        check_ulid(analysis_id)
        try:
            report = json.loads(await self.store.get(keys.report_index_key(job_id, analysis_id)))
        except NotFound:
            raise NotFound("анализ не найден") from None
        pointer = getattr(self.service, "trace_pointer", None)
        removed = 0
        if pointer is not None:
            from finance_analysis.application.trace_tail import delete_analysis_traces

            before = pointer.count(analysis_id)
            await delete_analysis_traces(self.store, pointer, analysis_id)
            removed = before - pointer.count(analysis_id)
        await self.store.delete_prefix(keys.report_index_key(job_id, analysis_id))
        build = report.get("build_key")
        if isinstance(build, str) and build:
            await self.store.delete_prefix(f"{keys.book(job_id)}/{build}/results/{analysis_id}/")
        return {"job_id": job_id, "analysis_id": analysis_id, "traces_removed": removed}

    async def _publish_ruled(self, analysis_id: str, ruled, *, actor: Actor | None, state_seq: int | None, bindings) -> list:
        """След правила пишется, только если правило само посчитало. План уликой не становится.

        Доказательства одного источника пишутся одним вызовом, чтобы индекс в
        `execution_id` рос внутри правила, а не обнулялся на каждом доказательстве.
        """

        grouped: dict[str, list] = {}
        order: list[str] = []
        for evidence, source in zip(ruled.calculation_evidence, ruled.sources, strict=True):
            if source not in grouped:
                order.append(source)
                grouped[source] = []
            grouped[source].append(evidence)
        records: list = []
        for source in order:
            records.extend(
                await self._publish_traces(
                    analysis_id,
                    grouped[source],
                    execution_source=source,
                    actor=actor,
                    state_seq=state_seq,
                    bindings=bindings,
                )
            )
        return records

    async def _publish_traces(
        self,
        analysis_id: str,
        evidences: list,
        metrics: list | None = None,
        *,
        execution_source: str = "ratios",
        actor: Actor | None = None,
        state_seq: int | None = None,
        bindings=None,
        branch_traces=None,
    ) -> list:
        """Пишет следы и возвращает полноту публикации. Сбой не меняет статус анализа.

        Книга LLCR пишется рядом и в список evidences не входит: там остаётся заглушка.
        """

        records = []
        if not evidences:
            return records
        pointer = getattr(self.service, "trace_pointer", None)
        if pointer is None:
            if execution_source.startswith("rule:"):
                for index, evidence in enumerate(evidences):
                    if evidence is None:
                        continue
                    records.append(
                        _publication(
                            analysis_id,
                            execution_source,
                            _execution_id(execution_source, evidence.metric, index),
                            evidence.metric,
                            status="absent",
                            complete=False,
                        )
                    )
            return records
        from finance_analysis.application.trace_tail import (
            TracePublishError,
            publish_trace,
            record_trace_failure,
        )
        from finance_analysis.domain.actor import trace_actor_fields
        from finance_analysis.domain.trace_limit import TraceLimitError

        retention = self.service.settings.fas_trace_retention
        retainer = getattr(self.service, "trace_retainer", None)
        subjects = getattr(self.service.settings, "service_subjects", None)
        ready = _llcr_ready(branch_traces)
        failed = False
        for index, evidence in enumerate(evidences):
            if evidence is None:
                continue
            execution_id = _execution_id(execution_source, evidence.metric, index)
            fields = trace_actor_fields(actor, bindings, state_seq, subjects, evidence=evidence)
            companion = None
            companion_fields = None
            if (
                ready is not None
                and evidence.metric == "llcr"
                and evidence.evidence_status == "evidence_not_supported"
            ):
                companion = ready
                companion_fields = trace_actor_fields(actor, bindings, state_seq, subjects, evidence=ready)
            try:
                view = await publish_trace(
                    self.store,
                    pointer,
                    analysis_id=analysis_id,
                    execution_id=execution_id,
                    evidence=evidence,
                    retention=retention,
                    retainer=retainer,
                    execution_source=execution_source,
                    actor_fields=fields,
                    llcr_book=companion,
                    llcr_fields=companion_fields,
                )
            except TracePublishError as exc:
                failed = True
                record_trace_failure(analysis_id, execution_id, exc.stage, exc.__cause__ or exc)
                records.append(
                    _publication(
                        analysis_id, execution_source, execution_id, evidence.metric, status="absent", complete=False
                    )
                )
            except TraceLimitError as exc:
                failed = True
                record_trace_failure(analysis_id, execution_id, "limit", exc)
                records.append(
                    _publication(
                        analysis_id,
                        execution_source,
                        execution_id,
                        evidence.metric,
                        status="incomplete",
                        complete=False,
                    )
                )
            else:
                complete = bool(view.get("evidence_complete"))
                records.append(
                    _publication(
                        analysis_id,
                        execution_source,
                        execution_id,
                        evidence.metric,
                        status="published" if complete else "incomplete",
                        complete=complete,
                    )
                )
        if failed and metrics:
            for item in metrics:
                if isinstance(item, dict):
                    item["evidence_complete"] = False
        return records

    async def traces(self, job_id: str, analysis_id: str) -> dict:
        """Список подтверждённых улик. Незавершённый указатель — только стадия, без тела.

        Объект до ``committed`` наружу не читается: публикация не объявляется
        раньше подтверждения указателя.
        https://microservices.io/patterns/data/transactional-outbox.html
        """

        await self._require_analysis(job_id, analysis_id)
        items = []
        for row in self._trace_rows(analysis_id):
            state = str(row.get("state") or "committed")
            if state != "committed":
                items.append({"execution_id": row["execution_id"], "publication": state})
                continue
            trace = await self._saved_trace(analysis_id, row["execution_id"])
            items.append(_trace_item(row["execution_id"], trace))
        return {"analysis_id": analysis_id, "items": items}

    async def trace(self, job_id: str, analysis_id: str, execution_id: str, accept: str | None = None) -> dict:
        """Одна подтверждённая улика. Родитель без следа ветви помечен неполным.

        Нет строки — «след не найден». Строка ``pending_object``,
        ``pending_retention`` или ``pending_commit`` — «след не опубликован»,
        объект не читается.
        https://microservices.io/patterns/data/transactional-outbox.html
        """

        await self._require_analysis(job_id, analysis_id)
        row = self._trace_row(analysis_id, execution_id)
        if row is None:
            raise NotFound("след не найден")
        state = str(row.get("state") or "committed")
        if state != "committed":
            raise NotFound("след не опубликован", extra={"publication": state})
        saved = await self._saved_trace(analysis_id, execution_id)
        if saved.get("reason") == "pointer_missing":
            raise NotFound("след не найден")
        from finance_analysis.application.trace_tail import (
            LLCR_TRACE_MEDIA,
            chosen_trace_media,
            llcr_unavailable_reason,
            read_llcr_book,
        )

        chosen = chosen_trace_media(accept)
        if accept is not None and str(accept).strip() and chosen is None:
            raise NotAcceptable(
                "нет допустимого представления analysis-trace",
                extra={"formats": [LLCR_TRACE_MEDIA, "json"]},
            )
        if chosen == LLCR_TRACE_MEDIA:
            book = await read_llcr_book(
                self.store,
                self.service.trace_pointer,
                analysis_id=analysis_id,
                execution_id=execution_id,
            )
            if book is None:
                extra = {"formats": [LLCR_TRACE_MEDIA, "json"]}
                reason = await llcr_unavailable_reason(
                    self.store,
                    self.service.trace_pointer,
                    analysis_id=analysis_id,
                    execution_id=execution_id,
                )
                if reason:
                    extra["reason"] = reason
                raise NotAcceptable("контракт analysis-trace llcr не опубликован", extra=extra)
            saved = book
        return {
            "analysis_id": analysis_id,
            "execution_id": execution_id,
            "branch_trace": _branch_trace(saved),
            "trace": saved,
        }

    async def _require_analysis(self, job_id: str, analysis_id: str) -> None:
        check_ulid(analysis_id)
        try:
            await self.store.get(keys.report_index_key(job_id, analysis_id))
        except NotFound:
            raise NotFound("анализ не найден") from None

    def _trace_rows(self, analysis_id: str) -> list:
        pointer = getattr(self.service, "trace_pointer", None)
        if pointer is None:
            return []
        return pointer.list_analysis(analysis_id)

    def _trace_row(self, analysis_id: str, execution_id: str):
        pointer = getattr(self.service, "trace_pointer", None)
        if pointer is None:
            return None
        return pointer.get(analysis_id, execution_id)

    async def _saved_trace(self, analysis_id: str, execution_id: str) -> dict:
        from finance_analysis.application.trace_tail import read_trace

        return await read_trace(
            self.store,
            self.service.trace_pointer,
            analysis_id=analysis_id,
            execution_id=execution_id,
        )

    async def result(self, job_id: str, analysis_id: str) -> dict:
        check_ulid(analysis_id)
        try:
            report = json.loads(await self.store.get(keys.report_index_key(job_id, analysis_id)))
            marker = await self._marker(job_id, report)
        except NotFound:
            raise NotFound("анализ не найден") from None
        head, _token = await self.service._read_head(job_id)
        result = dict(marker["result"])
        derive = _saved_derive_key(marker) or _saved_derive_key(report)
        result["is_latest"] = bool(
            head and _same_build_state(marker, head.build_key, head.state_seq) and derive == head.derive_key
        )
        return result

    async def _last_findings_report(self, job_id: str, target: Target) -> dict:
        for report in await self._reports(job_id):
            if not _is_findings_source(report) or not _same_build_state(report, target.build, target.head.state_seq):
                continue
            indexed = _saved_derive_key(report)
            if indexed is not None and indexed != target.derive_key:
                continue
            marker = await self._marker(job_id, report)
            derive = _saved_derive_key(marker) or indexed
            if derive == target.derive_key:
                return {**marker, "derive_key": derive}
        raise NoAudit(
            "на этой сборке и состоянии аудита ещё не было",
            extra={
                "build_key": target.build,
                "state_seq": target.head.state_seq,
                "hint": {"method": "POST", "path": f"/v1/books/{job_id}/analyses", "body": {"type": "audit"}},
            },
        )

    async def findings(self, job_id: str, actor: Actor, query: dict, *, wait_sec: float):
        from finance_analysis.application.service import Accepted

        target = await self._target(job_id, actor, query.get("build_key"), wait_sec=wait_sec)
        if isinstance(target, Accepted):
            return target
        marker = await self._last_findings_report(job_id, target)
        items = list(marker["result"]["result_data"]["findings"])
        rules = _codes(query.get("rule"))
        severities = _codes(query.get("severity"))
        kinds = _codes(query.get("finding_kind") or query.get("kind"))
        if rules is not None:
            items = [item for item in items if item["code"] in rules]
        if severities is not None:
            items = [item for item in items if item["severity"] in severities]
        if kinds is not None:
            items = [item for item in items if item.get("finding_kind") in kinds]
        if query.get("concept"):
            bound = await self._bound_keys(job_id, target, marker.get("derive_key"), {str(query["concept"])})
            items = [item for item in items if item.get("binding_key") in bound]
        page, token = _page(
            items,
            key="fingerprint",
            page_size=_page_size(query.get("page_size")),
            page_token=query.get("page_token"),
        )
        return {
            "items": page,
            "next_page_token": token,
            "analysis_id": marker["analysis_id"],
            "build_key": target.build,
            "state_seq": target.head.state_seq,
            "is_latest": target.is_latest,
            "warnings": [{"code": "freshness_unknown", "params": {}}] if target.fresh else [],
        }

    async def _bound_keys(self, job_id: str, target: Target, derive: str | None, concepts: set[str]) -> set[str]:
        """Привязки той сборки и того состояния, на которых шёл аудит."""

        if not derive:
            raise InvalidArgument(
                "фильтр по понятиям: у сборки нет производного состояния на этом state_seq",
                extra={"build_key": target.build, "state_seq": target.head.state_seq},
            )
        pinned = Head(build_key=target.build, state_seq=target.head.state_seq, derive_key=derive, versions={})
        bindings = await self.service._dataset_rows(job_id, pinned, "bindings")
        return {row["binding_key"] for row in bindings if declared_concept(row) in concepts}

    async def finding(self, job_id: str, print_: str, actor: Actor, query: dict, *, wait_sec: float):
        from finance_analysis.application.service import Accepted

        check_fingerprint(print_)
        target = await self._target(job_id, actor, query.get("build_key"), wait_sec=wait_sec)
        if isinstance(target, Accepted):
            return target
        marker = await self._last_findings_report(job_id, target)
        found = next(
            (item for item in marker["result"]["result_data"]["findings"] if item["fingerprint"] == print_),
            None,
        )
        if found is None:
            raise NotFound("находка не найдена в последнем отчёте с находками")
        data = await self._input(job_id, target, frozenset({"links"}))
        rule = self.rules.get(found["code"])
        locations = [Location(**item) for item in found["locations"]]
        direction = query.get("direction") or "precedents"
        if direction not in {"precedents", "dependents"}:
            raise InvalidArgument("direction: precedents или dependents")
        depth = _trace_depth(query.get("depth"), found)
        trace = await self._trace(job_id, target, data, locations, direction=direction, depth=depth)
        return {
            "finding": found,
            "analysis_id": marker["analysis_id"],
            "build_key": target.build,
            "state_seq": target.head.state_seq,
            "is_latest": target.is_latest,
            "rule": rule.describe() if rule else None,
            "explanation": {
                "title": rule.title if rule else found["code"],
                "basis": found.get("basis") or [],
                "params": found.get("params") or {},
                "text": found.get("explanation")
                if isinstance(found.get("explanation"), str)
                else template_text(found["code"], found.get("params"), rule.title if rule else None),
            },
            "citations": _finding_citations(data, locations, found.get("params") or {}),
            "trace": trace,
        }

    async def _trace(self, job_id, target: Target, data: AuditInput, locations, *, direction: str, depth: int) -> dict:
        """Цепочка ячеек находки — trace builder (R5, §2.1), кэш Redis по `summary_etag`.

        Если builder не отвечает или публикация пересобирается, цепочка строится
        на один уровень по `graph_links` сборки и помечается `source: graph_links`.
        """

        origins = [item.cell_id for item in locations if item.cell_id][:TRACE_CELLS]
        etag = (target.manifest.get("builder_ref") or {}).get("summary_etag") or target.build
        items = []
        try:
            for origin in origins:
                found = await self._builder_trace(job_id, etag, origin, direction, depth)
                if found is None:
                    raise DependencyUnavailable("builder пересобирает публикацию")
                items.append(found)
        except (DependencyUnavailable, NotFound) as exc:
            return {
                "source": "graph_links",
                "direction": "precedents",
                "depth": 1,
                "items": [_chain(data, Location(origin, None, None, None)) for origin in origins],
                "warnings": [{"code": "trace_unavailable", "params": {"detail": str(exc)}}],
                "truncated": len(locations) > len(origins),
            }
        return {
            "source": "builder",
            "direction": direction,
            "depth": depth,
            "items": items,
            "warnings": [],
            "truncated": len(locations) > len(origins),
        }

    async def _builder_trace(self, job_id: str, etag: str, origin: str, direction: str, depth: int) -> dict | None:
        svc = self.service
        digest = sha256_bytes(f"{etag}|{origin}|{direction}|{depth}".encode())[:32]
        key = f"fas:trace:{job_id}:{digest}"
        cached = await svc.support.cache_get(key)
        if cached:
            return json.loads(cached)
        found = await svc.builder.trace(job_id, origin, direction=direction, depth=depth)
        if isinstance(found, ReportNotReady):
            return None
        await svc.support.cache_set(key, _dumps(found), svc.settings.etag_ttl)
        return found


def evidence_matrix() -> tuple[tuple[str, str, str], ...]:
    """Каждая реализация каталожной метрики: evidence_available или evidence_not_supported."""

    import finance_analysis.domain.covenant
    import finance_analysis.domain.cover_metrics
    import finance_analysis.domain.debt_incl_off_balance
    import finance_analysis.domain.housing_cover
    import finance_analysis.domain.metrics
    import finance_analysis.domain.total_debt  # noqa: F401
    from finance_analysis.domain.metric_contract import REGISTRY

    rows = []
    for (metric, formula), item in sorted(REGISTRY.items()):
        if metric not in RATIO_METRICS:
            continue
        version = item.implementation_version or formula
        status = "evidence_available" if (metric, version) in EVIDENCE_AVAILABLE else "evidence_not_supported"
        rows.append((metric, version, status))
    return tuple(rows)


def _bind_definition_hash(evidences, start: int, metric: str, catalog, variant, dscr_variant) -> None:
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

    from finance_analysis.domain.calculation_evidence import seal
    from finance_analysis.domain.execution_contract import compile_definition
    from finance_analysis.domain.metric_contract import REGISTRY, formula_id_of

    if start < 0:
        return
    digests: dict[str, str | None] = {}

    def digest_for(name: str) -> str | None:
        own_variant = dscr_variant if name == "dscr" else (variant if name == metric else None)
        cache_key = f"{name}.{own_variant}" if own_variant else name
        if cache_key in digests:
            return digests[cache_key]
        digest = None
        if catalog:
            record = catalog.get(cache_key) or catalog.get(name)
            if record is not None:
                formula = formula_id_of(name, own_variant, {})
                impl = REGISTRY.get((name, formula))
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
        if item.evidence_id:
            changed[item.evidence_id] = nxt.evidence_id
        evidences[index] = nxt
    if not changed:
        return
    for index in range(start, len(evidences)):
        item = evidences[index]
        if item is None or not item.parent_evidence_ids:
            continue
        parents = tuple(changed.get(parent, parent) for parent in item.parent_evidence_ids)
        if parents == item.parent_evidence_ids:
            continue
        evidences[index] = seal(replace(item, parent_evidence_ids=parents))


def _apply_trace(evidences: list, trace, start: int, metric: str) -> None:
    """След ветви пишется в исходный список, только на улику этой метрики.

    Родитель с другим metric остаётся со своим идентификатором. Срез — новая
    коллекция, замена в ней теряется.
    """

    from dataclasses import replace

    from finance_analysis.domain.calculation_evidence import seal, trace_fields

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
        if getattr(evidence, "metric", None) == "llcr" and evidence.evidence_status == "evidence_available":
            return evidence
    return None


def _unsupported(metric: str, sign_convention: str):
    from finance_analysis.domain.trace_limit import not_supported_evidence

    versions = [version for name, version, status in evidence_matrix() if name == metric and status == "evidence_not_supported"]
    implementation = versions[0] if versions else f"{metric}@1"
    return not_supported_evidence(metric, implementation, sign_convention)


_NULL_ABSENT = ("metrics", "rules", "render", "build_key", "scope")
_TARGET_KEYS = ("cell_id", "row_key", "concept")


def _prepare_analysis_body(body: dict) -> dict:
    """null у необязательных полей и объект target из пустых значений — как отсутствие ключа."""

    prepared = dict(body)
    for key in _NULL_ABSENT:
        if key in prepared and prepared[key] is None:
            del prepared[key]
    target = prepared.get("target")
    if isinstance(target, dict) and not any(target.get(name) for name in _TARGET_KEYS):
        del prepared["target"]
    return prepared


def _full_metrics(body: dict) -> list[str]:
    """Нет ключа — DSCR. Пустой список и null проверяет `_check_metrics`."""

    metrics = body.get("metrics") if "metrics" in body else ["dscr"]
    return _check_metrics(metrics)


def _check_metrics(metrics) -> list[str]:
    if not isinstance(metrics, list) or not metrics:
        raise InvalidArgument("нужен список metrics", extra={"supported": list(RATIO_METRICS)})
    unknown = [item for item in metrics if item not in RATIO_METRICS]
    if unknown:
        raise InvalidArgument("неизвестная метрика", extra={"supported": list(RATIO_METRICS), "metrics": unknown})
    return list(metrics)


def _impact_target(raw) -> dict:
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


def _origins(data: AuditInput, spec: dict) -> list[str]:
    row_key = spec.get("row_key")
    if spec.get("cell_id"):
        cell = str(spec["cell_id"])
        if cell not in data.facts_by_cell and cell not in data.link_cells:
            raise NotFound("ячейка не найдена", extra={"cell_id": cell})
        return [cell]
    if spec.get("concept"):
        primary = _primaries(data.bindings).get(spec["concept"])
        if primary is None:
            raise NotFound("понятие не привязано", extra={"concept": spec["concept"]})
        row_key = primary["row_key"]
    cells: list[str] = []
    for fact in data.facts:
        cell = fact.get("cell_id")
        if fact.get("row_key") == row_key and cell and cell not in cells:
            cells.append(cell)
    if not cells:
        for cell, link in data.link_cells.items():
            if link.row_key == row_key and cell not in cells:
                cells.append(cell)
    if not cells:
        raise NotFound("строка не найдена", extra={"row_key": row_key})
    return cells[:TRACE_CELLS]


async def _dim_rows(svc, job_id: str, pinned) -> list[dict]:
    try:
        return await svc._dataset_rows(job_id, pinned, "dim_row")
    except (NotFound, StopIteration):
        return []


def _with_row_scale(facts: list[dict], rows: list[dict]) -> list[dict]:
    """Масштаб строки нужен коэффициенту: в факте его нет, он лежит в `dim_row`.

    Конкретная единица каталога копируется на факт тем же шагом. Масштаб из
    формулы здесь не подставляется: его наследует обход источников.
    """

    from finance_analysis.application.catalog import load_dimensions
    from finance_analysis.domain.measure import stamp_facts

    return stamp_facts(facts, rows, load_dimensions().units)


def _ratio_rows(got: dict) -> tuple[list[dict], list[dict]]:
    text_rows = []
    citations: dict[str, dict] = {}
    bound = {item["row_key"]: item for item in got["bindings"] if item.get("row_key")}
    for row in got["rows"]:
        value = row.get("value")
        cells = ratio_cells(row, got["facts"], got["bindings"], got["periods"], got["absent"])
        for fact in cells:
            citations.setdefault(fact["cell_id"], _fact_citation(fact, bound.get(fact["row_key"], {})))
        text_rows.append(
            {
                **row,
                "value": _decimal_text(value),
                "value_f": None if value is None else float(value),
                "cell_ids": sorted(fact["cell_id"] for fact in cells),
            }
        )
    return text_rows, [citations[cell] for cell in sorted(citations)]


def _ratio_stored(job_id: str, target: Target, analysis_id: str, head: Head, rows: list[dict]) -> list[dict]:
    stored = []
    for row in rows:
        value = row.get("value")
        stored.append(
            {
                "analysis_id": analysis_id,
                "model_id": job_id,
                "build_key": target.build,
                "state_seq": head.state_seq,
                "glossary_version": head.versions.get("glossary"),
                "metric": row["metric"],
                "axis_id": row["axis_id"],
                "period_id": row["period_id"],
                "period_key_base": row.get("period_key_base"),
                "period_marker": row.get("period_marker"),
                "value": value,
                "value_f": None if value is None else float(value),
                "status": row["status"],
                "reason": row.get("reason"),
                "variant": row.get("variant"),
                "inputs_json": json.dumps(
                    {"metric": row["metric"], **{name: row[name] for name in RATIO_EXTRAS if row.get(name) is not None}},
                    sort_keys=True,
                ),
            }
        )
    return stored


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


def _chain(data: AuditInput, location: Location) -> dict:
    link = data.link_cells.get(location.cell_id or "")
    refs = list(link.refs) if link else []
    precedents = []
    for ref in refs[:32]:
        placed = data.placed(ref)
        cited = _citation(data, placed)
        precedents.append(cited or placed.as_dict())
    return {
        "cell_id": location.cell_id,
        "formula": link.formula if link else None,
        "formula_class": link.formula_class if link else None,
        "precedents": precedents,
        "truncated": len(refs) > 32,
    }
