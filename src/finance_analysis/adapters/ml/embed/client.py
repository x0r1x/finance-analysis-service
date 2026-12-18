"""OpenAI-совместимый POST /v1/embeddings."""

from __future__ import annotations

from finance_analysis.adapters.ml.transport import Endpoint
from finance_analysis.domain.kernel import Deadline, ModelDegraded


class HttpEmbed:
    def __init__(self, endpoint: Endpoint, model: str) -> None:
        self.endpoint = endpoint
        self.model = model

    async def embed(self, texts: list[str], *, deadline: Deadline) -> list[list[float]]:
        if not texts:
            return []
        body = await self.endpoint.post("/v1/embeddings", {"model": self.model, "input": texts}, deadline=deadline)
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list) or len(data) != len(texts):
            raise ModelDegraded("embed", "schema")
        ordered = sorted(data, key=lambda item: int(item.get("index", 0)) if isinstance(item, dict) else 0)
        vectors = []
        for item in ordered:
            vector = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(vector, list) or not vector or not all(isinstance(x, int | float) for x in vector):
                raise ModelDegraded("embed", "schema")
            vectors.append([float(x) for x in vector])
        if len({len(vector) for vector in vectors}) > 1:
            raise ModelDegraded("embed", "schema")
        return vectors
