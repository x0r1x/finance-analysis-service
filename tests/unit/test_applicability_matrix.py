"""Фаза 1: явная матрица тип×метрика и снимок matrix.json."""

from __future__ import annotations

import json
import shutil

import pytest
import yaml

from finance_analysis.application.analyses import RATIO_METRICS
from finance_analysis.application.model_types import (
    dump_applicability_matrix,
    load_matrix_snapshot,
    load_model_types,
    matrix_file,
    model_types_dir,
)
from finance_analysis.domain.mapping import (
    ModelTypeInvalid,
    build_applicability_matrix,
)
from finance_analysis.domain.mapping.validation.model_types import validate_model_types
from finance_analysis.domain.model_types import applicability

# Типы без показателей покрытия: cover/NPV неприменимы.
# ncf и ncf_period необязательны на каждом типе. fcf_identity необязателен на dcf и RE.
# Renewables / RE — DSCR optional.
_NO_COVER_METRICS = ("lbo_ma", "dcf_valuation", "bank_leasing")
_OPTIONAL_DSCR = frozenset({"dscr", "dscr_min", "dscr_avg"})
_ALWAYS_OPTIONAL = frozenset({"ncf", "ncf_period"})
_DSCR_VARIANT_TYPES = ("renewables_dpm", "real_estate_income")


def _catalog():
    return load_model_types()


def test_repo_matrix_snapshot_matches_yaml_dump():
    catalog = _catalog()
    snapshot = load_matrix_snapshot()
    dump = build_applicability_matrix(
        catalog.documents,
        catalog.metric_inputs,
        default_use=catalog.default_use,
    )
    assert snapshot == dump
    assert sorted(snapshot) == sorted(RATIO_METRICS)
    assert set(next(iter(snapshot.values()))) == set(catalog.types)


def test_missing_explicit_use_fails_validation():
    catalog = _catalog()
    types = {key: dict(body) for key, body in catalog.documents.items()}
    pf = dict(types["project_finance"])
    metrics = dict(pf["metrics"])
    del metrics["net_debt_ebitda"]
    pf["metrics"] = metrics
    types["project_finance"] = pf
    with pytest.raises(ModelTypeInvalid, match="нет явного use"):
        validate_model_types(
            types,
            concepts=catalog.concepts,
            metric_inputs=catalog.metric_inputs,
            variant_inputs=catalog.variant_inputs,
        )


def test_matrix_mismatch_fails_check_config(tmp_path, monkeypatch):
    from finance_analysis.cli import _check_config

    folder = tmp_path / "model_types"
    shutil.copytree(model_types_dir(), folder)
    body = json.loads((folder / "matrix.json").read_text(encoding="utf-8"))
    body["dscr"]["project_finance"]["use"] = "optional"
    (folder / "matrix.json").write_text(
        json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "finance_analysis.application.model_types.model_types_dir", lambda: folder
    )
    with pytest.raises(SystemExit) as caught:
        _check_config()
    assert caught.value.code == 1


def test_star_alone_does_not_cover_known_metrics(tmp_path, monkeypatch):
    folder = tmp_path / "model_types"
    shutil.copytree(model_types_dir(), folder)
    other = yaml.safe_load((folder / "other.yaml").read_text(encoding="utf-8"))
    other["metrics"] = {"*": {"use": "optional"}}
    (folder / "other.yaml").write_text(
        yaml.safe_dump(other, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    # Снимок ещё отражает старые явные ячейки — но сначала падает явный use.
    monkeypatch.setattr(
        "finance_analysis.application.model_types.model_types_dir", lambda: folder
    )
    with pytest.raises(ModelTypeInvalid, match="нет явного use"):
        load_model_types()


def test_no_cover_metrics_and_dscr_optional_types_match_intended_cells():
    catalog = _catalog()
    for type_id in _NO_COVER_METRICS:
        optional = set(_ALWAYS_OPTIONAL)
        if type_id == "dcf_valuation":
            optional.add("fcf_identity")
        for metric in RATIO_METRICS:
            expected = "optional" if metric in optional else "not_applicable"
            assert applicability(catalog, (type_id,), metric) == expected, (
                type_id,
                metric,
            )
            assert catalog.types[type_id].metrics[metric] == expected
            assert metric not in catalog.types[type_id].variants
    for type_id in _DSCR_VARIANT_TYPES:
        optional = set(_OPTIONAL_DSCR) | set(_ALWAYS_OPTIONAL)
        if type_id == "real_estate_income":
            optional.add("fcf_identity")
        for metric in RATIO_METRICS:
            use = applicability(catalog, (type_id,), metric)
            if metric in optional:
                assert use == "optional", (type_id, metric)
            else:
                assert use == "not_applicable", (type_id, metric)
        assert catalog.types[type_id].variants["dscr"] == "pf"


def test_matrix_file_path_is_under_model_types():
    assert matrix_file().name == "matrix.json"
    assert matrix_file().parent == model_types_dir()


def test_dump_applicability_matches_checked_in_snapshot():
    assert dump_applicability_matrix() == load_matrix_snapshot()


def test_dump_applicability_cli_stdout(capsys):
    from finance_analysis.cli import main

    main(["dump-applicability", "--stdout"])
    payload = json.loads(capsys.readouterr().out)
    assert payload == load_matrix_snapshot()


def test_dump_applicability_cli_writes_file(tmp_path, monkeypatch, capsys):
    from finance_analysis.cli import main

    folder = tmp_path / "model_types"
    shutil.copytree(model_types_dir(), folder)
    (folder / "matrix.json").unlink()
    monkeypatch.setattr(
        "finance_analysis.application.model_types.model_types_dir", lambda: folder
    )
    main(["dump-applicability"])
    out = capsys.readouterr().out.strip()
    written = folder / "matrix.json"
    assert str(written) in out
    assert json.loads(written.read_text(encoding="utf-8")) == dump_applicability_matrix(
        folder
    )
