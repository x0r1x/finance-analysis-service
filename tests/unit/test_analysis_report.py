"""Байты отчёта не плывут, формат берётся из query, выдуманная цифра модели не заменяет шаблон."""

import pytest

from finance_analysis.application.explain import narrate
from finance_analysis.application.report import (
    choose_format,
    render_json,
    render_markdown,
)
from finance_analysis.domain.kernel import NotAcceptable


def test_report_bytes_stay_put():
    result = {
        "analysis_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
        "status": "succeeded",
        "builder_ref": {"job_id": "book", "summary_etag": "abc"},
        "versions": {"fas": "0", "glossary": "g-0001"},
        "summary": {"text": "готово"},
        "result_data": {"ratios": [], "findings": [], "impact": None},
    }
    assert render_markdown(result) == render_markdown(result)
    assert "builder_ref" in render_markdown(result)
    assert render_json(result) == render_json(dict(reversed(list(result.items()))))


def test_choose_format_prefers_query():
    assert choose_format("md", "application/json", ("json", "md")) == "md"
    assert choose_format(None, "text/markdown", ("json", "md")) == "md"
    with pytest.raises(NotAcceptable):
        choose_format("xlsx", "*/*", ("json", "md"))


@pytest.mark.asyncio
async def test_narrate_keeps_template_when_the_model_invents_a_digit():
    items = [
        {
            "id": "summary",
            "code": "impact_completed",
            "params": {"drivers": 10},
            "title": None,
        }
    ]
    plain = await narrate(None, items, None)
    assert plain["summary"] == "impact_completed: drivers=10"

    class Stub:
        def __init__(self, text: str) -> None:
            self.text = text
            self.calls = 0

        async def complete(self, messages, deadline, max_tokens=800):
            self.calls += 1
            assert "10" not in messages[0]["content"]
            return self.text

    digit = Stub('{"summary": "нашёл 10 драйверов"}')
    assert (await narrate(digit, items, None))["summary"] == plain["summary"]
    named = Stub('{"summary": "найдено {drivers} драйверов"}')
    assert (await narrate(named, items, None))["summary"] == "найдено 10 драйверов"
    assert digit.calls == 1 and named.calls == 1

    class Down:
        async def complete(self, messages, deadline, max_tokens=800):
            raise RuntimeError("нет модели")

    assert (await narrate(Down(), items, None))["summary"] == plain["summary"]
    missing = Stub('{"summary": "{drivers.missing}"}')
    assert (await narrate(missing, items, None))["summary"] == plain["summary"]
    hidden = Stub('{"summary": "{drivers.__class__.__name__}"}')
    assert (await narrate(hidden, items, None))["summary"] == plain["summary"]
