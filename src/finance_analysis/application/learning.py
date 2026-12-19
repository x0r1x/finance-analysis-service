"""Рост глоссария из потока книг (§5.10.4, §5.11): сигналы, unmapped/, кластеры, предложения, glossary_mine.

По умолчанию glossary_mine только пишет предложения. При GLOSSARY_AUTO_PROMOTE=true метка профиля
или глобальный alt без конфликта идёт в один релиз и останавливается на canary.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from decimal import Decimal

import anyio

from finance_analysis.application import (
    learning_clusters,
    learning_decisions,
    learning_mine,
)
from finance_analysis.application.examples import AppendOnlyParquet
from finance_analysis.application.learning_support import (
    FACT_SLICE,
    label_is_known,
    labeling_input,
    lang_of,
)
from finance_analysis.application.learning_support import (
    absorb_facts as _absorb_facts,
)
from finance_analysis.application.learning_support import (
    labeling_from as _labeling_from,
)
from finance_analysis.application.mapping_pipeline import breathe

_FACT_SLICE = FACT_SLICE


class Learning:
    def __init__(
        self, store, parquet, glossary, examples, models, cluster, settings, *, cpu=None
    ) -> None:
        self.store = store
        self.parquet = parquet
        self.glossary = glossary
        self.examples = examples
        self.models = models
        self.cluster = cluster
        self.settings = settings
        self._cpu = cpu
        model = getattr(models.embed, "model", "") or "none"
        self.signals = AppendOnlyParquet(
            store,
            parquet,
            dataset="signals",
            prefix="glossary/signals/",
            sort_key="signal_id",
        )
        self.unmapped = AppendOnlyParquet(
            store,
            parquet,
            dataset="unmapped",
            prefix=f"unmapped/{model}/",
            sort_key="unmapped_id",
        )
        self.embed_model = model

    async def record_decisions(
        self,
        job_id: str,
        records: list[dict],
        *,
        rows: dict[str, dict],
        bindings: dict[str, dict],
        events: list[dict],
        profile: str | None,
        glossary_version: str,
        package,
    ) -> dict:
        return await learning_decisions.record_decisions(
            self,
            job_id,
            records,
            rows=rows,
            bindings=bindings,
            events=events,
            profile=profile,
            glossary_version=glossary_version,
            package=package,
        )

    async def proposals_rejected(self, rejected: list[dict]) -> None:
        return await learning_decisions.proposals_rejected(self, rejected)

    async def _signals(self, rows: list[dict]) -> None:
        return await learning_clusters.signals(self, rows)

    async def _embed_or_none(self, texts: list[str]) -> list[list[float] | None]:
        return await learning_clusters.embed_or_none(self, texts)

    async def _labeling(self, prepared, bindings, facts, links, package, identities):
        return await learning_clusters.labeling(
            self, prepared, bindings, facts, links, package, identities
        )

    async def _totals(self, facts) -> dict[str, Decimal]:
        totals: dict[str, Decimal] = {}
        batch = list(facts or [])
        for start in range(0, len(batch), _FACT_SLICE):
            chunk = batch[start : start + _FACT_SLICE]
            await breathe()

            def _part(chunk=chunk):
                return _abs_by_row(chunk)

            part = await anyio.to_thread.run_sync(_part, limiter=self._cpu)
            for key, amount in part.items():
                totals[key] = totals.get(key, Decimal(0)) + amount
        return totals

    async def after_derive(
        self,
        job_id: str,
        *,
        prepared: list[dict],
        bindings: list[dict],
        facts: list[dict],
        links: list[dict],
        embeddings: dict[str, list[float]],
        nearest: dict[str, str | None],
        package,
        glossary_version: str,
        profile: str | None,
        identities: dict[str, list[str]],
    ) -> dict:
        return await learning_clusters.after_derive(
            self,
            job_id,
            prepared=prepared,
            bindings=bindings,
            facts=facts,
            links=links,
            embeddings=embeddings,
            nearest=nearest,
            package=package,
            glossary_version=glossary_version,
            profile=profile,
            identities=identities,
        )

    async def cluster_unmapped(self, package) -> dict:
        return await learning_clusters.cluster_unmapped(self, package)

    async def _propose_cluster(self, members: list[dict], package) -> dict:
        return await learning_clusters.propose_cluster(self, members, package)

    async def _draft(self, texts: Counter, concept: str | None, package) -> dict | None:
        return await learning_clusters.draft(self, texts, concept, package)

    async def _choose_type(
        self, label: str, texts: Counter, concept: str | None, package
    ) -> dict:
        return await learning_clusters.choose_type(self, label, texts, concept, package)

    async def mine(self, package, document: dict) -> dict:
        return await learning_mine.mine_glossary(self, package, document)

    async def _propose(self, row: dict) -> None:
        return await learning_mine.propose(self, row)

    async def _with_shots(self, label: str, state: str) -> str:
        return await learning_mine.with_shots(self, label, state)

    async def _advance_canary(self) -> dict:
        return await learning_mine.advance_canary(self)

    async def _canary_rejected(self, head: dict, since: datetime) -> bool:
        return await learning_mine.canary_rejected(self, head, since)

    async def _canary_volume(self, version: str) -> tuple[int, int]:
        return await learning_mine.canary_volume(self, version)

    async def _coverage_rows(self, job_id: str, head: dict) -> int:
        return await learning_mine.coverage_rows(self, job_id, head)

    async def _recalibrate_if_due(self) -> dict:
        return await learning_mine.recalibrate_if_due(self)

    async def compact(self) -> dict:
        return await learning_mine.compact(self)


def _abs_by_row(facts: list[dict]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for fact in facts or []:
        number = fact.get("normalized_value")
        if number is None:
            number = fact.get("value_dec")
        if number is None or not fact.get("row_key"):
            continue
        totals[fact["row_key"]] = totals.get(fact["row_key"], Decimal(0)) + abs(
            Decimal(str(number))
        )
    return totals


__all__ = [
    "Learning",
    "_absorb_facts",
    "_labeling_from",
    "label_is_known",
    "labeling_input",
    "lang_of",
]
