"""Профили книги: проверка тела и запись."""

from __future__ import annotations

import json

from finance_analysis.application.glossary.persistence import token as _token
from finance_analysis.domain.kernel import (
    InvalidArgument,
    PreconditionFailed,
    PreconditionRequired,
)
from finance_analysis.domain.kernel import (
    profile_id as check_profile,
)

_PROFILE_FIELDS = frozenset(
    {
        "sign_convention",
        "marker_class",
        "model_type_default",
        "dscr_definition",
        "dscr_variant",
        "ebitda_definition",
        "icr_definition",
        "debt_standard",
        "include_operating_lease_liability",
        "interest_addback",
        "include_senior_fees",
        "include_senior_swaps",
        "guaranteed_funds_none",
        "escrow_rate_scale",
        "llcr_definition",
        "actuals_end",
        "sheet_class",
    }
)

_DSCR_VARIANTS = frozenset({"cash_covenant"})

_SHEET_CLASS = {
    "reporting": "reporting",
    "отчетность": "reporting",
    "assumptions": "assumptions",
    "предпосылки": "assumptions",
}

_SIGNS = frozenset({"outflow_negative", "outflow_positive"})

_MARKERS = frozenset({None, "actual", "plan"})


def _reject_undeclared_covenant(body: dict) -> None:
    """До записи версии: состав договора не шире объявленных входов реализации."""

    from finance_analysis.domain.calculation import (
        REGISTRY,
        load_implementations,
        profile_definition_problems,
        profile_formula_definitions,
    )

    load_implementations()
    problems = profile_definition_problems(
        profile_formula_definitions(body, REGISTRY), REGISTRY
    )
    if problems:
        raise InvalidArgument(
            "договорный состав выходит за объявленные входы: " + "; ".join(problems)
        )


def _clean_sheet_class(value) -> dict:
    """Имя листа → reporting или assumptions. Класс по подписи листа не угадывается."""

    if not isinstance(value, dict) or not value:
        raise InvalidArgument("sheet_class: словарь «лист → reporting или assumptions»")
    cleaned = {}
    for name, klass in value.items():
        if not isinstance(name, str) or not name.strip():
            raise InvalidArgument("sheet_class: имя листа")
        token = str(klass or "").casefold().replace("ё", "е").strip()
        kind = _SHEET_CLASS.get(token)
        if kind is None:
            raise InvalidArgument("sheet_class: reporting или assumptions")
        cleaned[name.strip()] = kind
    return cleaned


async def list_profiles(self) -> dict:
    found = []
    async for item in self.store.list("profiles/"):
        if not item.key.endswith("/_head.json"):
            continue
        saved = json.loads(await self.store.get(item.key))
        found.append({"id": saved["id"], "etag": saved["etag"]})
    found.sort(key=lambda row: row["id"])
    return {"profiles": found}


def _check_model_type_default(body: dict, *, max_labels: int) -> None:
    if "model_type_default" not in body:
        return
    from finance_analysis.application.model_types import load_model_types
    from finance_analysis.domain.model_types import assignment_error

    catalog = load_model_types()
    problem = assignment_error(
        body["model_type_default"],
        known=catalog.ids,
        max_labels=max_labels,
    )
    if problem:
        raise InvalidArgument(problem[1])


def _check_profile_definitions(body: dict) -> None:
    if "dscr_definition" in body:
        from finance_analysis.application.catalog import load_catalog
        from finance_analysis.application.model_types import load_model_types
        from finance_analysis.domain.calculation import dscr_definition_error

        package = load_catalog()
        money = frozenset(
            name for name, item in package.concepts.items() if item.unit == "money"
        )
        known = frozenset(
            key.removeprefix("dscr.")
            for key in load_model_types().composed
            if key.startswith("dscr.")
        )
        problem = dscr_definition_error(
            body["dscr_definition"], concepts=package.ids, money=money, variants=known
        )
        if problem:
            raise InvalidArgument(problem)
        _reject_undeclared_covenant(body)
    if (
        "dscr_variant" in body
        and body["dscr_variant"] is not None
        and body["dscr_variant"] not in _DSCR_VARIANTS
    ):
        raise InvalidArgument("dscr_variant: cash_covenant")
    if "icr_definition" in body and body["icr_definition"] is not None:
        from finance_analysis.domain.calculation import icr_definition_error

        problem = icr_definition_error(body["icr_definition"])
        if problem:
            raise InvalidArgument(problem)
    if "ebitda_definition" in body and body["ebitda_definition"] is not None:
        from finance_analysis.domain.calculation import ebitda_definition_error

        problem = ebitda_definition_error(body["ebitda_definition"])
        if problem:
            raise InvalidArgument(problem)
    if "debt_standard" in body and body["debt_standard"] is not None:
        from finance_analysis.domain.calculation import debt_standard_error

        problem = debt_standard_error(body["debt_standard"])
        if problem:
            raise InvalidArgument(problem)
    if (
        "include_operating_lease_liability" in body
        and body["include_operating_lease_liability"] is not None
    ):
        from finance_analysis.domain.calculation import operating_lease_flag_error

        problem = operating_lease_flag_error(body["include_operating_lease_liability"])
        if problem:
            raise InvalidArgument(problem)
    if "interest_addback" in body and body["interest_addback"] is not None:
        from finance_analysis.domain.calculation import interest_addback_error

        problem = interest_addback_error(body["interest_addback"])
        if problem:
            raise InvalidArgument(problem)
    for flag in (
        "include_senior_fees",
        "include_senior_swaps",
        "guaranteed_funds_none",
    ):
        if flag in body and body[flag] is not None:
            from finance_analysis.domain.calculation import profile_flag_error

            problem = profile_flag_error(flag, body[flag])
            if problem:
                raise InvalidArgument(problem)
    if "escrow_rate_scale" in body and body["escrow_rate_scale"] is not None:
        from finance_analysis.domain.calculation import scale_error

        problem = scale_error(body["escrow_rate_scale"])
        if problem:
            raise InvalidArgument(problem)
    if "llcr_definition" in body and body["llcr_definition"] is not None:
        from finance_analysis.domain.calculation import llcr_definition_error

        problem = llcr_definition_error(body["llcr_definition"])
        if problem:
            raise InvalidArgument(problem)


def _normalize_profile_scalars(body: dict) -> dict:
    if "sign_convention" in body and body["sign_convention"] not in _SIGNS:
        raise InvalidArgument("sign_convention: outflow_negative или outflow_positive")
    if "marker_class" in body and body["marker_class"] not in _MARKERS:
        raise InvalidArgument("marker_class: null, actual или plan")
    if "actuals_end" in body and body["actuals_end"] is not None:
        end = body["actuals_end"]
        if not isinstance(end, str) or not end.strip() or len(end.strip()) > 64:
            raise InvalidArgument("actuals_end: период или дата")
        body = {**body, "actuals_end": end.strip()}
    if "sheet_class" in body and body["sheet_class"] is not None:
        body = {**body, "sheet_class": _clean_sheet_class(body["sheet_class"])}
    return body


def _checked_profile(body, *, max_labels: int) -> dict:
    if not isinstance(body, dict):
        raise InvalidArgument("тело профиля должно быть объектом")
    extra = set(body) - _PROFILE_FIELDS
    if extra:
        raise InvalidArgument(
            "в профиле только sign_convention, marker_class, model_type_default, dscr_definition, dscr_variant, ebitda_definition, icr_definition, debt_standard, include_operating_lease_liability, interest_addback, include_senior_fees, include_senior_swaps, guaranteed_funds_none, escrow_rate_scale, llcr_definition, actuals_end и sheet_class",
            extra={"fields": sorted(extra)},
        )
    _check_model_type_default(body, max_labels=max_labels)
    _check_profile_definitions(body)
    return _normalize_profile_scalars(body)


def _created_profile(body: dict) -> dict:
    saved = {
        "sign_convention": body.get("sign_convention", "outflow_negative"),
        "marker_class": body.get("marker_class"),
    }
    if "model_type_default" in body:
        saved["model_type_default"] = body["model_type_default"]
    if "dscr_definition" in body:
        saved["dscr_definition"] = body["dscr_definition"]
    if body.get("dscr_variant"):
        saved["dscr_variant"] = body["dscr_variant"]
    if body.get("icr_definition"):
        saved["icr_definition"] = body["icr_definition"]
    if body.get("ebitda_definition"):
        saved["ebitda_definition"] = body["ebitda_definition"]
    if body.get("debt_standard"):
        saved["debt_standard"] = body["debt_standard"]
    if "include_operating_lease_liability" in body:
        saved["include_operating_lease_liability"] = body[
            "include_operating_lease_liability"
        ]
    if "interest_addback" in body:
        saved["interest_addback"] = body["interest_addback"]
    for flag in (
        "include_senior_fees",
        "include_senior_swaps",
        "guaranteed_funds_none",
        "escrow_rate_scale",
        "llcr_definition",
    ):
        if flag in body:
            saved[flag] = body[flag]
    if body.get("actuals_end"):
        saved["actuals_end"] = body["actuals_end"]
    if body.get("sheet_class"):
        saved["sheet_class"] = body["sheet_class"]
    return saved


def _replaced_profile(body: dict, current: dict) -> dict:
    saved = {
        "sign_convention": body.get("sign_convention", current["sign_convention"]),
        "marker_class": body["marker_class"]
        if "marker_class" in body
        else current["marker_class"],
    }
    if "model_type_default" in body:
        saved["model_type_default"] = body["model_type_default"]
    elif "model_type_default" in current:
        saved["model_type_default"] = current["model_type_default"]
    if "dscr_definition" in body:
        saved["dscr_definition"] = body["dscr_definition"]
    elif "dscr_definition" in current:
        saved["dscr_definition"] = current["dscr_definition"]
    if "dscr_variant" in body:
        if body.get("dscr_variant"):
            saved["dscr_variant"] = body["dscr_variant"]
    elif current.get("dscr_variant"):
        saved["dscr_variant"] = current["dscr_variant"]
    if "icr_definition" in body:
        if body.get("icr_definition"):
            saved["icr_definition"] = body["icr_definition"]
    elif current.get("icr_definition"):
        saved["icr_definition"] = current["icr_definition"]
    if "ebitda_definition" in body:
        if body.get("ebitda_definition"):
            saved["ebitda_definition"] = body["ebitda_definition"]
    elif current.get("ebitda_definition"):
        saved["ebitda_definition"] = current["ebitda_definition"]
    if "debt_standard" in body:
        if body.get("debt_standard"):
            saved["debt_standard"] = body["debt_standard"]
    elif current.get("debt_standard"):
        saved["debt_standard"] = current["debt_standard"]
    if "include_operating_lease_liability" in body:
        saved["include_operating_lease_liability"] = body[
            "include_operating_lease_liability"
        ]
    elif "include_operating_lease_liability" in current:
        saved["include_operating_lease_liability"] = current[
            "include_operating_lease_liability"
        ]
    if "interest_addback" in body:
        saved["interest_addback"] = body["interest_addback"]
    elif "interest_addback" in current:
        saved["interest_addback"] = current["interest_addback"]
    for flag in (
        "include_senior_fees",
        "include_senior_swaps",
        "guaranteed_funds_none",
        "escrow_rate_scale",
        "llcr_definition",
    ):
        if flag in body:
            saved[flag] = body[flag]
        elif flag in current:
            saved[flag] = current[flag]
    if "actuals_end" in body:
        if body.get("actuals_end"):
            saved["actuals_end"] = body["actuals_end"]
    elif current.get("actuals_end"):
        saved["actuals_end"] = current["actuals_end"]
    if "sheet_class" in body:
        if body.get("sheet_class"):
            saved["sheet_class"] = body["sheet_class"]
    elif current.get("sheet_class"):
        saved["sheet_class"] = current["sheet_class"]
    return saved


async def put_profile(
    self, profile: str, body: dict, *, if_match: str | None, if_none_match: str | None
) -> dict:
    check_profile(profile)
    body = _checked_profile(body, max_labels=self.model_type_max_labels)
    async with self._lock:
        current, etag = await self._profile(profile)
        if _token(if_none_match) == "*":
            if current is not None:
                raise PreconditionFailed(
                    "профиль уже есть", extra={"etag": f"p-{current['seq']}"}
                )
            return await self._write_profile(profile, 1, _created_profile(body), etag)
        if current is None or not if_match:
            raise PreconditionRequired("нужен If-Match или If-None-Match: *")
        if _token(if_match) != f"p-{current['seq']}":
            raise PreconditionFailed(
                "If-Match профиля не совпал",
                extra={"etag": f"p-{current['seq']}", "profile": current},
            )
        saved = _replaced_profile(body, current["body"])
        return await self._write_profile(profile, int(current["seq"]) + 1, saved, etag)


async def profile_ref(self, profile: str) -> str | None:
    current, _etag = await self._profile(profile)
    if current is None:
        return None
    return f"{profile}@p-{current['seq']}"


async def profile_body(self, profile: str) -> dict | None:
    current, _etag = await self._profile(profile)
    if current is None:
        return None
    return current["body"]
