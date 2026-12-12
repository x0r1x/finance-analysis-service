"""Сборка FasService для API и воркера. Очередь и Redis открывает вызывающий."""

from __future__ import annotations

import os
from pathlib import Path

from finance_analysis.adapters.builder.fixture import FixtureBuilder
from finance_analysis.adapters.builder.http import HttpBuilder
from finance_analysis.adapters.ml.cluster import HdbscanCluster
from finance_analysis.adapters.ml.http import build_models
from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
from finance_analysis.adapters.vector.numpy_index import NumpyIndex
from finance_analysis.adapters.wren.query import WrenQuery
from finance_analysis.application.operations import Operations
from finance_analysis.application.service import FasService
from finance_analysis.settings import Settings


def compose_service(settings: Settings, store, support, *, cpu) -> FasService:
    fixture = os.environ.get("FAS_FIXTURE_DIR")
    if fixture:
        builder = FixtureBuilder(Path(fixture))
    else:
        builder = HttpBuilder(settings, cpu=cpu)
    from finance_analysis.adapters.storage.trace_wiring import open_trace_tail

    pointer, retainer = open_trace_tail(settings)
    operations = Operations(settings, store, support)
    return FasService(
        settings,
        store,
        PyarrowParquet(),
        builder,
        WrenQuery(settings),
        support,
        models=build_models(settings),
        vector_index=NumpyIndex(),
        cluster=HdbscanCluster(),
        trace_pointer=pointer,
        trace_retainer=retainer,
        cpu=cpu,
        operations=operations,
    )
