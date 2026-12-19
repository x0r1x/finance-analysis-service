"""Слой catalog. Каталог показателей, семантическая модель и published parquet."""

from __future__ import annotations

import importlib

__all__ = (
    "HEAD_KEY",
    "INDICATOR_STATUSES",
    "WINDOWS",
    "FinancialModelCatalog",
    "Indicator",
    "IndicatorFormula",
    "IndicatorInputs",
    "ModelTypeUse",
    "PublishedParquetError",
    "assert_columns_append_only",
    "assert_published_contract",
    "build_financial_catalog",
    "catalog_version_for",
    "check_additive_evolution",
    "check_index_matches_schemas",
    "check_no_forbidden_writers",
    "check_p5_required_keys",
    "contract_label",
    "contract_version",
    "dumps_manifest",
    "formula_from_expression",
    "head_body",
    "is_committed_readable",
    "live_components",
    "load_published_contract",
    "manifest_body",
    "parse_marker_files",
    "refuse_list_before_marker",
    "result_unit",
    "rules_stamp",
    "schema_file_names",
    "semantic_model_components",
    "semantic_model_key",
    "semantic_model_version_for",
    "should_advance_head",
    "stamp_path",
    "validate_catalog_schema",
    "validate_financial_catalog_integrity",
    "validate_indicator_records",
    "validate_manifest",
    "verify_committed_files",
)

_EXPORTS = {
    "FinancialModelCatalog": "financial_catalog",
    "HEAD_KEY": "semantic_model",
    "INDICATOR_STATUSES": "financial_catalog",
    "Indicator": "financial_catalog",
    "IndicatorFormula": "financial_catalog",
    "IndicatorInputs": "financial_catalog",
    "ModelTypeUse": "financial_catalog",
    "PublishedParquetError": "published_parquet",
    "WINDOWS": "financial_catalog",
    "assert_columns_append_only": "published_parquet",
    "assert_published_contract": "published_parquet",
    "build_financial_catalog": "financial_catalog",
    "catalog_version_for": "financial_catalog",
    "check_additive_evolution": "published_parquet",
    "check_index_matches_schemas": "published_parquet",
    "check_no_forbidden_writers": "published_parquet",
    "check_p5_required_keys": "published_parquet",
    "contract_label": "published_parquet",
    "contract_version": "published_parquet",
    "dumps_manifest": "semantic_model",
    "formula_from_expression": "financial_catalog",
    "head_body": "semantic_model",
    "is_committed_readable": "published_parquet",
    "live_components": "semantic_model",
    "load_published_contract": "published_parquet",
    "manifest_body": "semantic_model",
    "parse_marker_files": "published_parquet",
    "refuse_list_before_marker": "published_parquet",
    "result_unit": "financial_catalog",
    "rules_stamp": "semantic_model",
    "schema_file_names": "published_parquet",
    "semantic_model_components": "semantic_model",
    "semantic_model_key": "semantic_model",
    "semantic_model_version_for": "semantic_model",
    "should_advance_head": "semantic_model",
    "stamp_path": "semantic_model",
    "validate_catalog_schema": "financial_catalog",
    "validate_financial_catalog_integrity": "financial_catalog",
    "validate_indicator_records": "financial_catalog",
    "validate_manifest": "semantic_model",
    "verify_committed_files": "published_parquet",
}


_ALIASES: dict[str, str] = {}


def __getattr__(name: str):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"{__name__}.{module_name}")
    return getattr(module, _ALIASES.get(name, name))


def __dir__() -> list[str]:
    return sorted(__all__)
