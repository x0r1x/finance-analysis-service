"""Входы derive_key."""

from finance_analysis.domain.book import DERIVE_SCHEMA, derive_key_for


def test_sheet_roles_version_and_schema_change_derive_key():
    shared = {
        "state_seq": 0,
        "glossary_version": "none",
        "taxonomy_version": "core-1",
        "calibrator_version": "none",
        "embed_model": "",
        "rerank_model": "",
        "clm_model": "",
        "profile_version": "p-0",
        "model_types_version": "abc",
        "model_type_seq": 0,
    }
    left = derive_key_for(**shared, sheet_roles_version="aaa")
    assert derive_key_for(**shared, sheet_roles_version="aaa") == left
    assert derive_key_for(**shared, sheet_roles_version="bbb") != left
    assert (
        derive_key_for(**shared, sheet_roles_version="aaa", derive_schema="3") != left
    )
    assert derive_key_for(**shared) == derive_key_for(
        **shared, derive_schema=DERIVE_SCHEMA
    )
    assert DERIVE_SCHEMA == "2"
