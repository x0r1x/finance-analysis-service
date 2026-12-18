"""Клиент эмбеддингов."""

from finance_analysis.adapters.ml.embed.client import HttpEmbed
from finance_analysis.adapters.ml.embed.config import build_embed

__all__ = ["HttpEmbed", "build_embed"]
