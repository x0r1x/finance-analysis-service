"""HTTP rerank. Ответ → [(index, score)]."""

from __future__ import annotations

import math

from finance_analysis.adapters.ml.reranker.dialects import rerank_request
from finance_analysis.adapters.ml.transport import Endpoint
from finance_analysis.domain.kernel import Deadline, ModelDegraded


class HttpRerank:
    def __init__(self, endpoint: Endpoint, model: str, dialect: str) -> None:
        self.endpoint = endpoint
        self.model = model
        self.dialect = dialect

    async def rerank(self, query: str, documents: list[str], *, deadline: Deadline, top_n: int) -> list[tuple[int, float]]:
        if not documents:
            return []
        path, payload, score_key = rerank_request(self.dialect, self.model, query, documents, top_n)
        body = await self.endpoint.post(path, payload, deadline=deadline)
        if self.dialect == "tei":
            rows = body if isinstance(body, list) else None
        else:
            rows = body.get("results") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise ModelDegraded("rerank", "schema")
        out = []
        for item in rows:
            if not isinstance(item, dict):
                raise ModelDegraded("rerank", "schema")
            index, score = item.get("index"), item.get(score_key)
            if not isinstance(index, int) or not 0 <= index < len(documents) or not isinstance(score, int | float):
                raise ModelDegraded("rerank", "schema")
            if not math.isfinite(float(score)):
                raise ModelDegraded("rerank", "schema")
            out.append((index, float(score)))
        out.sort(key=lambda pair: -pair[1])
        return out[:top_n]
