"""Публичный фасад адаптера моделей."""

from __future__ import annotations

import importlib

from finance_analysis.adapters.ml.cluster import HdbscanCluster

__all__ = ["HdbscanCluster", "build_models", "close_models"]

# importlib, не import: иначе внешний код через фасад статически тянет embed.
_RUNTIME = {"build_models", "close_models"}


def __getattr__(name: str):
    if name in _RUNTIME:
        module = importlib.import_module(f"{__name__}.runtime")
        return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
