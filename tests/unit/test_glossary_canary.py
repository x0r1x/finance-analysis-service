"""Canary не продвигает релиз без объёма и не роняет авто-предложение."""

from datetime import UTC, datetime, timedelta

from finance_analysis.adapters.ml.cluster import HdbscanCluster
from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
from finance_analysis.adapters.storage.store import LocalStore
from finance_analysis.adapters.vector.numpy_index import NumpyIndex
from finance_analysis.application.catalog import load_catalog, load_git_document
from finance_analysis.application.examples import ExampleStore
from finance_analysis.application.glossary import GlossaryStore
from finance_analysis.application.learning import Learning
from finance_analysis.application.ports import Models
from finance_analysis.domain.periods import canary_verdict, glossary_for_job
from finance_analysis.settings import Settings

CATALOG = load_catalog()


def _learning(tmp_path, **settings):
    store = LocalStore(tmp_path)
    configured = Settings(FAS_REDIS_URL="redis://unused", **settings)
    glossary = GlossaryStore(
        store, model_type_max_labels=configured.model_type_max_labels
    )
    learning = Learning(
        store,
        PyarrowParquet(),
        glossary,
        ExampleStore(store, PyarrowParquet(), NumpyIndex(), model=""),
        Models(),
        HdbscanCluster(),
        configured,
    )
    return learning, glossary


async def _confirm(learning, job: str, actor: str, profile: str):
    rows = {
        "k": {
            "binding_key": "k",
            "row_key": "k",
            "label": "Lender cash",
            "label_path_text": "Lender cash",
        }
    }
    record = {
        "seq": 1,
        "type": "concept.confirmed",
        "binding_key": "k",
        "value": "cfads",
        "actor": {"user_id": actor},
    }
    await learning.record_decisions(
        job,
        [record],
        rows=rows,
        bindings={},
        events=[record],
        profile=profile,
        glossary_version="g",
        package=CATALOG,
    )


def test_canary_verdict_waits_without_volume_or_time():
    since = datetime(2026, 1, 1, tzinfo=UTC)
    kwargs = {"hours": 48, "min_books": 10, "min_rows": 200, "max_hours": 168}
    assert (
        canary_verdict(since, 10, 200, since + timedelta(hours=48), **kwargs)
        == "promote"
    )
    assert (
        canary_verdict(since, 9, 200, since + timedelta(hours=49), **kwargs) == "wait"
    )
    assert (
        canary_verdict(since, 10, 200, since + timedelta(hours=47), **kwargs) == "wait"
    )
    assert canary_verdict(since, 1, 1, since + timedelta(hours=200), **kwargs) == "wait"
    assert (
        canary_verdict(since, 10, 200, since + timedelta(hours=200), **kwargs) == "wait"
    )


def test_canary_bucket_is_stable_and_share_zero_stays_active():
    head = {"active": "g-a", "canary": "g-c", "canary_share": 100}
    assert glossary_for_job(head, "job-1") == "g-c"
    assert glossary_for_job(head, "job-1") == glossary_for_job(head, "job-1")
    assert glossary_for_job({**head, "canary_share": 0}, "job-1") == "g-a"


async def test_auto_promote_stops_at_profile_canary(tmp_path):
    learning, glossary = _learning(tmp_path, GLOSSARY_AUTO_PROMOTE=True)
    await glossary.bootstrap()
    for job, actor in (("a", "u1"), ("b", "u2"), ("c", "u3")):
        await _confirm(learning, job, actor, "acme")
    result = await learning.mine(CATALOG, load_git_document())
    assert result["mode"] == "canary"
    head = await glossary.bootstrap()
    assert head["canary"] and head["canary"] != head["active"]
    document = await glossary.document(head["canary"])
    scoped = document["glossaries"]["cfads"]["scoped"]["acme"]["alt"]["en"]
    assert "Lender cash" in scoped
    assert "Lender cash" not in list(
        (document["glossaries"]["cfads"].get("alt") or {}).get("en") or []
    )
    again = await learning.mine(CATALOG, load_git_document())
    assert again["mode"] == "proposals" and again["candidates"] == 0
    assert (await glossary.bootstrap())["canary"] == head["canary"]


async def test_shadow_failure_keeps_auto_proposal(tmp_path):
    learning, glossary = _learning(tmp_path, GLOSSARY_AUTO_PROMOTE=True)

    async def deny(_version):
        return {"passed": False, "reasons": ["test"]}

    glossary.gate = deny
    await glossary.bootstrap()
    for job, actor in (("a", "u1"), ("b", "u2"), ("c", "u3")):
        await _confirm(learning, job, actor, "acme")
    result = await learning.mine(CATALOG, load_git_document())
    assert result["mode"] == "proposals"
    head = await glossary.bootstrap()
    assert head.get("canary") is None
    opened = [
        item
        for item in (await glossary.proposals())["proposals"]
        if item["origin"] == "auto"
    ]
    assert (
        opened and opened[0]["status"] == "open" and opened[0]["text"] == "Lender cash"
    )
