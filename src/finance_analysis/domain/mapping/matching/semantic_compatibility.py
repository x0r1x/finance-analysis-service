"""Три ответа о строке и понятии. В одну вероятность они не складываются.

Likelihood — число, которое уже посчитал калибратор, либо пусто на лексическом пути.
Жёсткие коды — только единица и отрицательная метка; они по-прежнему обнуляют
вероятность в калибраторе. Несовпадение природы, способа показа и типа модели
мягкое. Раздел и граф только объясняют.
"""

from __future__ import annotations

from dataclasses import dataclass

from finance_analysis.domain.mapping.matching.candidates import Candidate
from finance_analysis.domain.mapping.rows.structure import structure_failures
from finance_analysis.domain.periods import Concept


@dataclass(frozen=True, slots=True)
class Likelihood:
    """Вероятность тождества. None — лексический или человеческий путь, числа нет."""

    probability: float | None
    basis: tuple[str, ...]

    def as_dict(self) -> dict:
        return {"probability": self.probability, "basis": list(self.basis)}


@dataclass(frozen=True, slots=True)
class Check:
    """Одна сверка. context не меняет вердикт и не меняет сохранённое понятие."""

    code: str
    severity: str
    expected: str | None = None
    observed: str | None = None

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "expected": self.expected,
            "observed": self.observed,
        }


@dataclass(frozen=True, slots=True)
class Compatibility:
    """compatible, soft, incompatible или unknown."""

    verdict: str
    checks: tuple[Check, ...]

    def as_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "checks": [item.as_dict() for item in self.checks],
        }


@dataclass(frozen=True, slots=True)
class MetricUse:
    """Можно ли взять понятие в формулу. Отчёт, не выбор строки.

    usable — выбранный вход. fallback — запасной вход interest_order.
    declared_inactive — имя объявлено, но сейчас не выбрано.
    undeclared — имени нет в кортежах реализации.
    blocked — жёсткая несовместимость строки и понятия.
    """

    formula_id: str
    verdict: str
    role: str | None
    codes: tuple[str, ...]

    def as_dict(self) -> dict:
        return {
            "formula_id": self.formula_id,
            "verdict": self.verdict,
            "role": self.role,
            "codes": list(self.codes),
        }


@dataclass(frozen=True, slots=True)
class SemanticCompatibility:
    concept: str
    likelihood: Likelihood
    compatibility: Compatibility
    uses: tuple[MetricUse, ...] = ()

    def as_dict(self) -> dict:
        return {
            "concept": self.concept,
            "likelihood": self.likelihood.as_dict(),
            "compatibility": self.compatibility.as_dict(),
            "uses": [item.as_dict() for item in self.uses],
        }


def basis_of(candidate: Candidate) -> tuple[str, ...]:
    """Источники числа. Порядок фиксированный, пустые источники не пишутся."""

    names: list[str] = []
    if candidate.lexical:
        names.append("lexical")
    if candidate.recall_cos is not None:
        names.append("recall")
    if candidate.knn_cos is not None:
        names.append("knn")
    if candidate.rerank_rank is not None:
        names.append("rerank")
    if candidate.clm_prob is not None:
        names.append("clm")
    return tuple(names)


def assess(
    concept: Concept,
    *,
    row: dict,
    label: str,
    probability: float | None,
    basis: tuple[str, ...] = (),
    notes: tuple[str, ...] = (),
    uses: tuple[MetricUse, ...] = (),
    expected_model_type: str | None = None,
    observed_model_type: str | None = None,
    expected_period_basis: str | None = None,
) -> SemanticCompatibility:
    """Собирает три ответа. Вероятность не пересчитывает и понятие не подменяет.

    `uses` строит расчёт конкретной метрики через `metric_use`. `decide` этот
    кортеж не заполняет и в evidence привязки не пишет. Ожидаемый тип модели и
    ожидаемый способ показа тоже приходят из расчёта метрики, не из полей строки.
    Наблюдаемый способ показа — `period_basis`, который ставит привязка.
    Расхождение способа показа мягкое.
    """

    checks = _economic(
        concept,
        row,
        label,
        expected_model_type,
        observed_model_type,
        expected_period_basis,
    ) + _context(row, notes)
    compatibility = Compatibility(_verdict(checks), checks)
    return SemanticCompatibility(
        concept.id,
        Likelihood(probability, basis),
        compatibility,
        tuple(blocked(item, compatibility) for item in uses),
    )


def _economic(
    concept: Concept,
    row: dict,
    label: str,
    expected_model_type: str | None,
    observed_model_type: str | None,
    expected_period_basis: str | None,
) -> tuple[Check, ...]:
    found: list[Check] = []
    for code in structure_failures(row, concept, label=label):
        if code == "unit_mismatch":
            found.append(Check(code, "hard", concept.unit, _unit_observed(row, label)))
        else:
            found.append(Check(code, "hard", None, label))
    nature = row.get("nature")
    if not nature:
        found.append(Check("flow_stock", "unknown", concept.temporal_nature, None))
    elif nature != concept.temporal_nature:
        found.append(Check("flow_stock", "soft", concept.temporal_nature, str(nature)))
    sign = row.get("sign")
    if concept.sign_conflict(sign if isinstance(sign, str) else None):
        found.append(
            Check("sign", "soft", concept.expected_sign, str(sign) if sign else None)
        )
    period = _mismatch("period_basis", expected_period_basis, row.get("period_basis"))
    if period is not None:
        found.append(period)
    model = _mismatch("model_type", expected_model_type, observed_model_type)
    if model is not None:
        found.append(model)
    return tuple(found)


def _mismatch(code: str, expected: str | None, observed: object) -> Check | None:
    """Мягкое расхождение двух известных значений. Пустое и unknown не расхождение."""

    if not expected:
        return None
    if not isinstance(observed, str) or not observed or observed == "unknown":
        return None
    if observed == expected:
        return None
    return Check(code, "soft", expected, observed)


def _unit_observed(row: dict, label: str) -> str:
    unit = str(row.get("unit_decision") or row.get("unit") or "")
    if "%" in label and "%" not in unit:
        return f"{unit} %".strip()
    return unit


def _context(row: dict, notes: tuple[str, ...]) -> tuple[Check, ...]:
    """Раздел и граф. На вердикт не влияют и понятие не выбирают."""

    found: list[Check] = []
    section = row.get("section")
    if section or "section" in notes:
        found.append(
            Check("section", "context", None, str(section) if section else None)
        )
    role = row.get("role") or row.get("flow_role")
    if role == "component" or "graph_component" in notes:
        found.append(
            Check(
                "graph_component", "context", None, str(role) if role else "component"
            )
        )
    if role == "reference" or "graph_reference" in notes:
        found.append(
            Check(
                "graph_reference", "context", None, str(role) if role else "reference"
            )
        )
    return tuple(found)


def _verdict(checks: tuple[Check, ...]) -> str:
    severities = {item.severity for item in checks if item.severity != "context"}
    if "hard" in severities:
        return "incompatible"
    if "soft" in severities:
        return "soft"
    if "unknown" in severities:
        return "unknown"
    return "compatible"


def blocked(use: MetricUse, compatibility: Compatibility | None) -> MetricUse:
    """Жёсткая несовместимость закрывает вход. Мягкая сверка вердикт не меняет."""

    if compatibility is None or compatibility.verdict != "incompatible":
        return use
    hard = tuple(
        check.code for check in compatibility.checks if check.severity == "hard"
    )
    if not hard:
        return use
    rest = tuple(code for code in use.codes if code not in hard)
    return MetricUse(use.formula_id, "blocked", use.role, hard + rest)
