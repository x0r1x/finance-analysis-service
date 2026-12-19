"""OpenAI-совместимый POST /v1/embeddings."""

from __future__ import annotations

import math

from finance_analysis.adapters.ml.transport import Endpoint
from finance_analysis.domain.kernel import Deadline, ModelDegraded


def _index(raw: object, size: int) -> int:
    if isinstance(raw, (bool, float)):
        raise ModelDegraded("embed", "schema")
    try:
        index = raw if isinstance(raw, int) else int(str(raw))
    except (ValueError, TypeError):
        raise ModelDegraded("embed", "schema") from None
    if not 0 <= index < size:
        raise ModelDegraded("embed", "schema")
    return index


def _vector(item: dict) -> list[float]:
    vector = item.get("embedding")
    if not isinstance(vector, list) or not vector:
        raise ModelDegraded("embed", "schema")
    values = []
    for coordinate in vector:
        if (
            isinstance(coordinate, bool)
            or not isinstance(coordinate, int | float)
            or not math.isfinite(float(coordinate))
        ):
            raise ModelDegraded("embed", "schema")
        values.append(float(coordinate))
    return values


class HttpEmbed:
    def __init__(self, endpoint: Endpoint, model: str) -> None:
        self.endpoint = endpoint
        self.model = model

    async def breaker_state(self) -> str:
        return self.endpoint.breaker.state()

    async def embed(self, texts: list[str], *, deadline: Deadline) -> list[list[float]]:
        if not texts:
            return []
        body = await self.endpoint.post(
            "/v1/embeddings", {"model": self.model, "input": texts}, deadline=deadline
        )
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list) or len(data) != len(texts):
            raise ModelDegraded("embed", "schema")
        seen: set[int] = set()
        ordered = []
        for item in data:
            if not isinstance(item, dict):
                raise ModelDegraded("embed", "schema")
            index = _index(item.get("index", 0), len(texts))
            if index in seen:
                raise ModelDegraded("embed", "schema")
            seen.add(index)
            ordered.append((index, _vector(item)))
        ordered.sort(key=lambda pair: pair[0])
        vectors = [vector for _, vector in ordered]
        if len({len(vector) for vector in vectors}) > 1:
            raise ModelDegraded("embed", "schema")
        return vectors
