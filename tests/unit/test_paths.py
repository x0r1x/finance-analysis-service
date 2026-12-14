"""Корень конфигов ищется вверх по маркеру configs/concepts/core.yaml."""

from __future__ import annotations

from pathlib import Path

import pytest

from finance_analysis.domain.kernel import configs_root


def test_configs_root_finds_the_marker_above_a_nested_directory(tmp_path: Path):
    marker = tmp_path / "configs" / "concepts" / "core.yaml"
    marker.parent.mkdir(parents=True)
    marker.write_text("id: core\n", encoding="utf-8")
    nested = tmp_path / "src" / "finance_analysis" / "domain"
    nested.mkdir(parents=True)

    assert configs_root(start=nested) == tmp_path


def test_configs_root_raises_when_no_marker_is_above(tmp_path: Path):
    nested = tmp_path / "src" / "finance_analysis"
    nested.mkdir(parents=True)

    with pytest.raises(FileNotFoundError, match="configs/concepts/core.yaml"):
        configs_root(start=nested)
