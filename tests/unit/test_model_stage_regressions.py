"""Регрессии стадий CLM, батча embed и одного набора моделей на воркер."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from finance_analysis.adapters.queue import runtime as runtime_mod
from finance_analysis.adapters.queue.maintenance.learning import shutdown_cached
from finance_analysis.adapters.queue.runtime import (
    WorkerRuntime,
    current_worker_service,
)
from finance_analysis.application.learning import Learning
from finance_analysis.application.mapping_pipeline import (
    MappingPipeline,
    PipelineResult,
)
from finance_analysis.application.ports import Models
from finance_analysis.bootstrap import compose_service
from finance_analysis.domain.kernel import Deadline, ModelDegraded
from finance_analysis.domain.mapping import Candidate, RowEvidence
from finance_analysis.settings import Settings


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        FAS_DATA_DIR=str(tmp_path / "data"),
        FAS_REDIS_URL="redis://model-stage.invalid/0",
        FAS_S3_BUCKET=None,
        FAS_TRACE_RETENTION="analysis",
    )


def _pipeline(clm, *, timeout_sec: float = 10, calls: int = 8, concurrency: int = 4):
    settings = SimpleNamespace(
        clm_max_calls_per_book=calls,
        clm_timeout_sec=timeout_sec,
        clm_max_concurrency=concurrency,
        knn_k=5,
    )
    return MappingPipeline(Models(clm=clm), settings=settings)


def _jobs(count: int):
    package = SimpleNamespace(
        concepts={
            "a": SimpleNamespace(pref={"ru": "а"}, definition={}),
            "b": SimpleNamespace(pref={"ru": "б"}, definition={}),
        }
    )
    targets = [{"binding_key": f"r{index}"} for index in range(count)]
    evidence = {
        row["binding_key"]: RowEvidence(
            candidates=(Candidate("a", recall_cos=0.9), Candidate("b", recall_cos=0.9))
        )
        for row in targets
    }
    return package, targets, ["строка"] * count, evidence


async def test_adjudicate_does_not_call_clm_when_the_breaker_is_open_or_the_deadline_is_gone():
    class Open:
        async def breaker_state(self) -> str:
            return "open"

        async def choose_for_mapping(self, state, questions, *, deadline, reserve):
            del state, questions, deadline, reserve
            raise AssertionError("сеть при открытой цепи")

    package, targets, texts, evidence = _jobs(1)
    await _pipeline(Open())._adjudicate(
        "job",
        "run",
        targets,
        texts,
        evidence,
        package,
        Deadline.after_ms(5000),
        PipelineResult(),
        None,
        {},
    )
    assert evidence["r0"].degraded == ({"stage": "clm", "reason": "circuit_open"},)

    class Ready:
        async def choose_for_mapping(self, state, questions, *, deadline, reserve):
            del state, questions, deadline, reserve
            raise AssertionError("сеть без дедлайна")

    class Expired:
        def budget(self, timeout: float):
            del timeout

    package, targets, texts, evidence = _jobs(1)
    await _pipeline(Ready())._adjudicate(
        "job",
        "run",
        targets,
        texts,
        evidence,
        package,
        Expired(),
        PipelineResult(),
        None,
        {},
    )
    assert evidence["r0"].degraded == ({"stage": "clm", "reason": "deadline"},)


async def test_adjudicate_bounds_choice_by_clm_concurrency():
    current = {"n": 0, "peak": 0}

    class Clm:
        async def choose_for_mapping(self, state, questions, *, deadline, reserve):
            del state, questions, deadline
            await reserve()
            current["n"] += 1
            current["peak"] = max(current["peak"], current["n"])
            await asyncio.sleep(0)
            current["n"] -= 1
            return {
                "concept": {
                    "choice": "a",
                    "probabilities": {"a": 0.6, "b": 0.4, "none": 0.0},
                }
            }

    package, targets, texts, evidence = _jobs(201)
    result = PipelineResult()
    await _pipeline(Clm(), calls=201, concurrency=4)._adjudicate(
        "job",
        "run",
        targets,
        texts,
        evidence,
        package,
        Deadline.after_ms(5000),
        result,
        None,
        {},
    )
    assert result.clm_calls == 201
    assert current["peak"] <= 4


async def test_embed_batches_are_64_and_shots_use_the_embed_timeout():
    class Embed:
        def __init__(self) -> None:
            self.batches: list[int] = []

        async def embed(self, texts, *, deadline):
            self.batches.append(len(texts))
            self.deadline = deadline
            if len(texts) == 2:
                raise ModelDegraded("embed", "timeout")
            return [[0.1] for _ in texts]

    embed = Embed()
    learning = Learning.__new__(Learning)
    learning.models = Models(embed=embed)
    learning.settings = SimpleNamespace(
        embed_timeout_sec=2, clm_timeout_sec=10, knn_k=5
    )
    assert await learning._embed_or_none(["x"] * 66) == [None] * 66
    assert embed.batches == [64, 2]

    class ShotEmbed:
        async def embed(self, texts, *, deadline):
            del texts
            self.remaining = deadline.remaining()
            return [[0.2]]

    class Examples:
        async def search(self, vectors, k):
            del vectors, k
            return [[]]

    shot = ShotEmbed()
    learning.models = Models(embed=shot)
    learning.examples = Examples()
    await learning._with_shots("метка", "состояние")
    assert 1.5 < shot.remaining < 2.5


async def test_worker_shares_one_models_and_rolls_the_lease_back(tmp_path, monkeypatch):
    from finance_analysis.adapters.builder.http import HttpBuilder
    from finance_analysis.adapters.queue.maintenance import learning as learning_tasks
    from finance_analysis.application.service import FasService

    built = {"n": 0}
    door = SimpleNamespace(closed=False)

    async def close_door() -> None:
        door.closed = True

    door.aclose = close_door
    models = Models(embed=SimpleNamespace(endpoint=door))

    def fake_build(_settings):
        built["n"] += 1
        return models

    closed = []

    async def close_builder(self) -> None:
        closed.append("builder")

    monkeypatch.setattr(runtime_mod, "build_models", fake_build)
    monkeypatch.setattr(HttpBuilder, "aclose", close_builder)
    runtime = WorkerRuntime(
        settings=_settings(tmp_path),
        redis=object(),
        store=object(),
        schedule=None,
        broker=None,
        locks=SimpleNamespace(cache_set=_unused),
        service_factory=compose_service,
    )
    previous = runtime_mod.RUNTIME
    runtime_mod.RUNTIME = runtime
    try:

        async def boom(self) -> None:
            del self
            raise RuntimeError("lease")

        monkeypatch.setattr(FasService, "refresh_owner_lease", boom)
        with pytest.raises(RuntimeError, match="lease"):
            await current_worker_service()
        assert door.closed is True
        assert closed == ["builder"]
        assert id(runtime) not in learning_tasks.SERVICE
        assert id(runtime) not in learning_tasks.MODELS

        entered = asyncio.Event()
        release = asyncio.Event()
        refreshes = {"n": 0}

        async def refresh(self) -> None:
            refreshes["n"] += 1
            if refreshes["n"] == 1:
                entered.set()
                await release.wait()

        monkeypatch.setattr(FasService, "refresh_owner_lease", refresh)
        compose_calls = {"n": 0}

        def counting(*args, **kwargs):
            compose_calls["n"] += 1
            return compose_service(*args, **kwargs)

        runtime.service_factory = counting
        first = asyncio.create_task(current_worker_service())
        await entered.wait()
        second = asyncio.create_task(current_worker_service())
        await asyncio.sleep(0)
        assert compose_calls["n"] == 1
        release.set()
        left = await first
        right = await second
        assert left is right
        assert compose_calls["n"] == 1
        learning, _glossary, _cal = await learning_tasks._learning()
        assert learning.models is left.models is models
        assert built["n"] == 2
        await _stop(left)
    finally:
        runtime_mod.RUNTIME = previous
        learning_tasks.SERVICE.pop(id(runtime), None)
        learning_tasks.CACHE.pop(id(runtime), None)
        learning_tasks.CPU.pop(id(runtime), None)
        learning_tasks.MODELS.pop(id(runtime), None)


async def _unused(*_args, **_kwargs) -> None:
    return None


async def _stop(service) -> None:
    service.draining = True
    tasks = list(service._tasks)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    await shutdown_cached()
