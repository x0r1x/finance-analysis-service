"""Клиент модели выбора."""

from finance_analysis.adapters.ml.decision.client import HttpClm
from finance_analysis.adapters.ml.decision.config import build_decision

__all__ = ["HttpClm", "build_decision"]
