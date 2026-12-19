"""Guard отвергает запись и не проводит дубль."""

from finance_analysis.application.semantic_guard import SemanticWriteGuard
from finance_analysis.domain.mapping import check_derived
from tests.conftest import JOB


async def test_guard_rejects_and_duplicates(tmp_path):
    from finance_analysis.adapters.storage.store import LocalStore
    from finance_analysis.domain.book import Actor

    store = LocalStore(tmp_path / "store")
    guard = SemanticWriteGuard(
        store, catalog=frozenset({"revenue"}), targets=frozenset({"row-1"})
    )
    unknown = await guard.append(
        JOB,
        target="row-1",
        event_type="concept.confirm",
        value="revenue",
        actor=Actor(),
        expected_seq=None,
        request_id="u",
        concept="revenue",
    )
    assert unknown.accepted is False
    assert unknown.code == "schema_invalid"
    outside = await guard.append(
        JOB,
        target="row-1",
        event_type="concept.set",
        value="other",
        actor=Actor(),
        expected_seq=None,
        request_id="c",
        concept="other",
    )
    assert outside.code == "concept_not_in_catalog"
    tables = {
        "bindings": [
            {
                "concept": "revenue",
                "effective_concept": "revenue",
                "is_primary": True,
                "row_key": "row-1",
            },
            {
                "concept": "revenue",
                "effective_concept": "revenue",
                "is_primary": True,
                "row_key": "row-2",
            },
        ]
    }
    primary = guard.review_derived(tables, row_keys=frozenset({"row-1", "row-2"}))
    assert primary.accepted is False
    assert primary.code == "concept_already_bound"
    remapped = check_derived(
        {
            "bindings": [
                {
                    "concept": "a",
                    "effective_concept": "b",
                    "is_primary": True,
                    "row_key": "row-1",
                },
                {
                    "concept": "c",
                    "effective_concept": "b",
                    "is_primary": True,
                    "row_key": "row-2",
                },
            ]
        },
        catalog=frozenset({"a", "b", "c"}),
        row_keys=frozenset({"row-1", "row-2"}),
    )
    assert remapped.code == "concept_already_bound"
    foreign = guard.review_derived(
        {
            "bindings": [
                {
                    "concept": "other",
                    "effective_concept": "other",
                    "is_primary": False,
                    "row_key": "row-1",
                }
            ]
        },
        row_keys=frozenset({"row-1"}),
    )
    assert foreign.code == "concept_not_in_catalog"
    first = await guard.append(
        JOB,
        target="row-1",
        event_type="concept.set",
        value="revenue",
        actor=Actor(),
        expected_seq=None,
        request_id="once",
        concept="revenue",
    )
    assert first.accepted and not first.duplicate
    second = await guard.append(
        JOB,
        target="row-1",
        event_type="concept.set",
        value="revenue",
        actor=Actor(),
        expected_seq=None,
        request_id="twice",
        concept="revenue",
    )
    assert second.accepted and second.duplicate
    assert len(await guard.read_all(JOB)) == 1
