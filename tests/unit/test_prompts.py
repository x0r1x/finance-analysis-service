"""Промпты моделей читаются из пакетных данных и сохраняют прежний текст."""

from __future__ import annotations

import json
from collections import Counter
from importlib.resources import files

from finance_analysis.application.explain import narrate
from finance_analysis.application.learning import Learning
from finance_analysis.application.mapping_pipeline import few_shot_state
from finance_analysis.application.ports import Models
from finance_analysis.application.prompts import load as prompt_load
from finance_analysis.settings import Settings

_NARRATE = (
    "Напиши по одной короткой фразе на id. Верни JSON-объект {id: фраза}. "
    "В фразе нет цифр. Числа обозначай плейсхолдерами {имя} из списка params. "
    "Вход: "
)


def test_prompt_documents_come_from_package_data():
    root = files("finance_analysis.application.prompts")
    for name in ("mapping_pipeline", "choose_type", "draft", "narrate"):
        loaded = json.loads(root.joinpath(f"{name}.json").read_text(encoding="utf-8"))
        assert prompt_load(name) == loaded
        assert prompt_load(name) is prompt_load(name)


def test_mapping_prompts_keep_clm_and_few_shot_text():
    spec = prompt_load("mapping_pipeline")
    assert spec["instructions"] == "Какому понятию соответствует строка?"
    assert spec["none"] == "Ни одно из перечисленных"
    assert few_shot_state("row", []) == "row"
    assert few_shot_state(
        "row", [(0.9, {"path_text": "CF › CFADS", "concept": "cfads"})]
    ) == ("row\nПримеры:\nCF › CFADS → cfads")


class _Llm:
    model = "llm"

    def __init__(self) -> None:
        self.messages = None

    async def complete(self, messages, *, deadline, max_tokens=800):
        self.messages = messages
        return "{}"


class _Clm:
    model = "clm"

    def __init__(self) -> None:
        self.state = None
        self.questions = None

    async def choose(self, state, questions, *, deadline):
        self.state = state
        self.questions = questions
        return {"type": {"choice": "book_local", "probabilities": {"book_local": 1.0}}}


class _Concept:
    def __init__(self, broader: str) -> None:
        self.broader = broader


def _learning(models) -> Learning:
    return Learning(
        object(),
        object(),
        object(),
        object(),
        models,
        object(),
        Settings(_env_file=None),
    )


async def test_draft_prompt_keeps_system_and_user():
    llm = _Llm()
    learning = _learning(Models(llm=llm))
    texts = Counter({"Комиссия": 2, "Fee": 1})
    assert await learning._draft(texts, "fee", None) == {}
    labels = "Комиссия; Fee"
    user = (
        "Метки строк финансовых моделей одного кластера: "
        + labels
        + ". Ближайшее понятие таксономии: fee."
        + ' Ответь JSON: {"pref": {"ru": "", "en": ""}, "definition": "", "broader": "", "unit": "", "expected_sign": ""}.'
    )
    assert llm.messages == [
        {"role": "system", "content": "Ты методолог финансовых моделей. Пиши кратко."},
        {"role": "user", "content": user},
    ]
    llm.messages = None
    assert await learning._draft(texts, None, None) == {}
    assert llm.messages[1]["content"].endswith(
        labels
        + "."
        + ' Ответь JSON: {"pref": {"ru": "", "en": ""}, "definition": "", "broader": "", "unit": "", "expected_sign": ""}.'
    )


async def test_choose_type_prompt_keeps_instructions_and_state():
    clm = _Clm()
    learning = _learning(Models(clm=clm))

    package = type("Package", (), {"concepts": {"fee": _Concept("debt")}})()

    texts = Counter({"Комиссия": 3})
    await learning._choose_type("Комиссия", texts, "fee", package)
    question = clm.questions["type"]
    assert question["instructions"] == "Что это за метка?"
    assert (
        question["criteria"]["not_a_concept"]
        == "Служебная строка, флаг или проверка, а не финансовое понятие"
    )
    assert question["criteria"]["book_local"] == "Понятие только этой модели"
    assert question["criteria"]["synonym_of:fee"] == "Синоним понятия fee"
    assert question["criteria"]["new_concept_under:debt"] == "Новое понятие внутри debt"
    assert clm.state == "Метки кластера: Комиссия"


class _Narrator:
    def __init__(self) -> None:
        self.messages = None

    async def complete(self, messages, *, deadline, max_tokens=800):
        self.messages = messages
        return "{}"


async def test_narrate_prompt_keeps_the_user_text():
    llm = _Narrator()
    items = [{"id": "summary", "code": "drivers", "params": {"drivers": 10}}]
    await narrate(llm, items, None)
    brief = [{"id": "summary", "code": "drivers", "params": ["drivers"]}]
    assert llm.messages == [
        {"role": "user", "content": _NARRATE + json.dumps(brief, ensure_ascii=False)}
    ]
