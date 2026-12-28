"""`repowise update` must retire the cycles a fixed engine no longer finds.

The engine fix for #1294 only changes what the in-memory graph says. Two
persisted artifacts had no path back to agreement with it on an incremental
update, so a user who upgraded and ran `update` would keep being served the
false cycles: the `graph_node_membership` rows behind the Stats "largest cycle"
record, and the `graph_edges` rows the health engine rehydrates.
"""

from __future__ import annotations

import pytest

from repowise.core.persistence import (
    batch_upsert_graph_node_membership,
    get_scc_members,
)
from repowise.core.persistence.models import GraphNodeMembership
from tests.unit.persistence.helpers import insert_repo


@pytest.fixture
async def repo_id(async_session) -> str:
    repo = await insert_repo(async_session)
    return repo.id


@pytest.mark.asyncio
class TestMembershipPrune:
    async def test_node_that_left_a_cycle_loses_its_row(self, async_session, repo_id) -> None:
        await batch_upsert_graph_node_membership(
            async_session,
            repo_id,
            {
                "a.go": {"node_type": "file", "scc_id": 0, "scc_size": 2},
                "b.go": {"node_type": "file", "scc_id": 0, "scc_size": 2},
            },
        )
        assert set((await get_scc_members(async_session, repo_id)).get(0, [])) == {"a.go", "b.go"}

        # Re-run after the fix: the cycle is gone, so the snapshot is empty.
        await batch_upsert_graph_node_membership(async_session, repo_id, {})
        rows = (
            await async_session.execute(
                GraphNodeMembership.__table__.select().where(
                    GraphNodeMembership.repository_id == repo_id
                )
            )
        ).fetchall()
        assert rows == []
        assert (await get_scc_members(async_session, repo_id)) == {}

    async def test_surviving_nodes_are_kept_and_updated(self, async_session, repo_id) -> None:
        await batch_upsert_graph_node_membership(
            async_session,
            repo_id,
            {
                "a.go": {"node_type": "file", "scc_id": 0, "scc_size": 3},
                "b.go": {"node_type": "file", "scc_id": 0, "scc_size": 3},
                "c.go": {"node_type": "file", "scc_id": 0, "scc_size": 3},
            },
        )
        await batch_upsert_graph_node_membership(
            async_session,
            repo_id,
            {
                "a.go": {"node_type": "file", "scc_id": 0, "scc_size": 2},
                "b.go": {"node_type": "file", "scc_id": 0, "scc_size": 2},
            },
        )
        assert set((await get_scc_members(async_session, repo_id)).get(0, [])) == {"a.go", "b.go"}
