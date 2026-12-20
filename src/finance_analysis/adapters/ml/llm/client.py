"""OpenAI-совместимый POST /v1/chat/completions. Только текст, числа LLM не выдаёт."""

from __future__ import annotations

import logging

from finance_analysis.adapters.ml.transport import Endpoint
from finance_analysis.domain.kernel import Deadline, ModelDegraded

LOG = logging.getLogger("fas.ml")


class HttpLlm:
    def __init__(self, endpoint: Endpoint, model: str) -> None:
        self.endpoint = endpoint
        self.model = model

    async def breaker_state(self) -> str:
        return self.endpoint.breaker.state()

    async def complete(
        self, messages: list[dict], *, deadline: Deadline, max_tokens: int = 800
    ) -> str:
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": 0,
        }
        body = await self.endpoint.post(
            "/v1/chat/completions", payload, deadline=deadline
        )
        try:
            text = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ModelDegraded("llm", "schema") from None
        if not isinstance(text, str):
            raise ModelDegraded("llm", "schema")
        LOG.info(
            "llm_completed",
            extra={
                "adapter": "ml",
                "model": self.model,
                "max_tokens": max_tokens,
                "response_length": len(text),
            },
        )
        return text
