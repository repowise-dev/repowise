"""get_why offers the discovery pass once while no decision is in force.

Only under ``decisions.mode: full``, once setup is done, outside a host that
embeds the tools, once per connection. The same count goes on the call's
telemetry as a range, with the call's shape and the rows it served.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from repowise.core.analysis.decisions.lifecycle import AGREEMENT_KIND, AGREEMENT_SCOPE
from repowise.core.persistence.crud import bulk_upsert_decisions
from repowise.core.persistence.crud.authority import accept_decision
from repowise.core.persistence.models import DecisionRecord
from repowise.server.mcp_server import _state
from repowise.server.mcp_server._savings import interaction, wrapper
from repowise.server.mcp_server.tool_why import seed


async def _add(session, repo_id: str, title: str, *, accept: bool) -> None:
    await bulk_upsert_decisions(
        session,
        repo_id,
        [
            {
                "title": title,
                "decision": f"{title}: do the thing",
                "rationale": "because the alternative was measured slower",
                "source": "session",
                "status": "proposed",
                "affected_files": ["src/a.py"],
                "evidence_file": "src/a.py",
                "confidence": 0.7,
                "verification": "exact",
                "source_quote": title,
            }
        ],
    )
    if accept:
        record = (
            await session.execute(select(DecisionRecord).where(DecisionRecord.title == title))
        ).scalar_one()
        await accept_decision(session, record, accepter="tester", scope=["src/a.py"])
    await session.commit()


def _setup(root, **answer) -> None:
    (root / ".repowise" / "setup.json").write_text(json.dumps(answer), encoding="utf-8")


class _Connection:
    """A stand-in MCP session object: weak-referenceable, one per connection."""


@pytest.fixture
def served(tmp_path, factory, monkeypatch):
    """Serve get_why's seed step from *tmp_path* over the test store, one connection."""
    (tmp_path / ".repowise").mkdir()
    _setup(tmp_path, completed=True)
    ctx = SimpleNamespace(path=tmp_path, session_factory=factory)

    async def resolve(_repo):
        return ctx

    connection = _Connection()
    monkeypatch.setattr(seed, "_resolve_repo_context", resolve)
    monkeypatch.setattr(interaction, "_session", lambda: connection)
    monkeypatch.setattr(seed, "_telemetry_on", lambda: True)
    return tmp_path


async def _call(result: dict, repo: str | None = None) -> tuple[dict, dict]:
    with interaction.begin("get_why"):
        await seed.seed_and_note(result, repo)
        props = wrapper._telemetry_properties("get_why", result, 1)
    return result, props


@pytest.mark.asyncio
async def test_the_count_is_zero_with_no_authority_row(session, factory, repo_id):
    await _add(session, repo_id, "Background only", accept=False)
    assert await seed.decisions_in_force(factory) == 0


@pytest.mark.asyncio
async def test_the_count_follows_each_acceptance(session, factory, repo_id):
    await _add(session, repo_id, "First rule", accept=True)
    assert await seed.decisions_in_force(factory) == 1
    await _add(session, repo_id, "Second rule", accept=True)
    assert await seed.decisions_in_force(factory) == 2


@pytest.mark.asyncio
async def test_a_repository_wide_agreement_is_in_force_too(session, factory, repo_id):
    title = "Every change ships with a test"
    await bulk_upsert_decisions(
        session,
        repo_id,
        [
            {
                "title": title,
                "decision": "Every change ships with a test",
                "rationale": "untested changes broke releases",
                "source": "session",
                "status": "proposed",
                "kind": AGREEMENT_KIND,
                "affected_files": [],
                "evidence_file": "CONTRIBUTING.md",
                "confidence": 0.7,
                "verification": "exact",
                "source_quote": title,
            }
        ],
    )
    record = (
        await session.execute(select(DecisionRecord).where(DecisionRecord.title == title))
    ).scalar_one()
    await accept_decision(session, record, accepter="tester", scope=[AGREEMENT_SCOPE])
    await session.commit()

    assert await seed.decisions_in_force(factory) == 1


@pytest.mark.asyncio
async def test_the_first_answer_with_none_in_force_offers_discovery_once(served, session, repo_id):
    first, props = await _call({"mode": "path"})
    second, _ = await _call({"mode": "search"})

    assert first["seed"] == seed.SEED_LINE
    assert "repowise decision discover" in first["seed"]
    assert "seed" not in second
    assert props["why_mode"] == "path"
    assert props["why_in_force_bucket"] == "0"
    assert props["why_results_bucket"] == "0"


@pytest.mark.asyncio
async def test_no_offer_once_a_decision_is_in_force(served, session, repo_id):
    await _add(session, repo_id, "A rule", accept=True)

    result, props = await _call({"mode": "health", "counts": {"active": 1}})

    assert "seed" not in result
    assert props["why_mode"] == "health"
    assert props["why_in_force_bucket"] == "1-9"
    assert "why_results_bucket" not in props  # the dashboard serves counts, not rows


@pytest.mark.asyncio
async def test_no_offer_once_the_person_declined_seeding(served, session, repo_id):
    from repowise.core.persistence.crud.analysis.setup_facts import dismiss_decisions_seed

    await dismiss_decisions_seed(session, repo_id)
    await session.commit()

    result, props = await _call({"mode": "path"})

    assert "seed" not in result
    assert props["why_in_force_bucket"] == "0"


@pytest.mark.asyncio
async def test_an_unreadable_decline_holds_the_offer_back(served, session, repo_id, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from repowise.core.persistence.crud.analysis import setup_facts

    async def unreadable(_session, _repo_id):
        raise OperationalError("select", {}, Exception("locked"))

    monkeypatch.setattr(setup_facts, "decisions_seed_declined", unreadable)
    result, _ = await _call({"mode": "path"})
    assert "seed" not in result


@pytest.mark.asyncio
async def test_no_offer_under_read_only(served, session, repo_id):
    (served / ".repowise" / "config.yaml").write_text(
        "decisions:\n  mode: 'read_only'\n", encoding="utf-8"
    )
    result, props = await _call({"mode": "path"})
    assert "seed" not in result
    assert props["why_in_force_bucket"] == "0"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        {},  # no setup answer yet
        {"docs_priced": True},  # only a step's own note, no ladder yet
        {"open": 3, "offer": None, "rungs_open": [1, 4]},  # before the agent's first call
        {"open": 2, "offer": "finish_setup", "rungs_open": [3]},
    ],
)
async def test_no_offer_while_setup_has_steps_left(served, session, repo_id, answer):
    (served / ".repowise" / "setup.json").unlink()
    if answer:
        _setup(served, **answer)
    result, _ = await _call({"mode": "path"})
    assert "seed" not in result

    # Not spent while setup came first: the first answer once it is done offers.
    _setup(served, open=0, rungs_open=[])
    result, _ = await _call({"mode": "path"})
    assert result["seed"] == seed.SEED_LINE


@pytest.mark.asyncio
async def test_a_declined_setup_pass_does_not_hold_the_offer_back(served, session, repo_id):
    _setup(served, open=2, rungs_open=[3], dismissed=True)
    result, _ = await _call({"mode": "path"})
    assert result["seed"] == seed.SEED_LINE


@pytest.mark.asyncio
async def test_no_offer_for_a_host_that_embeds_the_tools(served, session, repo_id):
    with _state.serving(SimpleNamespace(path=served)):
        result, _ = await _call({"mode": "path"})
    assert "seed" not in result


@pytest.mark.asyncio
async def test_a_workspace_call_reports_its_shape_and_no_count(served, session, repo_id):
    result, props = await _call({"mode": "search", "decisions": [{"id": "x"}]}, repo="all")
    assert "seed" not in result
    assert props["why_mode"] == "workspace"
    assert "why_in_force_bucket" not in props
    assert props["why_results_bucket"] == "1-2"


@pytest.mark.asyncio
async def test_a_reference_lookup_and_an_error_report_no_why_fields(served, session, repo_id):
    _, ref = await _call({"mode": "reference", "resolved": True})
    _, err = await _call({"error": "nope"})
    for props in (ref, err):
        assert not {k for k in props if k.startswith("why_")}


@pytest.mark.asyncio
async def test_without_telemetry_and_no_offer_due_the_store_is_not_read(
    served, session, repo_id, monkeypatch
):
    (served / ".repowise" / "config.yaml").write_text(
        "decisions:\n  mode: 'read_only'\n", encoding="utf-8"
    )
    monkeypatch.setattr(seed, "_telemetry_on", lambda: False)

    async def boom(_factory):
        pytest.fail("the store was read")

    monkeypatch.setattr(seed, "decisions_in_force", boom)
    _, props = await _call({"mode": "path"})
    assert props["why_mode"] == "path"
    assert "why_in_force_bucket" not in props


@pytest.mark.asyncio
async def test_no_session_means_no_note(served, session, repo_id, monkeypatch):
    monkeypatch.setattr(interaction, "_session", lambda: None)
    result, props = await _call({"mode": "path"})
    assert "seed" not in result
    assert props["why_in_force_bucket"] == "0"


@pytest.mark.asyncio
async def test_a_store_that_cannot_answer_leaves_the_note_unspent(
    served, session, repo_id, monkeypatch
):
    real = seed.decisions_in_force

    async def unreadable(_factory):
        return None

    monkeypatch.setattr(seed, "decisions_in_force", unreadable)
    result, props = await _call({"mode": "path"})
    assert "seed" not in result and "why_in_force_bucket" not in props
    monkeypatch.setattr(seed, "decisions_in_force", real)
    result, _ = await _call({"mode": "path"})
    assert result["seed"] == seed.SEED_LINE


@pytest.mark.parametrize(
    ("result", "bucket"),
    [
        ({"mode": "search"}, "0"),
        ({"mode": "path", "decisions": [], "candidates": [{}, {}, {}]}, "3+"),
        ({"mode": "search", "decisions": [{}, {}]}, "1-2"),
        (
            {
                "mode": "path",
                "target_context": {
                    "a.py": {"governing_decisions": [{}], "candidate_decisions": [{}]},
                    "b.py": {"candidate_decisions": [{}]},
                },
            },
            "3+",
        ),
    ],
)
def test_rows_served_are_a_range(result, bucket):
    with interaction.begin("get_why"):
        interaction.note_why_call("path")
        props = wrapper._telemetry_properties("get_why", result, 1)
    assert props["why_results_bucket"] == bucket


def test_only_fixed_labels_are_noted():
    with interaction.begin("get_why") as live:
        interaction.note_why_call("src/secret.py", 3)
        assert live.why_mode is None and live.why_in_force is None
        interaction.note_why_call("query", 12)
        assert (live.why_mode, live.why_in_force) == ("query", "10+")
        props = wrapper._telemetry_properties("get_why", {"mode": "search"}, 1)
    assert set(props) <= wrapper.MCP_TOOL_CALL_FIELDS
    assert props["why_in_force_bucket"] in interaction.WHY_IN_FORCE_BUCKETS
