"""Проекция снимка builder в строки звезды (§4.3, §4.4, §4.8)."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal

from finance_analysis.application.row_shift import (
    conflicting_code,
    move_address,
    occupied_by_duplicate,
    retain_codes,
    retain_competing_codes,
    shifted_binding_keys,
)
from finance_analysis.application.sheet_roles import load_sheet_roles
from finance_analysis.domain.book import (
    SnapshotAxis,
    SnapshotPeriod,
    SnapshotSeries,
    WorkbookSnapshot,
    binding_key,
    cell_id,
    norm,
    parse_decimal_text,
    sha256_bytes,
)
from finance_analysis.domain.kernel import fold, resolve_currencies
from finance_analysis.domain.mapping import assign_rows, verify_numeric
from finance_analysis.domain.periods import (
    PHASES,
    accumulated_quarter_sources,
    exclusion,
    expand_ref,
    facts_by_row,
    infer_row,
    label_features,
    marker_class,
    phase_targets,
    resolve_period_dates,
    series_is_empty,
    split_period_key,
)


def _text(value: str | None) -> str | None:
    if value is None:
        return None
    return str(value)


def binding_evidence(snapshot: WorkbookSnapshot) -> dict:
    # A builder may reclassify a populated observation as a local unit.
    # Persist only its address and cache fingerprint, never the cache itself.
    units = {}
    labels: dict[str, dict[str, int]] = {}
    for row in snapshot.rows:
        if row.label_col and row.label_col > 0:
            labels.setdefault(row.sheet, {})[row.block_id] = row.label_col
        if (
            row.unit_cell
            and not row.axisless
            and not any(
                status in {"cached", "zero_explicit"}
                and value is not None
                and value.strip()
                for series in row.series
                for value, status in zip(
                    series.values, series.value_statuses, strict=False
                )
            )
            and any(
                s.axis_id in snapshot.axes and snapshot.axes[s.axis_id].periods
                for s in row.series
            )
        ):
            col, raw = row.unit_cell
            units[row.row_key] = [
                cell_id(row.sheet, col, row.row),
                sha256_bytes(raw.encode()),
            ]
    return {"labels": labels, "units": units}


def _sources(facts):
    by_row: defaultdict[str, dict[str, str]] = defaultdict(dict)
    for fact in facts:
        raw = fact.get("value_raw")
        if (
            fact.get("cell_id")
            and fact.get("value_status") in {"cached", "zero_explicit"}
            and raw is not None
            and raw.strip()
        ):
            by_row[fact["row_key"]][fact["cell_id"]] = raw
    return by_row


def _same_source(before, after, old_unit, new_unit, *, verify_values):
    if before and after:
        if not verify_values:
            return not before.keys().isdisjoint(after)
        common = before.keys() & after.keys()
        return bool(common) and all(before[cell] == after[cell] for cell in common)
    # Metadata cannot link two populated panels or bridge distinct sources.
    if not before and not after:
        return False
    cells, unit = (before, new_unit) if before else (after, old_unit)
    if not unit or len(cells) != 1:
        return False
    cell, raw = next(iter(cells.items()))
    return unit == [cell, sha256_bytes(raw.encode())]


def _issue_binding_key(row, path, build, occurrences, reserved):
    family = binding_key(row.sheet, path, row.label, 0)
    while True:
        occurrence = occurrences[family]
        occurrences[family] += 1
        key = binding_key(row.sheet, path, row.label, occurrence, issued_in=build)
        if key not in reserved:
            reserved.add(key)
            return key


def _binding_keys(
    snapshot,
    previous,
    reserved_keys,
    previous_facts,
    facts,
    previous_evidence,
    build,
    evidence,
    binding_sources,
    same_publication,
    ambiguous,
):
    # Within a job the workbook bytes are unchanged. A new parser can
    # reorder equal paths, move a row to another section or replace an axis.
    # Carry over a key only for an unambiguous physical row and label.
    def anchor(sheet, row, label):
        return sheet, row, norm(label or "")

    offset = evidence.get("row_offset", 0)
    units = evidence["units"]
    prior_overlap = (previous_evidence or {}).get("overlap", {})
    previous_units = (previous_evidence or {}).get("units", {})
    labels = (previous_evidence or {}).get("labels", {})
    before = _sources(previous_facts)
    after = _sources(facts) if previous and not same_publication else {}
    prior: defaultdict[tuple[str, int, str], dict[str, dict]] = defaultdict(dict)
    for old in previous:
        place = anchor(old["sheet"], old["row_num"], old["label"])
        prior[place][old["row_key"]] = old
    counts = Counter(anchor(r.sheet, r.row, r.label) for r in snapshot.rows)
    # A surviving address can also keep its row key after a duplicate
    # disappears. Only then does a changed cache cast doubt on a stable key.
    lost = {(sheet, label) for sheet, _, label in prior.keys() - counts.keys()}
    old_keys = Counter(r["binding_key"] for r in previous)
    reserved = set(old_keys) | reserved_keys
    occurrences: Counter[str] = Counter()
    for row in snapshot.rows:
        path = list(row.label_path)
        place = anchor(row.sheet, row.row, row.label)
        candidates = prior[place]
        # Side-by-side panels can repeat a label on one physical line.
        # In that case require an exact row key within the same anchor.
        old_key = row.row_key
        if len(candidates) == counts[place] == 1:
            old_key = next(iter(candidates))
        old = candidates.get(old_key)
        bkey = (
            old["binding_key"]
            if old and not conflicting_code(old, row.line_code, binding_sources)
            else None
        )
        old_cells = before.get(old_key)
        new_cells = after.get(row.row_key)
        label_col = labels.get(row.sheet, {}).get(old["block_id"]) if old else None
        overlap = binding_sources.get(bkey) or prior_overlap.get(old_key)
        if overlap and old_cells:
            allowed = {move_address(c, offset) for c in overlap}
            old_cells = {c: old_cells[c] for c in allowed if c in old_cells}
        if same_publication:
            # Same strong ETag: this is a projection upgrade of the exact
            # same builder rows, including unmeasured headings.
            if row.row_key != old_key:
                bkey = None
        elif row.row_key in ambiguous or (label_col and label_col != row.label_col):
            # A measured cell (or reclassified unit) cannot override a
            # conflicting or lost physical label, even for the same row key.
            bkey = None
        elif bkey and not _same_source(
            old_cells,
            new_cells,
            previous_units.get(old_key),
            units.get(row.row_key),
            verify_values=row.row_key != old_key or (place[0], place[2]) in lost,
        ):
            # A heading can remain a heading. Never use its name to cross
            # between an unmeasured row and a populated one. Legacy builds
            # lack label coordinates, so suspend unverified decisions.
            unchanged = (
                not before.get(old_key)
                and not after.get(row.row_key)
                and old_key == row.row_key
                and row.label
                and old is not None
                and old["label"] == row.label
                and old["block_id"] == row.block_id
                and old["kind"] == row.kind
                and old["label_path_json"] == json.dumps(path, ensure_ascii=False)
            )
            if previous_evidence is None:
                unchanged = unchanged and bkey not in reserved_keys
            else:
                unchanged = (
                    unchanged
                    and label_col
                    and previous_units.get(old_key) == units.get(row.row_key)
                )
            if not unchanged:
                bkey = None
        if bkey and old_keys[bkey] == 1:
            # A key may appear in several immutable builds. Preserve its
            # shared sources on narrowing as well as widening, even when
            # the next activation restores an older, wider projection.
            if overlap:
                binding_sources[bkey] = overlap
            if old_cells and new_cells and old_cells.keys() != new_cells.keys():
                binding_sources[bkey] = sorted(
                    move_address(c, -offset)
                    for c in old_cells.keys() & new_cells.keys()
                )
        else:
            bkey = _issue_binding_key(row, path, build, occurrences, reserved)
        yield bkey


def project(
    snapshot: WorkbookSnapshot,
    *,
    model_id: str,
    build: str,
    previous_rows: list[dict] | None = None,
    previous_facts: list[dict] | None = None,
    previous_evidence: dict | None = None,
    current_evidence: dict | None = None,
    binding_sources: dict[str, list[str]] | None = None,
    same_publication: bool = False,
    initial_publication: bool | None = None,
    retired_keys: frozenset[str] = frozenset(),
    decision_keys: frozenset[str] = frozenset(),
) -> tuple[dict[str, list[dict]], list[dict]]:
    dim_rows: list[dict] = []
    dim_periods: list[dict] = []
    facts: list[dict] = []
    value_sources = {
        link.cell: link.value_source_cell
        for link in snapshot.links
        if link.value_source_cell and link.value_source_cell in link.refs
    }
    seen_periods: set[tuple[str, str]] = set()
    previous_end: dict[str, object] = {}
    copied, warnings = _timeline_flags(snapshot.axes)

    for axis in snapshot.axes.values():
        for period in sorted(axis.periods, key=lambda item: item.index):
            base, marker = split_period_key(period.period_key)
            if axis.axis_kind == "params":
                start, end, source = None, None, "none"
            else:
                start, end, source = resolve_period_dates(
                    base,
                    calendar_year=period.calendar_year,
                    start_date=period.start_date,
                    end_date=period.end_date,
                    previous_end=previous_end.get(axis.id),  # type: ignore[arg-type]  # dict хранит object, resolve_period_dates ждёт date | None
                )
            if end is not None:
                previous_end[axis.id] = end
            if (axis.id, period.period_key) in seen_periods:
                continue
            seen_periods.add((axis.id, period.period_key))
            flags, flags_source = copied.get(
                (axis.id, period.index), (period.flags, "own" if period.flags else None)
            )
            dim_periods.append(
                {
                    "model_id": model_id,
                    "build_key": build,
                    "axis_id": axis.id,
                    "timeline_id": axis.timeline_id,
                    "axis_kind": axis.axis_kind,
                    "period_id": period.period_key,
                    "period_index": period.index,
                    "col": period.col,
                    "header_text": period.text,
                    "grain": axis.grain,
                    "period_key_base": base,
                    "period_marker": marker,
                    "marker_class": marker_class(marker),
                    "calendar_year": period.calendar_year,
                    "flags_json": __import__("json").dumps(
                        flags, ensure_ascii=False, sort_keys=True
                    ),
                    "flags_source": flags_source,
                    "hidden": period.hidden,
                    "period_start": start,
                    "period_end": end,
                    "date_source": source,
                }
            )

    for row in snapshot.rows:
        path = list(row.label_path)
        hints = row.hints or {}
        dim_rows.append(
            {
                "model_id": model_id,
                "build_key": build,
                "row_key": row.row_key,
                "sheet": row.sheet,
                "row_num": row.row,
                "block_id": row.block_id,
                "block_kind": row.block_kind,
                "label": row.label,
                "parent_label": row.parent_label,
                "label_path_json": __import__("json").dumps(path, ensure_ascii=False),
                "label_path_text": " › ".join(path + [row.label]),
                "kind": row.kind,
                "indent": row.indent,
                "hidden": row.hidden,
                "hidden_by_outline": row.hidden_by_outline,
                "check_row": row.check_row,
                "unit": hints.get("unit") or row.unit,
                "unit_per": hints.get("unit_per"),
                "currency": hints.get("currency"),
                "currency_source": None,
                "scale": hints.get("scale"),
                "scale_factor": row.scale_factor,
                "has_formula": bool(row.formula),
                "formula": row.formula,
                "formula_exceptions_json": __import__("json").dumps(
                    _exceptions(row), ensure_ascii=False
                ),
                "formula_exceptions_truncated": _exceptions_truncated(row),
                "line_code": row.line_code,
            }
        )
        if row.axisless:
            continue
        series_list = list(row.series)
        if not series_list and snapshot.axes:
            axis_id = next(iter(snapshot.axes))
            series_list = [
                SnapshotSeries(
                    axis_id=axis_id,
                    values=row.values,
                    value_statuses=row.value_statuses
                    or tuple("cached" for _ in row.values),
                    normalized_values=row.normalized_values
                    or tuple(None for _ in row.values),
                    formula=row.formula,
                )
            ]
        for series in series_list:
            series_axis = snapshot.axes.get(series.axis_id)
            if series_axis is None:
                continue
            axis = series_axis
            periods = sorted(axis.periods, key=lambda item: item.index)
            for index, period in enumerate(periods):
                raw = series.values[index] if index < len(series.values) else None
                status = (
                    series.value_statuses[index]
                    if index < len(series.value_statuses)
                    else "empty"
                )
                normalized_raw = (
                    series.normalized_values[index]
                    if index < len(series.normalized_values)
                    else None
                )
                value_dec = parse_decimal_text(None if raw is None else str(raw))
                normalized = parse_decimal_text(
                    None if normalized_raw is None else str(normalized_raw)
                )
                # scale_factor остаётся на dim_row. В число факта он не входит:
                # нет normalized_values — в поле копируется value_dec.
                cell = _fact_cell(row, axis, period)
                facts.append(
                    {
                        "model_id": model_id,
                        "build_key": build,
                        "row_key": row.row_key,
                        "axis_id": series.axis_id,
                        "axis_kind": axis.axis_kind,
                        "period_id": period.period_key,
                        "cell_id": cell,
                        "value_source_cell": value_sources.get(cell),
                        "value_raw": None if raw is None else str(raw),
                        "value": value_dec,
                        "value_dec": value_dec,
                        "normalized_value": normalized
                        if normalized is not None
                        else value_dec,
                        "normalized_value_supplied": normalized_raw is not None,
                        "value_status": status or "empty",
                    }
                )

    evidence = (
        current_evidence if current_evidence is not None else binding_evidence(snapshot)
    )
    sources = binding_sources if binding_sources is not None else {}
    retain_competing_codes(previous_rows or [], sources)
    shifted = shifted_binding_keys(
        previous_rows or [],
        dim_rows,
        previous_facts or [],
        facts,
        previous_evidence,
        evidence,
        sources,
    )
    if initial_publication is None:
        initial_publication = (
            not previous_rows and not decision_keys and not retired_keys
        )
    identities = shifted or _binding_keys(
        snapshot,
        previous_rows or [],
        retired_keys | decision_keys,
        previous_facts or [],
        facts,
        previous_evidence,
        None if initial_publication else build,
        evidence,
        sources,
        same_publication,
        occupied_by_duplicate(previous_rows, dim_rows)
        if previous_rows and not same_publication
        else set(),
    )
    for dim, key in zip(dim_rows, identities, strict=True):
        dim["binding_key"] = key
    if previous_rows:
        retain_codes(previous_rows, dim_rows, sources)
    retain_competing_codes(dim_rows, sources)
    warnings.extend(
        {"code": "binding_review_required", "params": {"binding_key": missing}}
        for missing in sorted(
            decision_keys.difference(r["binding_key"] for r in dim_rows)
        )
    )

    _resolve_row_currencies(dim_rows)

    return {
        "dim_row": dim_rows,
        "dim_period": dim_periods,
        "fact_observation": facts,
        "graph_links": _links(snapshot, model_id, build),
    }, warnings


def _resolve_row_currencies(dim_rows: list[dict]) -> None:
    resolved = resolve_currencies(
        [(row["kind"], row.get("currency"), row.get("unit")) for row in dim_rows]
    )
    for dim, pair in zip(dim_rows, resolved, strict=True):
        currency, currency_source = pair
        if currency is not None:
            dim["currency"] = currency
        if currency_source is not None:
            dim["currency_source"] = currency_source


def _fact_cell(row, axis: SnapshotAxis, period: SnapshotPeriod) -> str:
    """Горизонтальная ось: колонка периода и строка ряда. Вертикальная: value_col и строка периода."""

    if axis.transposed and period.row and row.value_col:
        return cell_id(row.sheet, row.value_col, period.row)
    return cell_id(row.sheet, period.col, row.row)


# builder режет formula_exceptions до 8 ячеек на серию (§2.3). Ровно 8 не отличить
# от обрезки, поэтому флаг значит «мог быть урезан»; полный список — trace builder.
EXCEPTIONS_LIMIT = 8


def _exceptions(row) -> list[str]:
    found = set(row.formula_exceptions)
    for series in row.series:
        found.update(series.formula_exceptions)
    return sorted(found)


def _exceptions_truncated(row) -> bool:
    lists = [
        row.formula_exceptions,
        *(series.formula_exceptions for series in row.series),
    ]
    return any(len(items) >= EXCEPTIONS_LIMIT for items in lists)


def _timeline_flags(
    axes: dict[str, SnapshotAxis],
) -> tuple[dict[tuple[str, int], tuple[dict, str | None]], list[dict]]:
    """Флаги канонической оси копируются по index. Фаза из них не выводится (§4.4)."""

    canonical: dict[str, dict[int, SnapshotPeriod]] = {}
    for axis in axes.values():
        if axis.timeline_id and axis.id == axis.timeline_id:
            canonical[axis.timeline_id] = {
                period.index: period for period in axis.periods
            }
    copied: dict[tuple[str, int], tuple[dict, str | None]] = {}
    warnings: list[dict] = []
    for axis in axes.values():
        if axis.axis_kind == "params":
            for period in axis.periods:
                copied[(axis.id, period.index)] = ({}, None)
            continue
        source_axis = canonical.get(axis.timeline_id or "")
        for period in axis.periods:
            own = dict(period.flags)
            if source_axis is None or axis.id == axis.timeline_id:
                copied[(axis.id, period.index)] = (own, "own" if own else None)
                continue
            other = source_axis.get(period.index)
            if other is None:
                copied[(axis.id, period.index)] = (own, "own" if own else None)
                continue
            if other.period_key != period.period_key:
                warnings.append(
                    {
                        "code": "timeline_mismatch",
                        "params": {
                            "axis_id": axis.id,
                            "index": period.index,
                            "period_key": period.period_key,
                            "timeline_period_key": other.period_key,
                        },
                    }
                )
                copied[(axis.id, period.index)] = (own, "own" if own else None)
                continue
            flags = dict(other.flags)
            copied[(axis.id, period.index)] = (flags, "timeline" if flags else None)
    return copied, warnings


def _links(snapshot: WorkbookSnapshot, model_id: str, build: str) -> list[dict]:
    used_rows = 1
    used_cols = 1
    for rows, cols in snapshot.used_range.values():
        used_rows = max(used_rows, rows)
        used_cols = max(used_cols, cols)
    out: list[dict] = []
    for link in snapshot.links:
        sheet = link.cell.split("!", 1)[0] if link.cell and "!" in link.cell else None
        if not link.refs:
            # Формула без ссылок (`=5*12`) тоже формула: строка связи без ref_cell.
            out.append(
                {
                    "model_id": model_id,
                    "build_key": build,
                    "cell": link.cell,
                    "formula": link.formula,
                    "formula_class": link.formula_class,
                    "ref_cell": None,
                    "row_key": link.row_key,
                    "period_id": link.period_id,
                    "truncated": False,
                }
            )
        for ref in link.refs:
            cells, truncated = expand_ref(
                ref,
                default_sheet=sheet,
                used_rows=used_rows,
                used_cols=used_cols,
            )
            for cell in cells:
                out.append(
                    {
                        "model_id": model_id,
                        "build_key": build,
                        "cell": link.cell,
                        "formula": link.formula,
                        "formula_class": link.formula_class,
                        "ref_cell": cell,
                        "row_key": link.row_key,
                        "period_id": link.period_id,
                        "truncated": truncated,
                    }
                )
    return out


def _decision_maps(
    events: list[dict],
    periods: list[dict] | None = None,
) -> tuple[dict[tuple[str, str], str], dict[str, str]]:
    targets = phase_targets(periods or [], events)
    phases: dict[tuple[str, str], str] = {}
    concepts: dict[str, str] = {}
    for event in sorted(fold(events).values(), key=lambda item: int(item["seq"])):
        kind = event.get("type")
        target = str(event.get("target") or "")
        if kind == "phase.set":
            parsed = targets.get(target)
            value = event.get("value")
            if parsed and isinstance(value, str) and value in PHASES:
                phases[parsed] = value
        elif kind in {"concept.set", "concept.confirmed"}:
            value = event.get("value")
            binding = str(event.get("binding_key") or target)
            if isinstance(value, str) and value and binding != "book":
                concepts[binding] = value
    return phases, concepts


def _by_type(events: list[dict], kind: str) -> dict[str, str]:
    found = {}
    for event in fold(events).values():
        if event.get("type") != kind or not isinstance(event.get("value"), str):
            continue
        found[str(event.get("binding_key") or event.get("target") or "")] = event[
            "value"
        ]
    return found


def _sign_map(events: list[dict]) -> dict[str, str]:
    return _by_type(events, "sign.set")


def _unit_map(events: list[dict]) -> dict[str, str]:
    return _by_type(events, "unit.set")


def _calendar(periods: list[dict] | None) -> dict[tuple[str, str], dict]:
    """Календарь оси для способа показа и покрытия: зерно, даты и заголовок колонки."""

    found: dict[tuple[str, str], dict] = {}
    for period in periods or []:
        found[(period["axis_id"], period["period_id"])] = {
            "grain": period.get("grain"),
            "period_start": period.get("period_start"),
            "period_end": period.get("period_end"),
            "header_text": period.get("header_text"),
            "calendar_year": period.get("calendar_year"),
            "period_index": period.get("period_index"),
        }
    return found


def _values_by_row(
    facts: list[dict] | None,
) -> dict[str, dict[tuple[str, str], Decimal]]:
    values: dict[str, dict[tuple[str, str], Decimal]] = {}
    for fact in facts or []:
        number = fact.get("normalized_value")
        if number is None:
            number = fact.get("value_dec")
        if number is None or not fact.get("row_key"):
            continue
        values.setdefault(fact["row_key"], {})[(fact["axis_id"], fact["period_id"])] = (
            Decimal(str(number))
        )
    return values


def _abs_by_row(facts: list[dict] | None) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for fact in facts or []:
        number = fact.get("normalized_value")
        if number is None:
            number = fact.get("value_dec")
        if number is None or not fact.get("row_key"):
            continue
        key = fact["row_key"]
        totals[key] = totals.get(key, Decimal(0)) + abs(Decimal(str(number)))
    return totals


def prepare_rows(
    projected: dict[str, list[dict]],
    events: list[dict],
    glossary,
    facts: list[dict] | None,
) -> list[dict]:
    """Строки с исключением, знаком, природой и единицей из журнала — вход конвейера привязки."""

    signs = _sign_map(events)
    units = _unit_map(events)
    by_row = facts_by_row(facts)
    accumulated = accumulated_quarter_sources(
        projected["dim_row"], by_row, projected.get("dim_period")
    )
    prepared = []
    for row in projected["dim_row"]:
        excluded, reason = exclusion(
            row, empty_series=series_is_empty(row["row_key"], by_row)
        )
        inferred = infer_row(row, glossary.flows)
        sign = signs.get(row["binding_key"], inferred["sign"])
        inferred_row = {
            **row,
            "excluded": excluded,
            "exclusion_reason": reason,
            "sign": sign,
            "nature": inferred["nature"],
            "aggregation": inferred["aggregation"],
            "unit_decision": units.get(row["binding_key"]),
        }
        if row["row_key"] in accumulated:
            inferred_row["ytd_from_quarterly_series"] = True
        prepared.append(inferred_row)
    return prepared


def attach_graph_links(projected: dict, links: list[dict] | None) -> dict:
    """Кладёт загруженные связи на проекцию.

    Первая загрузка уже передаёт `graph_links` внутри проекции. Повторная
    свёртка и расчёт прошлой сборки читают формулы оттуда же. Без связей
    на проекции способ показа, поставленный по формуле, теряется, и строка
    снова становится `period`.
    """

    return {**projected, "graph_links": list(links or [])}


def derive_rows(
    projected: dict[str, list[dict]],
    *,
    state_seq: int,
    derive: str,
    versions: dict,
    events: list[dict] | None = None,
    glossary=None,
    facts: list[dict] | None = None,
    evidence: dict | None = None,
    calibrator=None,
    prepared: list[dict] | None = None,
) -> dict[str, list[dict]]:
    now = datetime.now(UTC)
    journal = events or []
    phases, concepts = _decision_maps(journal, projected["dim_period"])
    glossary_version = versions.get("glossary", "none")
    taxonomy = versions.get("taxonomy", "core-1")
    calibrator_version = versions.get("calibrator", "none")
    assigned = None
    if glossary is not None:
        if prepared is None:
            prepared = prepare_rows(projected, journal, glossary, facts)
        assigned = assign_rows(
            prepared,
            journal,
            glossary,
            abs_by_row={key: float(value) for key, value in _abs_by_row(facts).items()},
            evidence=evidence,
            calibrator=calibrator,
            roles=load_sheet_roles(),
            periods=_values_by_row(facts),
            links=projected.get("graph_links"),
            calendar=_calendar(projected.get("dim_period")),
            facts=facts,
        )
        assigned = verify_numeric(assigned, prepared, _values_by_row(facts))
    else:
        prepared = None
    row_semantics = []
    bindings = []
    rows = prepared if prepared is not None else projected["dim_row"]
    for row in rows:
        if prepared is None:
            excluded, reason = exclusion(row, empty_series=False)
            sign = nature = aggregation = None
        else:
            excluded = row["excluded"]
            reason = row["exclusion_reason"]
            sign, nature, aggregation = row["sign"], row["nature"], row["aggregation"]
        evidence = {}
        decided_unit = row.get("unit_decision")
        if isinstance(decided_unit, str) and decided_unit:
            evidence["unit"] = decided_unit
        # Хвост подписи не затирает unit/scale/currency и period_position: у тех колонок другой смысл.
        features = label_features(str(row.get("label") or ""))
        if features.unit and "label_unit" not in evidence:
            evidence["label_unit"] = features.unit
        if features.period and "label_period" not in evidence:
            evidence["label_period"] = features.period
        row_semantics.append(
            {
                "model_id": row["model_id"],
                "build_key": row["build_key"],
                "state_seq": state_seq,
                "derive_key": derive,
                "binding_key": row["binding_key"],
                "row_key": row["row_key"],
                "sign": sign,
                "nature": nature,
                "aggregation": aggregation,
                "period_position": None,
                "excluded": excluded,
                "exclusion_reason": reason,
                "is_check": row["check_row"],
                "source": "inferred",
                "confidence": None,
                "evidence_json": json.dumps(evidence, ensure_ascii=False),
                "stale": False,
            }
        )
        if row["kind"] != "fact":
            continue
        if assigned is None:
            chosen = concepts.get(row["binding_key"])
            concept, status, source = (
                chosen,
                "bound" if chosen else "unknown",
                "confirmed" if chosen else "inferred",
            )
            primary, label, importance = chosen is not None, None, "normal"
            confidence, binding_evidence = None, {}
        else:
            item = assigned[row["binding_key"]]
            concept, status, source = item.concept, item.status, item.source
            primary, label, importance = (
                item.is_primary,
                item.matched_label,
                item.importance,
            )
            confidence, binding_evidence = item.confidence, item.evidence
        bindings.append(
            {
                "model_id": row["model_id"],
                "build_key": row["build_key"],
                "state_seq": state_seq,
                "derive_key": derive,
                "concept": concept,
                "effective_concept": concept,
                "is_primary": primary,
                "matched_label_id": label,
                "status": status,
                "binding_key": row["binding_key"],
                "row_key": row["row_key"],
                "label_path_text": row["label_path_text"],
                "source": source,
                "confidence": None if confidence is None else float(confidence),
                "evidence_json": json.dumps(
                    binding_evidence, ensure_ascii=False, sort_keys=True
                ),
                "calibrator_version": calibrator_version,
                "glossary_version": glossary_version,
                "taxonomy_version": taxonomy,
                "decided_by": None,
                "stale": False,
                "importance": importance,
                "updated_at_utc": now,
            }
        )
    # Фаза только из phase.set. Флаги в dim_period остаются для отображения и здесь не читаются.
    period_semantics = []
    counted: dict[tuple[str, str], int] = {}
    for period in sorted(
        projected["dim_period"],
        key=lambda item: (item["axis_id"], item["period_index"]),
    ):
        phase = None
        if period.get("axis_kind") != "params":
            phase = phases.get(
                (
                    period["axis_id"],
                    period.get("period_key_base") or period["period_id"],
                )
            )
        phase_year = None
        source = "inferred"
        if phase:
            key = (period["axis_id"], phase)
            counted[key] = counted.get(key, 0) + 1
            phase_year = counted[key]
            source = "decision"
        period_semantics.append(
            {
                "model_id": period["model_id"],
                "build_key": period["build_key"],
                "state_seq": state_seq,
                "derive_key": derive,
                "axis_id": period["axis_id"],
                "period_id": period["period_id"],
                "phase": phase,
                "phase_year": phase_year,
                "source": source,
                "evidence_json": "{}",
            }
        )
    coverage_map: dict[tuple[str, str], list] = {}
    for binding in bindings:
        key = (binding["status"], binding["importance"])
        coverage_map.setdefault(key, []).append(binding["row_key"])
    amounts = _abs_by_row(facts) if facts is not None else {}
    coverage = [
        {
            "model_id": projected["dim_row"][0]["model_id"]
            if projected["dim_row"]
            else "",
            "build_key": build_of(projected),
            "state_seq": state_seq,
            "derive_key": derive,
            "glossary_version": glossary_version,
            "status": status,
            "importance": importance,
            "rows": len(keys),
            "value_abs_sum": sum(
                (amounts.get(key, Decimal(0)) for key in keys), Decimal(0)
            )
            if facts is not None
            else Decimal(0),
        }
        for (status, importance), keys in sorted(coverage_map.items())
    ]
    return {
        "row_semantics": row_semantics,
        "period_semantics": period_semantics,
        "bindings": bindings,
        "coverage": coverage,
    }


def build_of(projected: dict[str, list[dict]]) -> str:
    for rows in projected.values():
        if rows:
            return rows[0]["build_key"]
    return ""
