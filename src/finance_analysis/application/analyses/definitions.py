"""Каталоги определений покрытия и составных метрик, варианты DSCR."""

from __future__ import annotations

from finance_analysis.domain.calculation import (
    AVERAGE_STOCK_METRICS,
    STATEMENT_TRACE_METRICS,
)
from finance_analysis.domain.model_types import confirmed_variants


def dscr_variant(catalog, verdict, profile: dict | None = None) -> str | None:
    named = (profile or {}).get("dscr_variant")
    if isinstance(named, str) and named:
        return named
    return confirmed_variants(catalog, verdict).get("dscr")


def _profile_dscr(profile: dict | None):
    from finance_analysis.domain.calculation import profile_dscr_expression

    return profile_dscr_expression(profile)


def coverage_definitions(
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

    from finance_analysis.domain.calculation import (
        CatalogMetricRecord,
        ProfileDscrRecord,
        compile_definition,
        coverage_expression_supported,
        profile_formula,
    )

    found = {}
    profile_for_dscr = None
    raw = profile.get("dscr_definition") if isinstance(profile, dict) else None
    if isinstance(raw, dict):
        expression, window, basis, problem = profile_formula(
            raw, concepts=concepts, money=money, variants=variants
        )
        if (
            problem
            and warnings is not None
            and "dscr" in metrics
            and dscr_variant in {None, "pf"}
        ):
            warnings.append(
                {"code": "dscr_definition_invalid", "params": {"reason": problem}}
            )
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
        elif (
            expression is not None
            and dscr_variant in {None, "pf"}
            and coverage_expression_supported(expression)
        ):
            profile_for_dscr = ProfileDscrRecord(
                expression=expression,
                profile_ref=profile_ref
                if isinstance(profile_ref, str) and profile_ref
                else None,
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


def coverage_catalog(model_types, financial) -> dict:
    """Записи каталога целиком: формула, версия, окно и база. Исполнитель покрытия свой."""

    from finance_analysis.application.model_types import load_coverage_document
    from finance_analysis.domain.calculation import CatalogMetricRecord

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
        formula_id = (
            body.get("formula_id") if isinstance(body.get("formula_id"), str) else None
        )
        version = (
            body.get("definition_version")
            if isinstance(body.get("definition_version"), str)
            else None
        )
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


_COMPOSED_METRICS = (
    frozenset(
        {
            "net_debt_ebitda",
            "escrow_coverage",
            "total_debt_ebitda",
            "debt_off_balance_ebitda",
        }
    )
    | AVERAGE_STOCK_METRICS
    | STATEMENT_TRACE_METRICS
)


def composed_definitions(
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
    from finance_analysis.domain.calculation import (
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
        formula_id = (
            body.get("formula_id") if isinstance(body.get("formula_id"), str) else None
        )
        version = (
            body.get("definition_version")
            if isinstance(body.get("definition_version"), str)
            else None
        )
        indicator = indicators.get(metric)
        window = (
            indicator.window
            if indicator is not None and indicator.window
            else composed[metric].window
        )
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


def _identity_variant_absent(result: dict) -> bool:
    warnings = result.get("warnings") or []
    return (
        result.get("status") == "not_computed"
        and len(warnings) == 1
        and warnings[0].get("code") == "fcf_identity_variant_absent"
    )


def absent_params(metric: str, result: dict) -> dict:
    """Параметры пропуска необязательной метрики.

    Для DSCR в параметры входят конкретные недостающие понятия и фраза,
    которая их называет. Остальные метрики по-прежнему называют только себя.
    """

    params: dict = {"metric": metric}
    if metric != "dscr":
        return params
    names = [str(name) for name in result.get("missing_inputs") or [] if name]
    if not names:
        names = [
            str(item["subject"])
            for item in result.get("needs_input") or []
            if item.get("subject")
        ]
    if not names:
        return params
    params["inputs"] = names
    params["message"] = f"Для расчёта DSCR не хватает понятий: {', '.join(names)}."
    return params


identity_variant_absent = _identity_variant_absent
profile_dscr = _profile_dscr
