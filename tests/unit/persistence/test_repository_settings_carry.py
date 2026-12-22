from __future__ import annotations

import json

import pytest

from repowise.core.persistence.crud import keep_analysis_ran, upsert_repository

STAMPS = {"security": "2026-01-01T00:00:00+00:00", "dead_code": "2026-01-02T00:00:00+00:00"}
SUBMODULES = [{"path": "vendor/lib", "url": "https://example.com/lib.git"}]
STACK = ["python", "sqlite"]
OLD_SERVER_OWNED = {
    "analysis_ran_at": STAMPS,
    "unindexed_submodules": SUBMODULES,
    "tech_stack": STACK,
}
FORGED = {
    "analysis_ran_at": "forged",
    "unindexed_submodules": "forged",
    "tech_stack": "forged",
}


def test_carry_keeps_legacy_and_old_stamps_and_drops_forged_and_replaced_keys() -> None:
    old = json.dumps(
        {
            "legacy": 1,
            "analysis_ran_at": STAMPS,
            "tech_stack": STACK,
            "exclude_patterns": ["a"],
        }
    )

    kept = keep_analysis_ran(
        old, {"wiki_style": "x", "analysis_ran_at": "forged", "tech_stack": "forged"}
    )

    assert kept == {
        "legacy": 1,
        "wiki_style": "x",
        "analysis_ran_at": STAMPS,
        "tech_stack": STACK,
    }
    assert "exclude_patterns" not in kept


def test_new_value_replaces_a_legacy_key_it_names() -> None:
    kept = keep_analysis_ran(json.dumps({"legacy": 1, "other": 2}), {"legacy": 5})

    assert kept == {"legacy": 5, "other": 2}


@pytest.mark.parametrize("old_json", [None, "not json", "[]", "", "null", "3"])
def test_unreadable_old_row_drops_server_owned_keys_from_new(old_json) -> None:
    kept = keep_analysis_ran(old_json, {"wiki_style": "x", **FORGED})

    assert kept == {"wiki_style": "x"}


def test_old_row_without_server_owned_keys_stores_none_from_new() -> None:
    assert keep_analysis_ran(json.dumps({"legacy": 1}), FORGED) == {"legacy": 1}


def test_carry_does_not_mutate_its_inputs() -> None:
    new = {"wiki_style": "x", **FORGED}
    snapshot = dict(new)

    keep_analysis_ran(json.dumps(OLD_SERVER_OWNED), new)

    assert new == snapshot


async def test_upsert_create_drops_server_owned_keys(async_session) -> None:
    repo = await upsert_repository(
        async_session,
        name="r",
        local_path="/tmp/carry-create",
        url="",
        default_branch="main",
        settings={"wiki_style": "x", **FORGED},
    )

    assert json.loads(repo.settings_json) == {"wiki_style": "x"}


async def test_upsert_create_without_settings_stores_empty(async_session) -> None:
    repo = await upsert_repository(
        async_session, name="r", local_path="/tmp/carry-none", url="", default_branch="main"
    )

    assert json.loads(repo.settings_json) == {}


async def test_upsert_update_keeps_old_server_owned_keys_and_legacy(async_session) -> None:
    repo = await upsert_repository(
        async_session, name="r", local_path="/tmp/carry-update", url="", default_branch="main"
    )
    repo.settings_json = json.dumps({"legacy": 1, "exclude_patterns": ["a"], **OLD_SERVER_OWNED})
    await async_session.flush()

    updated = await upsert_repository(
        async_session,
        name="r",
        local_path="/tmp/carry-update",
        url="",
        default_branch="main",
        settings={"wiki_style": "x", **FORGED},
    )

    assert json.loads(updated.settings_json) == {
        "legacy": 1,
        "wiki_style": "x",
        **OLD_SERVER_OWNED,
    }


async def test_upsert_update_without_settings_leaves_row_alone(async_session) -> None:
    repo = await upsert_repository(
        async_session, name="r", local_path="/tmp/carry-leave", url="", default_branch="main"
    )
    stored = json.dumps({"legacy": 1, **OLD_SERVER_OWNED})
    repo.settings_json = stored
    await async_session.flush()

    updated = await upsert_repository(
        async_session, name="r2", local_path="/tmp/carry-leave", url="", default_branch="main"
    )

    assert updated.settings_json == stored

