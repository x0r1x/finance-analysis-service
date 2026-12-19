"""Цитаты строк и находок, включая строки коэффициентов."""

from __future__ import annotations

import json

from finance_analysis.domain.calculation import ratio_cells
from finance_analysis.domain.findings import AuditInput, Finding, Location


def attach_book_rows(envelope: dict, got: dict) -> None:
    """Кладёт цитаты строк книги в результат, только когда список не пуст.

    Пустой список у другого типа и у нерешённого типа ключ не добавляет:
    набор полей этих книг остаётся прежним.
    """

    rows = got.get("book_rows") or []
    if rows:
        envelope["result_data"]["book_rows"] = rows


def decimal_text(value) -> str | None:
    if value is None:
        return None
    text = format(value, "f") if hasattr(value, "as_tuple") else str(value)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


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
        "value": decimal_text(fact.get("value_dec")),
        "value_status": fact.get("value_status"),
        "normalized_value": decimal_text(fact.get("normalized_value")),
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
        "value": decimal_text(fact.get("value_dec")),
        "value_status": fact.get("value_status"),
        "normalized_value": decimal_text(fact.get("normalized_value")),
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


def _finding_citations(
    data: AuditInput, locations: list[Location], params: dict
) -> list[dict]:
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


def citations(data: AuditInput, findings: list[Finding]) -> list[dict]:
    seen: set[str] = set()
    out = []
    for finding in findings:
        for cited in _finding_citations(data, list(finding.locations), finding.params):
            if cited["cell_id"] in seen:
                continue
            seen.add(cited["cell_id"])
            out.append(cited)
    return out


def _finding_row(
    job_id: str, build: str, state_seq: int, analysis_id: str, finding: Finding
) -> dict:
    first = (
        finding.locations[0] if finding.locations else Location(None, None, None, None)
    )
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
        "params_json": json.dumps(
            finding.params, ensure_ascii=False, sort_keys=True, default=str
        ),
        "basis_json": json.dumps(list(finding.basis), ensure_ascii=False),
        "locations_json": json.dumps(
            [item.as_dict() for item in finding.locations], ensure_ascii=False
        ),
        "truncated": finding.truncated,
        "finding_kind": finding.finding_kind,
    }


def ratio_rows(got: dict) -> tuple[list[dict], list[dict]]:
    text_rows = []
    citations: dict[str, dict] = {}
    bound = {item["row_key"]: item for item in got["bindings"] if item.get("row_key")}
    for row in got["rows"]:
        value = row.get("value")
        cells = ratio_cells(
            row, got["facts"], got["bindings"], got["periods"], got["absent"]
        )
        for fact in cells:
            citations.setdefault(
                fact["cell_id"], _fact_citation(fact, bound.get(fact["row_key"], {}))
            )
        text_rows.append(
            {
                **row,
                "value": decimal_text(value),
                "value_f": None if value is None else float(value),
                "cell_ids": sorted(fact["cell_id"] for fact in cells),
            }
        )
    return text_rows, [citations[cell] for cell in sorted(citations)]


citation = _citation
finding_citations = _finding_citations
finding_row = _finding_row
