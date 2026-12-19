"""CLM-01 systemone: {model, state, questions} → {questions|answers: {name: {choice, probabilities}}}."""

from __future__ import annotations

from finance_analysis.adapters.ml.transport import Endpoint
from finance_analysis.domain.kernel import Deadline, ModelDegraded


class HttpClm:
    def __init__(self, endpoint: Endpoint, model: str) -> None:
        self.endpoint = endpoint
        self.model = model

    async def breaker_state(self) -> str:
        return self.endpoint.breaker.state()

    async def choose(
        self, state: str, questions: dict, *, deadline: Deadline
    ) -> dict[str, dict]:
        body = await self.endpoint.post(
            "",
            {"model": self.model, "state": state, "questions": questions},
            deadline=deadline,
        )
        return self._answers(body, questions)

    async def choose_for_mapping(
        self, state: str, questions: dict, *, deadline: Deadline, reserve
    ) -> dict[str, dict]:
        body = await self.endpoint.post_admitted(
            "",
            {"model": self.model, "state": state, "questions": questions},
            deadline=deadline,
            reserve=reserve,
        )
        return self._answers(body, questions)

    @staticmethod
    def _answers(body: dict, questions: dict) -> dict[str, dict]:
        answers = (
            body.get("questions") or body.get("answers")
            if isinstance(body, dict)
            else None
        )
        if not isinstance(answers, dict):
            raise ModelDegraded("clm", "schema")
        out = {}
        for name, question in questions.items():
            answer = answers.get(name)
            criteria = question.get("criteria") or {}
            if not isinstance(answer, dict):
                raise ModelDegraded("clm", "schema")
            choice = answer.get("choice")
            probabilities = answer.get("probabilities") or {}
            if choice not in criteria or not isinstance(probabilities, dict):
                raise ModelDegraded("clm", "schema")
            clean = {}
            for key, value in probabilities.items():
                if (
                    key not in criteria
                    or isinstance(value, bool)
                    or not isinstance(value, int | float)
                    or not 0 <= float(value) <= 1
                ):
                    raise ModelDegraded("clm", "schema")
                clean[key] = float(value)
            out[name] = {"choice": choice, "probabilities": clean}
        return out
