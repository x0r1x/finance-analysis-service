"""Слой calculation.

``seal`` в бочке — ``calculation_evidence.seal``. ``resolved_plan.seal`` импортируется глубоким путём.
``net_cash_flow`` в бочке — функция модуля ``cashflow/net_cash_flow.py``. Функция ``cash_flow.net_cash_flow`` импортируется глубоким путём.
Функция ``composed_ratio`` тоже глубоким путём, из пакета ``composed_ratio``: имя пакета затеняет бочку.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .cashflow.cash_flow import COMPANY_IN as COMPANY_IN
    from .cashflow.cash_flow import COMPANY_OUT as COMPANY_OUT
    from .cashflow.cash_flow import label_key as label_key
    from .cashflow.cash_formula import condition_only_refs as condition_only_refs
    from .cashflow.cash_formula import signed_refs as signed_refs
    from .cashflow.free_cash_flow import free_cash_flow as free_cash_flow
    from .cashflow.graphs import MISSING_FACT_UNAVAILABLE as MISSING_FACT_UNAVAILABLE
    from .cashflow.graphs import MISSING_METRIC_UNKNOWN as MISSING_METRIC_UNKNOWN
    from .cashflow.graphs import MISSING_NO_CELL as MISSING_NO_CELL
    from .cashflow.graphs import MISSING_NO_PRIMARY as MISSING_NO_PRIMARY
    from .cashflow.graphs import MISSING_STALE as MISSING_STALE
    from .cashflow.graphs import GraphTraceError as GraphTraceError
    from .cashflow.graphs import MetricTrace as MetricTrace
    from .cashflow.graphs import TraceStep as TraceStep
    from .cashflow.graphs import (
        assemble_metric_trace_response as assemble_metric_trace_response,
    )
    from .cashflow.graphs import (
        assert_graphs_not_collapsed as assert_graphs_not_collapsed,
    )
    from .cashflow.graphs import (
        check_metric_physical_trace as check_metric_physical_trace,
    )
    from .cashflow.graphs import metric_formula_edges as metric_formula_edges
    from .cashflow.graphs import metric_input_edge_id as metric_input_edge_id
    from .cashflow.graphs import physical_edge_id as physical_edge_id
    from .cashflow.graphs import semantic_binding_edge_id as semantic_binding_edge_id
    from .cashflow.graphs import semantic_relation_edge_id as semantic_relation_edge_id
    from .cashflow.graphs import trace_metric as trace_metric
    from .cashflow.graphs import (
        validate_metric_trace_document as validate_metric_trace_document,
    )
    from .cashflow.graphs import validate_metric_traces as validate_metric_traces
    from .cashflow.net_cash_flow import net_cash_flow as net_cash_flow
    from .composed_ratio.fold import (
        STATEMENT_TRACE_METRICS as STATEMENT_TRACE_METRICS,
    )
    from .composed_ratio.gross_margin_pair import eligible as eligible
    from .composed_ratio.gross_margin_pair import perimeter as perimeter
    from .composed_ratio.gross_margin_pair import period_key as period_key
    from .composed_ratio.gross_margin_pair import scenario as scenario
    from .coverage.covenant.bank import bank_icr as bank_icr
    from .coverage.covenant.cash import cash_covenant_dscr as cash_covenant_dscr
    from .coverage.covenant.profile import (
        DEFAULT_DEFINITION_TEXT as DEFAULT_DEFINITION_TEXT,
    )
    from .coverage.covenant.profile import (
        dscr_definition_error as dscr_definition_error,
    )
    from .coverage.covenant.profile import icr_definition_error as icr_definition_error
    from .coverage.covenant.profile import (
        profile_dscr_expression as profile_dscr_expression,
    )
    from .coverage.covenant.profile import profile_formula as profile_formula
    from .coverage.covenant.profile import variant_ids as variant_ids
    from .coverage.covenant.reported import covenant_dscr as covenant_dscr
    from .coverage.covenant.reported import dscr_ocf_covenant as dscr_ocf_covenant
    from .coverage.covenant.select import select_ratio as select_ratio
    from .coverage.engine.cover_metrics import BASES as BASES
    from .coverage.engine.cover_metrics import DIRECTIONS as DIRECTIONS
    from .coverage.engine.cover_metrics import LOAN_LIFE as LOAN_LIFE
    from .coverage.engine.cover_metrics import METRIC_INPUTS as METRIC_INPUTS
    from .coverage.engine.cover_metrics import REDUCED as REDUCED
    from .coverage.engine.cover_metrics import WINDOW_MONTHS as WINDOW_MONTHS
    from .coverage.engine.cover_metrics import add_months as add_months
    from .coverage.engine.cover_metrics import adscr as adscr
    from .coverage.engine.cover_metrics import dscr_reductions as dscr_reductions
    from .coverage.engine.cover_metrics import grain_months as grain_months
    from .coverage.engine.cover_metrics import loan_life_ratio as loan_life_ratio
    from .coverage.engine.cover_metrics import ratio_cells as ratio_cells
    from .coverage.engine.coverage import COVERAGE_TEST_PERIODS as COVERAGE_TEST_PERIODS
    from .coverage.engine.coverage import TEST_PERIODS as TEST_PERIODS
    from .coverage.engine.coverage import (
        is_coverage_test_period as is_coverage_test_period,
    )
    from .coverage.engine.housing_cover import dispatch_cover as dispatch_cover
    from .coverage.engine.housing_cover import housing_cover as housing_cover
    from .coverage.engine.housing_cover import (
        llcr_definition_error as llcr_definition_error,
    )
    from .coverage.engine.housing_cover import scale_error as scale_error
    from .coverage.engine.housing_cover import use_housing_cover as use_housing_cover
    from .coverage.engine.housing_dscr import housing_dscr as housing_dscr
    from .coverage.engine.housing_dscr import (
        interest_addback_error as interest_addback_error,
    )
    from .coverage.engine.housing_dscr import profile_flag_error as profile_flag_error
    from .coverage.engine.icr_lease import (
        lease_interest_coverage as lease_interest_coverage,
    )
    from .coverage.engine.metrics import HUMAN_SOURCES as HUMAN_SOURCES
    from .coverage.engine.metrics import (
        INTEREST_BASIS_FALLBACK as INTEREST_BASIS_FALLBACK,
    )
    from .coverage.engine.metrics import MIXED_BASIS as MIXED_BASIS
    from .coverage.engine.metrics import PARTIAL_DENOMINATOR as PARTIAL_DENOMINATOR
    from .coverage.engine.metrics import RATIO as RATIO
    from .coverage.engine.metrics import SCALE_UNCONFIRMED as SCALE_UNCONFIRMED
    from .coverage.engine.metrics import absent_concepts as absent_concepts
    from .coverage.engine.metrics import aligned_keys as aligned_keys
    from .coverage.engine.metrics import calculate_coverage as calculate_coverage
    from .coverage.engine.metrics import calculate_dscr_pf as calculate_dscr_pf
    from .coverage.engine.metrics import confirm_paid_interest as confirm_paid_interest
    from .coverage.engine.metrics import (
        coverage_expression_supported as coverage_expression_supported,
    )
    from .coverage.engine.metrics import (
        coverage_from_definition as coverage_from_definition,
    )
    from .coverage.engine.metrics import coverage_ratio as coverage_ratio
    from .coverage.engine.metrics import dscr_pf as dscr_pf
    from .coverage.engine.metrics import ebitda_definition as ebitda_definition
    from .coverage.engine.metrics import (
        ebitda_definition_error as ebitda_definition_error,
    )
    from .coverage.engine.metrics import methodology_block as methodology_block
    from .coverage.engine.metrics import quantize_ratio as quantize_ratio
    from .debt.debt_incl_off_balance import (
        debt_incl_off_balance as debt_incl_off_balance,
    )
    from .debt.total_debt import debt_standard_error as debt_standard_error
    from .debt.total_debt import (
        operating_lease_flag_error as operating_lease_flag_error,
    )
    from .debt.total_debt import total_debt_result as total_debt_result
    from .evidence.actor import classify_actor as classify_actor
    from .evidence.actor import confirmation_of as confirmation_of
    from .evidence.actor import trace_actor_fields as trace_actor_fields
    from .evidence.calculation_evidence import BasisSide as BasisSide
    from .evidence.calculation_evidence import (
        CalculationEvidence as CalculationEvidence,
    )
    from .evidence.calculation_evidence import CalculationOutcome as CalculationOutcome
    from .evidence.calculation_evidence import EvidenceBook as EvidenceBook
    from .evidence.calculation_evidence import FactObservation as FactObservation
    from .evidence.calculation_evidence import FactUse as FactUse
    from .evidence.calculation_evidence import PeriodResult as PeriodResult
    from .evidence.calculation_evidence import TransformationStep as TransformationStep
    from .evidence.calculation_evidence import seal as seal
    from .evidence.calculation_evidence import trace_fields as trace_fields
    from .evidence.formula_origin import origin_view as origin_view
    from .evidence.formula_shape import normalize as normalize
    from .evidence.formula_shape import row_shapes as row_shapes
    from .evidence.formula_shape import series_kind as series_kind
    from .evidence.formulas import FormulaFacts as FormulaFacts
    from .evidence.formulas import analyze as analyze
    from .evidence.measure import concrete_unit as concrete_unit
    from .evidence.measure import dependency_measure as dependency_measure
    from .evidence.measure import metadata_factor as metadata_factor
    from .evidence.measure import stamp_facts as stamp_facts
    from .evidence.trace_limit import OBJECT_BYTE_LIMIT as OBJECT_BYTE_LIMIT
    from .evidence.trace_limit import TRACE_LIMIT as TRACE_LIMIT
    from .evidence.trace_limit import TraceLimitError as TraceLimitError
    from .evidence.trace_limit import check_retention_name as check_retention_name
    from .evidence.trace_limit import fit_object as fit_object
    from .evidence.trace_limit import guard_traces as guard_traces
    from .evidence.trace_limit import limit_trace as limit_trace
    from .evidence.trace_limit import not_supported_evidence as not_supported_evidence
    from .evidence.trace_limit import retention_policy as retention_policy
    from .evidence.trace_limit import view_from_evidence as view_from_evidence
    from .plan.execution_branches import DSCR_MIN as DSCR_MIN
    from .plan.execution_branches import ESCROW as ESCROW
    from .plan.execution_branches import branch_for as branch_for
    from .plan.execution_branches import claim as claim
    from .plan.execution_branches import housing_branch as housing_branch
    from .plan.execution_branches import note_fact as note_fact
    from .plan.execution_branches import refuse_definition as refuse_definition
    from .plan.execution_branches import run_branch as run_branch
    from .plan.execution_branches import take_trace as take_trace
    from .plan.execution_branches import use_branch as use_branch
    from .plan.execution_contract import CatalogMetricRecord as CatalogMetricRecord
    from .plan.execution_contract import (
        ExecutionBranchDefinition as ExecutionBranchDefinition,
    )
    from .plan.execution_contract import (
        ExecutionContractError as ExecutionContractError,
    )
    from .plan.execution_contract import ExecutionTrace as ExecutionTrace
    from .plan.execution_contract import (
        MetricExecutionContext as MetricExecutionContext,
    )
    from .plan.execution_contract import ProfileDscrRecord as ProfileDscrRecord
    from .plan.execution_contract import ResolvedFormulaSlot as ResolvedFormulaSlot
    from .plan.execution_contract import compile_definition as compile_definition
    from .plan.execution_contract import execute_bound as execute_bound
    from .plan.execution_contract import read_input as read_input
    from .plan.execution_contract import slots_for as slots_for
    from .plan.execution_contract import trace_for as trace_for
    from .plan.metric_contract import REGISTRY as REGISTRY
    from .plan.metric_contract import BoundInputs as BoundInputs
    from .plan.metric_contract import DuplicateImplementation as DuplicateImplementation
    from .plan.metric_contract import Implementation as Implementation
    from .plan.metric_contract import (
        ImplementationContractError as ImplementationContractError,
    )
    from .plan.metric_contract import Mode as Mode
    from .plan.metric_contract import UndeclaredInput as UndeclaredInput
    from .plan.metric_contract import check_registry as check_registry
    from .plan.metric_contract import composition_concepts as composition_concepts
    from .plan.metric_contract import dynamic_names as dynamic_names
    from .plan.metric_contract import formula_id_of as formula_id_of
    from .plan.metric_contract import implements as implements
    from .plan.metric_contract import load_implementations as load_implementations
    from .plan.metric_contract import (
        profile_definition_problems as profile_definition_problems,
    )
    from .plan.metric_contract import (
        profile_formula_definitions as profile_formula_definitions,
    )
    from .plan.metric_dispatch import CALCULATION_EXECUTORS as CALCULATION_EXECUTORS
    from .plan.metric_dispatch import AdscrExecutor as AdscrExecutor
    from .plan.metric_dispatch import CalculationRequest as CalculationRequest
    from .plan.metric_dispatch import LoanLifeExecutor as LoanLifeExecutor
    from .plan.metric_dispatch import ReducedExecutor as ReducedExecutor
    from .plan.metric_dispatch import SelectRatioExecutor as SelectRatioExecutor
    from .plan.metric_dispatch import route_for as route_for
    from .plan.metric_dispatch import run_calculation as run_calculation
    from .plan.resolved_plan import AppliedFallback as AppliedFallback
    from .plan.resolved_plan import DiagnosticCandidate as DiagnosticCandidate
    from .plan.resolved_plan import LineageRow as LineageRow
    from .plan.resolved_plan import NeedsInput as NeedsInput
    from .plan.resolved_plan import PlanWarning as PlanWarning
    from .plan.resolved_plan import ResolvedInput as ResolvedInput
    from .plan.resolved_plan import bindings_for_plan as bindings_for_plan
    from .plan.resolved_plan import bound_rows as bound_rows
    from .plan.resolved_plan import content_digest as content_digest
    from .plan.resolved_plan import hashed_body as hashed_body
    from .plan.resolved_plan import recover_row as recover_row
    from .plan.semantic_input import AVERAGE_STOCK_METRICS as AVERAGE_STOCK_METRICS
    from .plan.semantic_input import plans_for as plans_for
    from .plan.semantic_input import resolve_metric_plan as resolve_metric_plan
    from .plan.semantic_input import resolve_semantic_inputs as resolve_semantic_inputs
    from .returns import fcf_identity as fcf_identity
    from .returns import project_return as project_return

__all__ = (
    "AVERAGE_STOCK_METRICS",
    "BASES",
    "CALCULATION_EXECUTORS",
    "COMPANY_IN",
    "COMPANY_OUT",
    "COVERAGE_TEST_PERIODS",
    "DEFAULT_DEFINITION_TEXT",
    "DIRECTIONS",
    "DSCR_MIN",
    "ESCROW",
    "HUMAN_SOURCES",
    "INTEREST_BASIS_FALLBACK",
    "LOAN_LIFE",
    "METRIC_INPUTS",
    "MISSING_FACT_UNAVAILABLE",
    "MISSING_METRIC_UNKNOWN",
    "MISSING_NO_CELL",
    "MISSING_NO_PRIMARY",
    "MISSING_STALE",
    "MIXED_BASIS",
    "OBJECT_BYTE_LIMIT",
    "PARTIAL_DENOMINATOR",
    "RATIO",
    "REDUCED",
    "REGISTRY",
    "SCALE_UNCONFIRMED",
    "STATEMENT_TRACE_METRICS",
    "TEST_PERIODS",
    "TRACE_LIMIT",
    "WINDOW_MONTHS",
    "AdscrExecutor",
    "AppliedFallback",
    "BasisSide",
    "BoundInputs",
    "CalculationEvidence",
    "CalculationOutcome",
    "CalculationRequest",
    "CatalogMetricRecord",
    "DiagnosticCandidate",
    "DuplicateImplementation",
    "EvidenceBook",
    "ExecutionBranchDefinition",
    "ExecutionContractError",
    "ExecutionTrace",
    "FactObservation",
    "FactUse",
    "FormulaFacts",
    "GraphTraceError",
    "Implementation",
    "ImplementationContractError",
    "LineageRow",
    "LoanLifeExecutor",
    "MetricExecutionContext",
    "MetricTrace",
    "Mode",
    "NeedsInput",
    "PeriodResult",
    "PlanWarning",
    "ProfileDscrRecord",
    "ReducedExecutor",
    "ResolvedFormulaSlot",
    "ResolvedInput",
    "SelectRatioExecutor",
    "TraceLimitError",
    "TraceStep",
    "TransformationStep",
    "UndeclaredInput",
    "absent_concepts",
    "add_months",
    "adscr",
    "aligned_keys",
    "analyze",
    "assemble_metric_trace_response",
    "assert_graphs_not_collapsed",
    "bank_icr",
    "bindings_for_plan",
    "bound_rows",
    "branch_for",
    "calculate_coverage",
    "calculate_dscr_pf",
    "cash_covenant_dscr",
    "check_metric_physical_trace",
    "check_registry",
    "check_retention_name",
    "claim",
    "classify_actor",
    "compile_definition",
    "composition_concepts",
    "concrete_unit",
    "condition_only_refs",
    "confirm_paid_interest",
    "confirmation_of",
    "content_digest",
    "covenant_dscr",
    "coverage_expression_supported",
    "coverage_from_definition",
    "coverage_ratio",
    "debt_incl_off_balance",
    "debt_standard_error",
    "dependency_measure",
    "dispatch_cover",
    "dscr_definition_error",
    "dscr_ocf_covenant",
    "dscr_pf",
    "dscr_reductions",
    "dynamic_names",
    "ebitda_definition",
    "ebitda_definition_error",
    "eligible",
    "execute_bound",
    "fcf_identity",
    "fit_object",
    "formula_id_of",
    "free_cash_flow",
    "grain_months",
    "guard_traces",
    "hashed_body",
    "housing_branch",
    "housing_cover",
    "housing_dscr",
    "icr_definition_error",
    "implements",
    "interest_addback_error",
    "is_coverage_test_period",
    "label_key",
    "lease_interest_coverage",
    "limit_trace",
    "llcr_definition_error",
    "load_implementations",
    "loan_life_ratio",
    "metadata_factor",
    "methodology_block",
    "metric_formula_edges",
    "metric_input_edge_id",
    "net_cash_flow",
    "normalize",
    "not_supported_evidence",
    "note_fact",
    "operating_lease_flag_error",
    "origin_view",
    "perimeter",
    "period_key",
    "physical_edge_id",
    "plans_for",
    "profile_definition_problems",
    "profile_dscr_expression",
    "profile_flag_error",
    "profile_formula",
    "profile_formula_definitions",
    "project_return",
    "quantize_ratio",
    "ratio_cells",
    "read_input",
    "recover_row",
    "refuse_definition",
    "resolve_metric_plan",
    "resolve_semantic_inputs",
    "retention_policy",
    "route_for",
    "row_shapes",
    "run_branch",
    "run_calculation",
    "scale_error",
    "scenario",
    "seal",
    "select_ratio",
    "semantic_binding_edge_id",
    "semantic_relation_edge_id",
    "series_kind",
    "signed_refs",
    "slots_for",
    "stamp_facts",
    "take_trace",
    "total_debt_result",
    "trace_actor_fields",
    "trace_fields",
    "trace_for",
    "trace_metric",
    "use_branch",
    "use_housing_cover",
    "validate_metric_trace_document",
    "validate_metric_traces",
    "variant_ids",
    "view_from_evidence",
)

_EXPORTS = {
    "AdscrExecutor": "plan.metric_dispatch",
    "AppliedFallback": "plan.resolved_plan",
    "BASES": "coverage.engine.cover_metrics",
    "BasisSide": "evidence.calculation_evidence",
    "BoundInputs": "plan.metric_contract",
    "CALCULATION_EXECUTORS": "plan.metric_dispatch",
    "COMPANY_IN": "cashflow.cash_flow",
    "COMPANY_OUT": "cashflow.cash_flow",
    "COVERAGE_TEST_PERIODS": "coverage.engine.coverage",
    "CalculationEvidence": "evidence.calculation_evidence",
    "CalculationOutcome": "evidence.calculation_evidence",
    "CalculationRequest": "plan.metric_dispatch",
    "CatalogMetricRecord": "plan.execution_contract",
    "AVERAGE_STOCK_METRICS": "plan.semantic_input",
    "DEFAULT_DEFINITION_TEXT": "coverage.covenant.profile",
    "DIRECTIONS": "coverage.engine.cover_metrics",
    "DSCR_MIN": "plan.execution_branches",
    "DiagnosticCandidate": "plan.resolved_plan",
    "DuplicateImplementation": "plan.metric_contract",
    "ESCROW": "plan.execution_branches",
    "EvidenceBook": "evidence.calculation_evidence",
    "ExecutionBranchDefinition": "plan.execution_contract",
    "ExecutionContractError": "plan.execution_contract",
    "ExecutionTrace": "plan.execution_contract",
    "FactObservation": "evidence.calculation_evidence",
    "FactUse": "evidence.calculation_evidence",
    "FormulaFacts": "evidence.formulas",
    "GraphTraceError": "cashflow.graphs",
    "HUMAN_SOURCES": "coverage.engine.metrics",
    "INTEREST_BASIS_FALLBACK": "coverage.engine.metrics",
    "Implementation": "plan.metric_contract",
    "ImplementationContractError": "plan.metric_contract",
    "LOAN_LIFE": "coverage.engine.cover_metrics",
    "LineageRow": "plan.resolved_plan",
    "LoanLifeExecutor": "plan.metric_dispatch",
    "METRIC_INPUTS": "coverage.engine.cover_metrics",
    "MISSING_FACT_UNAVAILABLE": "cashflow.graphs",
    "MISSING_METRIC_UNKNOWN": "cashflow.graphs",
    "MISSING_NO_CELL": "cashflow.graphs",
    "MISSING_NO_PRIMARY": "cashflow.graphs",
    "MISSING_STALE": "cashflow.graphs",
    "MIXED_BASIS": "coverage.engine.metrics",
    "MetricExecutionContext": "plan.execution_contract",
    "MetricTrace": "cashflow.graphs",
    "Mode": "plan.metric_contract",
    "NeedsInput": "plan.resolved_plan",
    "OBJECT_BYTE_LIMIT": "evidence.trace_limit",
    "PARTIAL_DENOMINATOR": "coverage.engine.metrics",
    "PeriodResult": "evidence.calculation_evidence",
    "PlanWarning": "plan.resolved_plan",
    "ProfileDscrRecord": "plan.execution_contract",
    "RATIO": "coverage.engine.metrics",
    "REDUCED": "coverage.engine.cover_metrics",
    "REGISTRY": "plan.metric_contract",
    "ReducedExecutor": "plan.metric_dispatch",
    "ResolvedFormulaSlot": "plan.execution_contract",
    "ResolvedInput": "plan.resolved_plan",
    "SCALE_UNCONFIRMED": "coverage.engine.metrics",
    "STATEMENT_TRACE_METRICS": "composed_ratio.fold",
    "SelectRatioExecutor": "plan.metric_dispatch",
    "TEST_PERIODS": "coverage.engine.coverage",
    "TRACE_LIMIT": "evidence.trace_limit",
    "TraceLimitError": "evidence.trace_limit",
    "TraceStep": "cashflow.graphs",
    "TransformationStep": "evidence.calculation_evidence",
    "UndeclaredInput": "plan.metric_contract",
    "WINDOW_MONTHS": "coverage.engine.cover_metrics",
    "absent_concepts": "coverage.engine.metrics",
    "add_months": "coverage.engine.cover_metrics",
    "adscr": "coverage.engine.cover_metrics",
    "aligned_keys": "coverage.engine.metrics",
    "analyze": "evidence.formulas",
    "assemble_metric_trace_response": "cashflow.graphs",
    "assert_graphs_not_collapsed": "cashflow.graphs",
    "bank_icr": "coverage.covenant.bank",
    "bindings_for_plan": "plan.resolved_plan",
    "bound_rows": "plan.resolved_plan",
    "branch_for": "plan.execution_branches",
    "calculate_coverage": "coverage.engine.metrics",
    "calculate_dscr_pf": "coverage.engine.metrics",
    "cash_covenant_dscr": "coverage.covenant.cash",
    "check_metric_physical_trace": "cashflow.graphs",
    "check_registry": "plan.metric_contract",
    "check_retention_name": "evidence.trace_limit",
    "claim": "plan.execution_branches",
    "classify_actor": "evidence.actor",
    "compile_definition": "plan.execution_contract",
    "composition_concepts": "plan.metric_contract",
    "concrete_unit": "evidence.measure",
    "condition_only_refs": "cashflow.cash_formula",
    "confirm_paid_interest": "coverage.engine.metrics",
    "confirmation_of": "evidence.actor",
    "content_digest": "plan.resolved_plan",
    "covenant_dscr": "coverage.covenant.reported",
    "coverage_expression_supported": "coverage.engine.metrics",
    "coverage_from_definition": "coverage.engine.metrics",
    "coverage_ratio": "coverage.engine.metrics",
    "debt_incl_off_balance": "debt.debt_incl_off_balance",
    "debt_standard_error": "debt.total_debt",
    "dependency_measure": "evidence.measure",
    "dispatch_cover": "coverage.engine.housing_cover",
    "dscr_definition_error": "coverage.covenant.profile",
    "dscr_ocf_covenant": "coverage.covenant.reported",
    "dscr_pf": "coverage.engine.metrics",
    "dscr_reductions": "coverage.engine.cover_metrics",
    "dynamic_names": "plan.metric_contract",
    "ebitda_definition": "coverage.engine.metrics",
    "ebitda_definition_error": "coverage.engine.metrics",
    "eligible": "composed_ratio.gross_margin_pair",
    "execute_bound": "plan.execution_contract",
    "fcf_identity": "returns",
    "fit_object": "evidence.trace_limit",
    "formula_id_of": "plan.metric_contract",
    "free_cash_flow": "cashflow.free_cash_flow",
    "grain_months": "coverage.engine.cover_metrics",
    "guard_traces": "evidence.trace_limit",
    "hashed_body": "plan.resolved_plan",
    "housing_branch": "plan.execution_branches",
    "housing_cover": "coverage.engine.housing_cover",
    "housing_dscr": "coverage.engine.housing_dscr",
    "icr_definition_error": "coverage.covenant.profile",
    "implements": "plan.metric_contract",
    "interest_addback_error": "coverage.engine.housing_dscr",
    "is_coverage_test_period": "coverage.engine.coverage",
    "label_key": "cashflow.cash_flow",
    "lease_interest_coverage": "coverage.engine.icr_lease",
    "limit_trace": "evidence.trace_limit",
    "llcr_definition_error": "coverage.engine.housing_cover",
    "load_implementations": "plan.metric_contract",
    "loan_life_ratio": "coverage.engine.cover_metrics",
    "metadata_factor": "evidence.measure",
    "methodology_block": "coverage.engine.metrics",
    "metric_formula_edges": "cashflow.graphs",
    "metric_input_edge_id": "cashflow.graphs",
    "net_cash_flow": "cashflow.net_cash_flow",
    "normalize": "evidence.formula_shape",
    "not_supported_evidence": "evidence.trace_limit",
    "note_fact": "plan.execution_branches",
    "operating_lease_flag_error": "debt.total_debt",
    "origin_view": "evidence.formula_origin",
    "perimeter": "composed_ratio.gross_margin_pair",
    "period_key": "composed_ratio.gross_margin_pair",
    "physical_edge_id": "cashflow.graphs",
    "plans_for": "plan.semantic_input",
    "profile_definition_problems": "plan.metric_contract",
    "profile_dscr_expression": "coverage.covenant.profile",
    "profile_flag_error": "coverage.engine.housing_dscr",
    "profile_formula": "coverage.covenant.profile",
    "profile_formula_definitions": "plan.metric_contract",
    "project_return": "returns",
    "quantize_ratio": "coverage.engine.metrics",
    "ratio_cells": "coverage.engine.cover_metrics",
    "read_input": "plan.execution_contract",
    "recover_row": "plan.resolved_plan",
    "refuse_definition": "plan.execution_branches",
    "resolve_metric_plan": "plan.semantic_input",
    "resolve_semantic_inputs": "plan.semantic_input",
    "retention_policy": "evidence.trace_limit",
    "route_for": "plan.metric_dispatch",
    "row_shapes": "evidence.formula_shape",
    "run_branch": "plan.execution_branches",
    "run_calculation": "plan.metric_dispatch",
    "scale_error": "coverage.engine.housing_cover",
    "scenario": "composed_ratio.gross_margin_pair",
    "seal": "evidence.calculation_evidence",
    "select_ratio": "coverage.covenant.select",
    "variant_ids": "coverage.covenant.profile",
    "semantic_binding_edge_id": "cashflow.graphs",
    "semantic_relation_edge_id": "cashflow.graphs",
    "series_kind": "evidence.formula_shape",
    "signed_refs": "cashflow.cash_formula",
    "slots_for": "plan.execution_contract",
    "stamp_facts": "evidence.measure",
    "take_trace": "plan.execution_branches",
    "total_debt_result": "debt.total_debt",
    "trace_actor_fields": "evidence.actor",
    "trace_fields": "evidence.calculation_evidence",
    "trace_for": "plan.execution_contract",
    "trace_metric": "cashflow.graphs",
    "use_branch": "plan.execution_branches",
    "use_housing_cover": "coverage.engine.housing_cover",
    "validate_metric_trace_document": "cashflow.graphs",
    "validate_metric_traces": "cashflow.graphs",
    "view_from_evidence": "evidence.trace_limit",
}


def __getattr__(name: str):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"{__name__}.{module_name}")
    return getattr(module, name)


def __dir__() -> list[str]:
    return sorted(__all__)
