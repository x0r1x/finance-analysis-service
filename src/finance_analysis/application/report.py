"""Отчёт из сохранённого AnalysisResult. md — шаблон, не контракт (§6.6, решение 27)."""

from __future__ import annotations

import json

from finance_analysis.domain.kernel import NotAcceptable

REPORT_FORMATS = ("json", "md")


def choose_format(fmt: str | None, accept: str | None, allowed: tuple[str, ...]) -> str:
    """`format=` важнее Accept. Пустой format и */*|json — json."""

    if fmt:
        if fmt not in allowed:
            raise NotAcceptable(
                "формат не поддерживается", extra={"formats": list(allowed)}
            )
        return fmt
    header = (accept or "*/*").lower()
    if "text/markdown" in header and "md" in allowed:
        return "md"
    if (
        "application/json" in header
        or "*/*" in header
        or "application/problem+json" in header
    ):
        return "json"
    raise NotAcceptable("формат не поддерживается", extra={"formats": list(allowed)})


def _show(value) -> str:
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return "" if value is None else str(value)


def _lines(title: str, payload: dict) -> list[str]:
    rows = [f"## {title}"]
    for key in sorted(payload):
        rows.append(f"- {key}: {_show(payload[key])}")
    return rows


def render_markdown(result: dict) -> str:
    """Один и тот же result даёт одни и те же байты. Полей вне result нет."""

    lines = [
        f"# {result.get('analysis_id')}",
        "",
        f"status: {result.get('status')}",
        "",
    ]
    lines.extend(_lines("builder_ref", result.get("builder_ref") or {}))
    lines.append("")
    lines.extend(_lines("versions", result.get("versions") or {}))
    text = (result.get("summary") or {}).get("text")
    if text:
        lines.extend(["", "## summary", str(text)])
    data = result.get("result_data") or {}
    ratios = data.get("ratios") or []
    if ratios:
        lines.extend(
            [
                "",
                "## ratios",
                "| metric | period_id | value | status |",
                "| --- | --- | --- | --- |",
            ]
        )
        for row in ratios:
            lines.append(
                f"| {_show(row.get('metric'))} | {_show(row.get('period_id'))} | {_show(row.get('value'))} | {_show(row.get('status'))} |"
            )
        for row in ratios:
            if not row.get("methodology"):
                continue
            lines.append(f"- methodology: {_show(row.get('methodology'))}")
            if row.get("definition"):
                lines.append(f"- definition: {_show(row.get('definition'))}")
            if row.get("variant"):
                lines.append(f"- variant: {_show(row.get('variant'))}")
            if row.get("composition"):
                lines.append(f"- composition: {_show(row.get('composition'))}")
            lines.append(f"- standard: {_show(row.get('standard'))}")
            lines.append(f"- lease_source: {_show(row.get('lease_source'))}")
            if row.get("components"):
                lines.append(f"- components: {_show(row.get('components'))}")
    origin = data.get("formula_origin")
    incomplete = (
        isinstance(origin, dict) and origin.get("physical_lineage_complete") is False
    )
    if isinstance(origin, dict) and (
        origin.get("book") or origin.get("metrics") or incomplete
    ):
        lines.extend(["", "## Происхождение формул"])
        for code, counts in (origin.get("book") or {}).items():
            rendered = ", ".join(
                f"{severity} {count}" for severity, count in counts.items()
            )
            lines.append(f"- {code}: {rendered}")
        for metric in origin.get("metrics") or []:
            lines.append(f"### {metric.get('metric')}")
            lines.append(f"- замыкание: {metric.get('closure')}")
            for item in metric.get("inputs") or []:
                if item.get("confirmed") is False:
                    lines.append(
                        f"- вход {item.get('concept')}: неоднозначен, не подтверждён"
                    )
                else:
                    lines.append(f"- вход {item.get('concept')}: {item.get('source')}")
            for item in metric.get("counts") or []:
                lines.append(
                    f"- {item.get('code')} {item.get('severity')}: {item.get('count')}"
                )
            for row in metric.get("direct") or []:
                cells = ", ".join(
                    f"{cell.get('cell_id')} {cell.get('period_id') or ''} ({', '.join(cell.get('codes') or [])})"
                    for cell in row.get("cells") or []
                )
                lines.append(
                    f"- {row.get('label')} глубина {row.get('depth')}: {cells}"
                )
        lines.append("- цепь: formula_origin.chain")
        if "graph_available" in origin:
            lines.append(
                "- полнота: файл graph_links "
                f"{'загружен' if origin.get('graph_available') else 'не загружен'}, "
                "обрезанных ссылок этой сборки "
                f"{'нет' if origin.get('graph_truncation_free') else 'есть'}. "
                "physical_lineage_complete — только эти две проверки, не разбор каждой зависимости Excel."
            )
        if incomplete and origin.get("note"):
            lines.append(f"- {origin['note']}")
    findings = data.get("findings") or []
    if findings:
        lines.extend(["", "## findings"])
        for item in findings:
            note = item.get("explanation")
            note_text = note if isinstance(note, str) else ""
            lines.append(
                f"- {_show(item.get('code'))} {_show(item.get('fingerprint'))} {note_text}".rstrip()
            )
    impact = data.get("impact")
    if isinstance(impact, dict):
        lines.extend(["", *_lines("impact", impact)])
    return "\n".join(lines) + "\n"


def render_json(result: dict) -> bytes:
    return json.dumps(result, ensure_ascii=False, sort_keys=True, default=str).encode()
