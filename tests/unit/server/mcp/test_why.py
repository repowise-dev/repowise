"""Unit tests for repowise MCP server tools.

Tests all 9 MCP tools using an in-memory SQLite database with pre-populated
test data, mirroring the conftest pattern from the REST API tests.
"""

from __future__ import annotations

import json

import pytest


@pytest.mark.asyncio
async def test_get_why_natural_language(setup_mcp):
    from repowise.server.mcp_server import get_why

    result = await get_why("why is JWT used for authentication")
    assert result["mode"] == "search"
    assert result["query"] == "why is JWT used for authentication"
    assert len(result["decisions"]) >= 1
    assert any("JWT" in d["title"] for d in result["decisions"])


@pytest.mark.asyncio
async def test_get_why_file_path(setup_mcp):
    from repowise.server.mcp_server import get_why

    result = await get_why("src/auth/service.py", include=["history"])
    assert result["mode"] == "path"
    assert result["path"] == "src/auth/service.py"
    # The JWT record has never been accepted, so it is a review request rather
    # than a rule, and it is in the lane that says so.
    assert result["decisions"] == []
    assert any(d["title"] == "Use JWT for authentication" for d in result["candidates"])
    assert "not rules" in result["candidates_note"]

    # Origin story
    origin = result["origin_story"]
    assert origin["available"] is True
    assert origin["primary_author"] == "Alice"
    assert origin["total_commits"] == 42
    assert len(origin["key_commits"]) >= 1
    assert len(origin["contributors"]) >= 1
    assert "Alice" in origin["summary"]

    # Alignment — dec1 names this file but nobody accepted it, so it counts as
    # a candidate and the file scores as ungoverned.
    alignment = result["alignment"]
    assert alignment["score"] == "none"
    assert alignment["governing_count"] == 0
    assert alignment["active_count"] == 0
    assert alignment["candidate_count"] >= 1
    assert "explanation" in alignment


@pytest.mark.asyncio
async def test_get_why_file_path_commit_decision_linkage(setup_mcp):
    from repowise.server.mcp_server import get_why

    result = await get_why("src/auth/service.py", include=["history"])
    origin = result["origin_story"]

    # "Add JWT support" says one of the title's three words, which does not
    # state the decision, so the record gets no evidence row. A row without
    # evidence would only repeat the decision lane.
    linked = origin["linked_decisions"]
    assert all(d["title"] != "Use JWT for authentication" for d in linked)
    assert all(d["evidence_commits"] for d in linked)


def test_a_commit_is_evidence_only_when_it_states_the_decision():
    """One shared word, or words every commit on the file shares, links nothing."""
    from repowise.server.mcp_server._helpers import _commits_matching_decision

    commits = [
        {"sha": "a1", "message": "fix(graph): bind a Java call on an unnamed object only by uniqueness"},
        {"sha": "a2", "message": "fix(graph): keep each call on a shared line as its own call site"},
        {"sha": "a3", "message": "feat(graph): type C++ calls on member fields from the class"},
        {"sha": "a4", "message": "feat(graph): resolve a call by a unique global match as the fallback tier"},
    ]
    decision = {"title": "Use unique global matches only as the fallback call-resolution tier"}

    matched = _commits_matching_decision(decision, commits)

    assert [c["sha"] for c in matched] == ["a4"]
    assert {"global", "fallback"} <= set(matched[0]["matching_keywords"])



def test_origin_story_serves_the_commit_that_states_a_governing_decision():
    """The linked row and the summary clause both name the stating commit."""
    from datetime import datetime
    from types import SimpleNamespace

    from repowise.server.mcp_server._helpers import _build_origin_story

    commits = [
        {"sha": "b1", "message": "Refactor auth flow", "author": "Alice", "date": "2026-03-15"},
        {"sha": "b2", "message": "Use JWT tokens for authentication", "author": "Bob", "date": "2026-02-10"},
    ]
    meta = SimpleNamespace(
        top_authors_json="[]",
        significant_commits_json=json.dumps(commits),
        primary_owner_name="Alice",
        primary_owner_commit_pct=0.6,
        commit_count_total=2,
        first_commit_at=datetime(2026, 2, 10),
        last_commit_at=datetime(2026, 3, 15),
        age_days=33,
    )
    governing = [
        {"title": "Use JWT for authentication"},
        {"title": "Keep sessions server side"},
    ]

    origin = _build_origin_story("src/auth/service.py", meta, governing)

    assert [d["title"] for d in origin["linked_decisions"]] == ["Use JWT for authentication"]
    assert [c["sha"] for c in origin["linked_decisions"][0]["evidence_commits"]] == ["b2"]
    assert "Governed by: Use JWT for authentication, Keep sessions server side." in origin["summary"]
    assert 'Commit "Use JWT tokens for authentication" by Bob is evidence for' in origin["summary"]


def test_origin_story_does_not_call_a_truncated_history_start_the_creation():
    """A shallow clone's cut (or the commit cap) is where history starts (#5160)."""
    from datetime import datetime
    from types import SimpleNamespace

    from repowise.server.mcp_server._helpers import _build_origin_story

    meta = SimpleNamespace(
        top_authors_json="[]",
        significant_commits_json="[]",
        primary_owner_name=None,
        primary_owner_commit_pct=None,
        commit_count_total=1,
        commit_count_capped=True,
        first_commit_at=datetime(2026, 10, 25),
        last_commit_at=None,
        age_days=6,
    )

    summary = _build_origin_story("a.py", meta, [])["summary"]

    assert "Created" not in summary
    assert summary.startswith("History starts ~2026-10-25 (older commits not indexed)")


@pytest.mark.asyncio
async def test_get_why_natural_language_with_targets(setup_mcp):
    from repowise.server.mcp_server import get_why

    # Search with targets — a record governing service.py and carrying the
    # question's words is boosted above one that only carries the words.
    result = await get_why(
        "why is JWT used for authentication",
        targets=["src/auth/service.py"],
    )
    assert result["mode"] == "search"
    assert len(result["decisions"]) >= 1

    # target_context should be present
    assert "target_context" in result
    ctx = result["target_context"]["src/auth/service.py"]
    assert ctx["origin"]["available"] is True
    assert ctx["origin"]["primary_author"] == "Alice"
    # Nobody has accepted the fixture's records, so they are candidates and the
    # rules lane is empty. Claiming otherwise is what this split exists to stop.
    assert ctx["governing_decisions"] == []
    assert ctx["candidate_decisions"]
    assert result["answer_basis"] != "decision"


@pytest.mark.asyncio
async def test_get_why_expanded_keyword_search(setup_mcp):
    from repowise.server.mcp_server import get_why

    # Search for "security" — should match via tags_json on dec1
    result = await get_why("security")
    assert result["mode"] == "search"
    # dec1 has tags=["auth", "security"], should be found
    assert len(result["decisions"]) >= 1
    assert any(d.get("title") == "Use JWT for authentication" for d in result["decisions"])


@pytest.mark.asyncio
async def test_get_why_file_no_git_metadata(setup_mcp):
    from repowise.server.mcp_server import get_why

    # middleware.py has no GitMetadata in the fixture
    result = await get_why("src/auth/middleware.py", include=["history"])
    assert result["mode"] == "path"
    origin = result["origin_story"]
    assert origin["available"] is False
    assert "No git history" in origin["summary"]

    # But it still has a record naming it (dec1 affects middleware.py), in the
    # candidate lane because nobody has accepted it.
    assert len(result["candidates"]) >= 1
    alignment = result["alignment"]
    assert alignment["governing_count"] == 0
    assert alignment["candidate_count"] >= 1


def _write(root, path: str) -> None:
    """Put *path* in the checkout, so path mode treats it as a real file."""
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text("x = 1\n", encoding="utf-8")


@pytest.mark.asyncio
async def test_get_why_file_ungoverned(session, setup_mcp, tmp_path):
    from repowise.core.persistence.crud.authority import accept_decision
    from repowise.core.persistence.models import DecisionRecord
    from repowise.server.mcp_server import get_why

    # An accepted decision exists, just not one naming this file.
    await accept_decision(
        session, await session.get(DecisionRecord, "dec2"), accepter="test", evidence=["pr#1"]
    )
    await session.flush()
    _write(tmp_path, "src/other/utils.py")

    # Use a path that has no decisions — triggers git archaeology fallback
    result = await get_why("src/other/utils.py", include=["history"])
    assert result["mode"] == "path"
    assert result["alignment"]["score"] == "none"
    assert "ungoverned" in result["alignment"]["explanation"]

    # Git archaeology fallback should be triggered
    assert "git_archaeology" in result
    arch = result["git_archaeology"]
    assert arch["triggered"] is True
    assert "summary" in arch
    assert "file_commits" in arch
    assert "cross_references" in arch
    assert "git_log" in arch


@pytest.mark.asyncio
async def test_get_why_says_when_the_index_has_no_accepted_decisions(setup_mcp, tmp_path):
    """With nothing accepted anywhere, "ungoverned" would blame the file."""
    from repowise.server.mcp_server import get_why

    _write(tmp_path, "src/other/utils.py")
    result = await get_why("src/other/utils.py", include=["history"])

    explanation = result["alignment"]["explanation"]
    assert "holds no decision in force" in explanation
    assert "ungoverned" not in explanation


@pytest.mark.asyncio
async def test_get_why_path_not_found_skips_archaeology(setup_mcp):
    """A path in neither the checkout nor git history gets a short answer."""
    from repowise.server.mcp_server import get_why

    result = await get_why("src/nowhere/typo.py")

    assert result["mode"] == "path"
    assert "Path not found" in result["error"]
    assert "git_archaeology" not in result
    assert "alignment" not in result


def test_a_path_outside_the_checkout_is_not_on_disk(tmp_path):
    """Absolute paths, ``..`` escapes and symlinks out are not in the checkout."""
    from repowise.server.mcp_server.tool_why.path_mode import _maybe_on_disk

    root = tmp_path / "repo"
    _write(root, "src/a.py")
    _write(tmp_path, "outside.py")

    assert _maybe_on_disk(root, "src/a.py")
    assert not _maybe_on_disk(root, str(tmp_path / "outside.py"))
    assert not _maybe_on_disk(root, "../outside.py")
    try:
        (root / "link.py").symlink_to(tmp_path / "outside.py")
    except OSError:
        pytest.skip("symlinks need privileges on this platform")
    assert not _maybe_on_disk(root, "link.py")


@pytest.mark.asyncio
async def test_get_why_fallback_with_cross_references(setup_mcp, tmp_path):
    from repowise.server.mcp_server import get_why

    # A new file with no history yet: on disk, absent from git metadata.
    _write(tmp_path, "src/auth/new_handler.py")

    # src/auth/service.py has git metadata with commits mentioning "auth"
    # Query a nonexistent auth file — cross-references should find commits
    # from service.py that mention "auth" terms
    result = await get_why("src/auth/new_handler.py", include=["history"])
    assert result["mode"] == "path"
    assert len(result["decisions"]) == 0  # No decisions for this file

    arch = result["git_archaeology"]
    assert arch["triggered"] is True
    # Cross-references may find commits from service.py whose messages
    # contain "auth" (matching the path stem "new_handler" won't match,
    # but the file_commits will still be empty since no git metadata exists)
    assert isinstance(arch["cross_references"], list)


@pytest.mark.asyncio
async def test_get_why_targets_fallback(setup_mcp):
    from repowise.server.mcp_server import get_why

    # Search with a target that has no governing decisions
    result = await get_why(
        "why does this exist",
        targets=["src/other/unknown.py"],
    )
    assert result["mode"] == "search"
    ctx = result["target_context"]["src/other/unknown.py"]
    assert len(ctx["governing_decisions"]) == 0
    # Fallback should trigger
    assert "git_archaeology" in ctx
    assert ctx["git_archaeology"]["triggered"] is True


@pytest.mark.asyncio
async def test_get_why_no_args(setup_mcp):
    from repowise.server.mcp_server import get_why

    result = await get_why()
    assert result["mode"] == "health"
    assert "summary" in result
    assert "counts" in result
    assert "proposed_awaiting_review" in result
    assert "ungoverned_hotspots" in result


@pytest.mark.asyncio
async def test_one_target_and_no_query_answers_about_that_target(setup_mcp):
    """A named file with nothing asked about it is a question about that file.

    The no-query branch reached the health dashboard before it looked at
    targets, so this returned the same repo-wide summary for every file — an
    answer that never mentioned what was asked about.
    """
    from repowise.server.mcp_server import get_why

    result = await get_why(targets=["src/auth/service.py"])

    assert result["mode"] == "path"
    assert result["path"] == "src/auth/service.py"
    assert result["candidates"]


@pytest.mark.asyncio
async def test_targets_and_no_query_differ_by_target(setup_mcp):
    """Two different files must not produce one answer.

    The dashboard is byte-identical whatever it is asked about, so equality
    here is the whole symptom rather than a proxy for it.
    """
    from repowise.server.mcp_server import get_why

    first = await get_why(targets=["src/auth/service.py"])
    second = await get_why(targets=["src/db/models.py"])

    assert first != second


@pytest.mark.asyncio
async def test_every_target_is_answered_when_several_are_named(setup_mcp):
    """Answering only the first target would be the same silent drop, halved."""
    from repowise.server.mcp_server import get_why

    targets = ["src/auth/service.py", "src/db/models.py"]
    result = await get_why(targets=targets)

    assert result["mode"] == "path"
    assert result["paths"] == targets
    assert sorted(result["target_context"]) == sorted(targets)


@pytest.mark.asyncio
async def test_get_why_module_path(setup_mcp):
    from repowise.server.mcp_server import get_why

    result = await get_why("src/db")
    assert result["mode"] == "path"
    assert len(result["candidates"]) >= 1
    assert any(d["title"] == "SQLAlchemy as ORM" for d in result["candidates"])


@pytest.mark.asyncio
async def test_get_why_directory_origin_rolls_up_its_files(setup_mcp):
    """A directory has no git row of its own; its files' rows are its history."""
    from repowise.server.mcp_server import get_why

    origin = (await get_why("src/", include=["history"]))["origin_story"]
    assert origin["available"] is True
    assert origin["scope"] == "directory"
    assert origin["files_with_history"] == 2
    assert (origin["first_commit"], origin["last_commit"]) == ("2025-01-01", "2026-03-15")
    assert [c["sha"] for c in origin["key_commits"]] == ["abc1234", "def5678", "111aaa"]
    # Per-file totals and owners do not add up to a directory's, so none is claimed.
    assert "total_commits" not in origin and "primary_author" not in origin
    assert "No git history" not in origin["summary"]


@pytest.mark.asyncio
async def test_get_why_target_cards_roll_up_a_directory(setup_mcp):
    from repowise.server.mcp_server import get_why

    result = await get_why(targets=["src/db", "src/auth/service.py"], include=["history"])
    db = result["target_context"]["src/db"]["origin"]
    assert db["scope"] == "directory"
    assert db["files_with_history"] == 1
    assert result["target_context"]["src/auth/service.py"]["origin"]["total_commits"] == 42


def test_directory_origin_lists_a_shared_commit_once():
    from types import SimpleNamespace

    from repowise.server.mcp_server._directory import _build_directory_origin

    shared = '[{"sha": "s1", "date": "2026-01-02", "message": "m", "author": "a"}]'
    metas = [
        SimpleNamespace(first_commit_at=None, last_commit_at=None, significant_commits_json=shared)
        for _ in range(2)
    ]
    origin = _build_directory_origin("pkg", metas, [])
    assert len(origin["key_commits"]) == 1
    assert origin["first_commit"] == "unknown"
    assert _build_directory_origin("pkg", [], [])["available"] is False


def test_directory_rows_skip_excluded_files_and_sibling_prefixes():
    from types import SimpleNamespace

    import pathspec

    from repowise.server.mcp_server._directory import _rows_under

    rows = [
        SimpleNamespace(file_path=p)
        for p in ("src/db/models.py", "src/dbx/other.py", "src/db/vendor/lib.py")
    ]
    spec = pathspec.PathSpec.from_lines("gitwildmatch", ["vendor/"])
    for query in ("src/db", "src/db/", "./src/db", r"src\db"):
        assert [m.file_path for m in _rows_under(query, rows, spec)] == ["src/db/models.py"]
    assert len(_rows_under(".", rows, None)) == 3


@pytest.mark.asyncio
async def test_get_why_path_surfaces_code_rationale(setup_mcp, tmp_path):
    """Ungoverned file whose 'why' lives in a code comment → code_rationale."""
    import repowise.server.mcp_server as mcp_mod
    from repowise.server.mcp_server import get_why

    # Point the repo root at a real dir holding a rationale-bearing source file.
    (tmp_path / "src" / "other").mkdir(parents=True)
    (tmp_path / "src" / "other" / "widget.py").write_text(
        "# We poll every 5s instead of using a webhook because the upstream\n"
        "# service drops connections behind their proxy.\n"
        "POLL_INTERVAL = 5\n",
        encoding="utf-8",
    )
    mcp_mod._repo_path = str(tmp_path)

    result = await get_why("src/other/widget.py", include=["history"])
    assert result["mode"] == "path"
    assert len(result["decisions"]) == 0  # ungoverned → fallback fires
    assert "code_rationale" in result
    top = result["code_rationale"][0]
    assert "webhook" in top["comment"]
    assert top["path"] == "src/other/widget.py"
    assert top["lines"][0] == 1


@pytest.mark.asyncio
async def test_get_why_targets_surfaces_code_rationale(setup_mcp, tmp_path):
    """Search with a target lacking decisions → mine the target's comments."""
    import repowise.server.mcp_server as mcp_mod
    from repowise.server.mcp_server import get_why

    (tmp_path / "src" / "other").mkdir(parents=True)
    (tmp_path / "src" / "other" / "cache.py").write_text(
        "import time\n"
        "# TTL is 30s because shorter windows thrash the backing store\n"
        "TTL = 30\n",
        encoding="utf-8",
    )
    mcp_mod._repo_path = str(tmp_path)

    result = await get_why("why this ttl value", targets=["src/other/cache.py"])
    assert result["mode"] == "search"
    assert "code_rationale" in result
    assert any("thrash" in r["comment"] for r in result["code_rationale"])


@pytest.mark.asyncio
async def test_get_why_semantic_decision_namespace_filtering(session, setup_mcp):
    """The semantic window feeds documentation only; decisions come from the store.

    A decision vector in the window is either a record that already cleared the
    relevance floor as a keyword match, or one below it. Serving the second
    after a correct hit is the unrelated tail an agent learns to ignore, so
    only the stored, floored record is served, and no decision-namespace page
    leaks into documentation.
    """
    import json

    import repowise.server.mcp_server as mcp_mod
    from repowise.core.analysis.decision_semantic_match import DECISION_VECTOR_PREFIX
    from repowise.core.persistence.models import DecisionRecord
    from repowise.server.mcp_server import get_why

    session.add(
        DecisionRecord(
            id="dec-redis",
            repository_id=setup_mcp,
            title="Redis for caching",
            status="proposed",
            context="caching",
            decision="Use Redis for caching",
            rationale="Redis caching reduces latency",
            affected_files_json=json.dumps([]),
            affected_modules_json=json.dumps([]),
            source="pr",
            confidence=0.8,
            staleness_score=0.0,
        )
    )
    await session.flush()

    vs = mcp_mod._vector_store

    # Insert a decision under the decision: namespace
    await vs.embed_and_upsert(
        f"{DECISION_VECTOR_PREFIX}dec-vec-1",
        "Use Redis for caching to reduce latency",
        {
            "title": "Use Redis for caching",
            "page_type": "decision_record",
            "target_path": "",
            "content": "Use Redis for caching to reduce latency",
        },
    )

    # Insert a noise page (no decision: prefix) with similar text
    await vs.embed_and_upsert(
        "file_page:src/cache/redis.py",
        "Redis caching implementation module",
        {
            "title": "Redis Cache Module",
            "page_type": "file_page",
            "target_path": "src/cache/redis.py",
            "content": "Redis caching implementation module",
        },
    )

    result = await get_why("why use Redis for caching")
    assert result["mode"] == "search"

    decision_ids = [d["id"] for d in result["decisions"]]
    assert decision_ids == ["dec-redis"]
    docs = [d["page_id"] for d in result.get("related_documentation", [])]
    assert not any(page.startswith(DECISION_VECTOR_PREFIX) for page in docs)


# ---------------------------------------------------------------------------
# Path-mode cap and projection
#
# Before this, path mode inlined every governing record whole: on a bug-magnet
# file that measured 81 854 chars, over the MCP host cap, which rejects rather
# than truncates — so the mode that answers "what governs this file right
# before I edit it" hard-failed on exactly the files it exists for.
# ---------------------------------------------------------------------------


async def _seed_bulky_decisions(session, rid: str, path: str, count: int) -> None:
    """``count`` records governing *path*, each as heavy as a real one gets.

    Every one is accepted, because these fixtures exist to press the transport
    budget with the lane an agent actually reads. Seeding them as candidates
    would test the budget against a lane the fitter sheds first.
    """
    import json

    from repowise.core.persistence.crud.authority import accept_decision
    from repowise.core.persistence.models import DecisionRecord

    records = []
    for i in range(count):
        record = DecisionRecord(
            id=f"bulk{i}",
            repository_id=rid,
            title=f"Bulky decision {i}",
            status="active",
            context="ctx " * 200,
            decision="dec " * 200,
            rationale="why " * 200,
            affected_files_json=json.dumps([path] + [f"src/f{i}/{n}.py" for n in range(60)]),
            affected_modules_json=json.dumps([]),
            source="pr",
            confidence=0.5,
            staleness_score=0.0,
        )
        session.add(record)
        records.append(record)
    await session.flush()
    for i, record in enumerate(records):
        # Mined from a pull request, so the acceptance has to cite what the
        # accepter went on; only a hand-typed record is its own provenance.
        await accept_decision(
            session, record, accepter="test", evidence=[f"pr#{i}"]
        )
    await session.flush()


@pytest.mark.asyncio
async def test_get_why_path_fits_the_transport_budget(session, setup_mcp):
    from repowise.server.mcp_server import get_why
    from repowise.server.mcp_server._budget import effective_char_budget

    await _seed_bulky_decisions(session, setup_mcp, "src/auth/service.py", 30)

    result = await get_why("src/auth/service.py")

    import json as _json

    assert len(_json.dumps(result, default=str)) <= effective_char_budget()


@pytest.mark.asyncio
async def test_get_why_path_fits_a_narrowed_host_cap(session, setup_mcp, monkeypatch, tmp_path):
    """The cap alone is not the guarantee — free text is what the budget bounds.

    A user who lowers ``MAX_MCP_OUTPUT_TOKENS`` pulls the ceiling under the
    projection, which is the case the fixed caps cannot cover on their own.
    """
    import json as _json

    from repowise.server.mcp_server import get_why
    from repowise.server.mcp_server._budget import collector as collector_mod
    from repowise.server.mcp_server._budget import effective_char_budget

    monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", "2000")
    # Drops are recoverable, which means they are written somewhere — send
    # them to tmp_path instead of the developer's own ~/.repowise.
    monkeypatch.setattr(
        collector_mod, "default_store_path", lambda start=None: tmp_path / "omissions.db"
    )
    await _seed_bulky_decisions(session, setup_mcp, "src/auth/service.py", 30)

    result = await get_why("src/auth/service.py")

    assert result["truncated"] is True
    assert result["dropped_decisions"]
    assert len(_json.dumps(result, default=str)) <= effective_char_budget()


def test_path_final_fit_composes_episode_construction_counts(tmp_path, monkeypatch):
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server.tool_why import _fit_path_response

    monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", "2000")
    response = {
        "mode": "path",
        "path": "src/large.py",
        "decisions": [],
        "episodes": [
            {"subject": f"episode-{index}", "recorded": "x" * 5000}
            for index in range(3)
        ],
        "episodes_total": 8,
        "episodes_emitted": 3,
        "episodes_reduced_reason": "construction_cap",
        "episodes_truncated": True,
        "episodes_omitted": 5,
        "_meta": {},
    }
    collector = OmissionCollector(
        "get_why", store_path=tmp_path / "omissions.sqlite3"
    )

    result = _fit_path_response(response, tmp_path, collector)

    assert result["episodes_total"] == 8
    assert result["episodes_emitted"] == 0
    assert result["episodes_omitted"] == 8
    assert result["episodes_reduced_reason"] == (
        "construction_cap_and_response_budget"
    )
    assert result["_meta"]["omitted"]["refs"]


@pytest.mark.asyncio
async def test_get_why_path_caps_records_and_keeps_the_active_one_first(
    session, setup_mcp, tmp_path, monkeypatch
):
    from repowise.server.mcp_server import get_why
    from repowise.server.mcp_server._budget import collector as collector_mod
    from repowise.server.mcp_server.tool_why import _MAX_PATH_DECISIONS

    monkeypatch.setattr(
        collector_mod, "default_store_path", lambda start=None: tmp_path / "omissions.db"
    )

    await _seed_bulky_decisions(session, setup_mcp, "src/auth/service.py", 30)

    result = await get_why("src/auth/service.py", include=["history"])

    assert len(result["decisions"]) <= _MAX_PATH_DECISIONS
    # Ranked, not table-scan order, and every row is an accepted decision.
    assert result["decisions"][0]["status"] == "active"
    assert all(d["currency"] == "active" for d in result["decisions"])
    # And the count that was capped is still reported honestly.
    assert result["decisions_total"] == 30
    assert result["decisions_emitted"] == _MAX_PATH_DECISIONS
    # The construction cap alone keeps it in budget: no origin row repeats a
    # decision that no commit states.
    assert result["decisions_reduced_reason"] == "construction_cap"
    assert result["_meta"]["omitted"]["refs"]
    # The fixture's unaccepted JWT record is a candidate, so it governs nothing.
    assert result["alignment"]["governing_count"] == 30
    assert result["alignment"]["candidate_count"] == 1


@pytest.mark.asyncio
async def test_get_why_asks_git_about_the_top_record_only(session, setup_mcp, monkeypatch):
    """The sanctioned read-time query is one call, not one per governing record.

    Measured at ~66 ms against this repo, so eight of them would be ~530 ms on
    a path that also does everything else. The record ranked first is the one
    a reader acts on; the rest keep the stored proportion, which cost nothing.
    """
    from repowise.server.mcp_server import get_why
    from repowise.server.mcp_server.tool_why import path_mode

    calls: list[tuple] = []

    def _fake(root, *, created_at, nodes, evidence_commits=(), accepted_at=None):
        calls.append((root, tuple(nodes)))
        return "nothing in the 1 file it governs has changed since 2026-01-01"

    monkeypatch.setattr(path_mode, "describe_decision_currency", _fake)
    await _seed_bulky_decisions(session, setup_mcp, "src/auth/service.py", 30)

    result = await get_why("src/auth/service.py")

    assert len(calls) == 1
    assert "still_true" in result["decisions"][0]
    assert all("still_true" not in d for d in result["decisions"][1:])


@pytest.mark.asyncio
async def test_a_rule_whose_code_is_missing_says_so_in_place_of_churn(
    session, setup_mcp, monkeypatch
):
    """Path and question modes name what the code lacks; a row whose rule holds is unchanged."""
    from sqlalchemy import update

    from repowise.core.persistence.models import DecisionRecord
    from repowise.server.mcp_server import get_why
    from repowise.server.mcp_server.tool_why import path_mode

    monkeypatch.setattr(
        path_mode, "describe_decision_currency", lambda root, **kw: "nothing has changed"
    )
    await _seed_bulky_decisions(session, setup_mcp, "src/auth/service.py", 2)
    await session.execute(
        update(DecisionRecord)
        .where(DecisionRecord.id.in_(["bulk0", "bulk1"]))
        .values(rule_check="drifted", rule_check_basis="not_in_code:O_EXCL, pruneStale")
    )
    await session.flush()
    said = "no file outside tests and docs holds `O_EXCL`, `pruneStale`"

    path = await get_why("src/auth/service.py")
    drifted = [d for d in path["decisions"] if d["id"].startswith("bulk")]
    assert drifted and all(d["rule_changed"] == said for d in drifted)
    assert all(d["currency"] == "needs_review" for d in drifted)
    # The churn line would read as the opposite, so the top row does not carry it.
    assert "still_true" not in path["decisions"][0]

    question = await get_why("Bulky decision 0")
    assert any(d.get("rule_changed") == said for d in question["decisions"])
    assert all("rule_changed" not in d for d in question["decisions"] if d["id"][:4] != "bulk")


@pytest.mark.asyncio
async def test_get_why_stays_silent_when_git_cannot_decide(session, setup_mcp, monkeypatch):
    from repowise.server.mcp_server import get_why
    from repowise.server.mcp_server.tool_why import path_mode

    monkeypatch.setattr(
        path_mode, "describe_decision_currency", lambda root, **kw: None
    )

    result = await get_why("src/auth/service.py")

    assert all("still_true" not in d for d in result["decisions"])


@pytest.mark.asyncio
async def test_get_why_path_projects_wide_affected_files(session, setup_mcp):
    from repowise.server.mcp_server import get_why
    from repowise.server.mcp_server.tool_why import _MAX_AFFECTED_FILES

    await _seed_bulky_decisions(session, setup_mcp, "src/auth/service.py", 2)

    result = await get_why("src/auth/service.py")
    wide = next(d for d in result["decisions"] if d["title"].startswith("Bulky"))

    assert len(wide["affected_files"]) == _MAX_AFFECTED_FILES
    assert wide["affected_files_total"] == 61


@pytest.mark.asyncio
async def test_get_why_path_leaves_a_small_response_untouched(session, setup_mcp):
    """No cap fires on the ordinary case: no truncation flags, full arrays."""
    from repowise.server.mcp_server import get_why

    result = await get_why("src/auth/service.py", include=["history"])

    assert "truncated" not in result
    assert "decisions_total" not in result
    jwt = next(d for d in result["candidates"] if d["title"] == "Use JWT for authentication")
    assert jwt["affected_files"] == ["src/auth/service.py", "src/auth/middleware.py"]
    assert "affected_files_total" not in jwt


@pytest.mark.asyncio
async def test_get_why_path_fits_with_one_enormous_record(session, setup_mcp, monkeypatch, tmp_path):
    """The last record is droppable too — a cap on the count is not a bound.

    One governing record whose free text alone busts the budget is the case a
    per-record cap cannot reach.
    """
    import json as _json

    from repowise.core.persistence.models import DecisionRecord
    from repowise.server.mcp_server import get_why
    from repowise.server.mcp_server._budget import collector as collector_mod
    from repowise.server.mcp_server._budget import effective_char_budget

    monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", "2000")
    monkeypatch.setattr(
        collector_mod, "default_store_path", lambda start=None: tmp_path / "omissions.db"
    )
    session.add(
        DecisionRecord(
            id="huge",
            repository_id=setup_mcp,
            title="One very long decision",
            status="active",
            rationale="why " * 6000,
            affected_files_json=_json.dumps(["src/auth/service.py"]),
            affected_modules_json=_json.dumps([]),
            source="pr",
        )
    )
    await session.flush()

    result = await get_why("src/auth/service.py", include=["history"])

    assert result["truncated"] is True
    assert len(_json.dumps(result, default=str)) <= effective_char_budget()


@pytest.mark.asyncio
async def test_get_why_path_fits_on_an_ungoverned_file(session, setup_mcp, monkeypatch, tmp_path):
    """The git-archaeology fallback is budgeted too.

    It is the branch that fires on a file with no decisions — which is most
    files — and none of the decision-shaped caps touch it.
    """
    import json as _json

    from repowise.core.persistence.models import GitMetadata
    from repowise.server.mcp_server import get_why
    from repowise.server.mcp_server._budget import collector as collector_mod
    from repowise.server.mcp_server._budget import effective_char_budget

    monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", "2000")
    monkeypatch.setattr(
        collector_mod, "default_store_path", lambda start=None: tmp_path / "omissions.db"
    )
    session.add(
        GitMetadata(
            repository_id=setup_mcp,
            file_path="src/other/utils.py",
            commit_count_total=90,
            significant_commits_json=_json.dumps(
                [
                    {
                        "sha": f"{i:08x}",
                        "date": "2026-01-01T00:00:00+00:00",
                        "message": f"refactor: rework the utils helper {i}",
                        "author": "Alice",
                        "body": "why " * 250,
                    }
                    for i in range(50)
                ]
            ),
        )
    )
    await session.flush()

    result = await get_why("src/other/utils.py", include=["history"])

    assert result["decisions"] == []
    # The fallback really was over the line — otherwise this test proves nothing.
    assert result["truncated"] is True
    assert len(_json.dumps(result, default=str)) <= effective_char_budget()


def _meta_with(path: str, *messages: str):
    import json as _json
    from types import SimpleNamespace

    commits = [
        {"sha": f"s{i}", "message": m, "author": "a", "date": f"2026-01-0{i + 1}"}
        for i, m in enumerate(messages)
    ]
    return SimpleNamespace(file_path=path, significant_commits_json=_json.dumps(commits))


def test_cross_references_match_whole_tokens_not_substrings():
    """``auth`` inside ``author`` is not a mention of an auth file."""
    from repowise.server.mcp_server.tool_why.archaeology import _cross_references, _search_terms

    path = "src/auth_cache.py"
    basename, _stem, terms = _search_terms(path)
    other = _meta_with(
        "src/other.py",
        "Credit the author in the cache docs",  # "auth" only inside "author"
        "Invalidate auth cache on logout",  # both stem tokens as words
    )

    refs = _cross_references(path, basename, terms, [other])

    assert [r["message"] for r in refs] == ["Invalidate auth cache on logout"]
    assert refs[0]["matched_terms"] == ["auth", "cache"]


def test_file_git_log_drops_a_shallow_clone_cut_commit(tmp_path):
    """At depth 1 git shows the cut commit adding every file; it did not touch util.py."""
    import subprocess

    from repowise.server.mcp_server.tool_why.archaeology import _sync_git_log

    def git(*args, cwd):
        subprocess.run(["git", "-c", "user.name=A", "-c", "user.email=a@x", *args],
                       cwd=cwd, check=True, capture_output=True)

    origin = tmp_path / "origin"
    origin.mkdir()
    git("init", "-q", "-b", "main", cwd=origin)
    (origin / "util.py").write_text("x = 1\n")
    git("add", ".", cwd=origin)
    git("commit", "-q", "-m", "feat: add util", cwd=origin)
    (origin / "app.py").write_text("y = 2\n")
    git("add", ".", cwd=origin)
    git("commit", "-q", "-m", "feat: add app", cwd=origin)
    shallow = tmp_path / "shallow"
    git("clone", "-q", "--depth", "1", f"file://{origin.as_posix()}", str(shallow), cwd=tmp_path)

    assert _sync_git_log(str(origin), "util.py", "util")[0]["source"] == "git_log_follow"
    rows = _sync_git_log(str(shallow), "util.py", "util")
    assert [r for r in rows if r["source"] == "git_log_follow"] == []


@pytest.mark.asyncio
async def test_get_why_targets_do_not_bind_a_record_whose_files_are_gone(session, setup_mcp):
    """A record naming only files gone at HEAD is history, not a binding rule."""
    import json

    from repowise.core.persistence.crud.authority import accept_decision
    from repowise.core.persistence.models import DecisionRecord
    from repowise.server.mcp_server import get_why

    path = "src/other/legacy.py"
    records = [
        DecisionRecord(
            id=f"gone{flag}",
            repository_id=setup_mcp,
            title=f"Legacy rule {flag}",
            decision="keep the legacy path",
            rationale="why",
            affected_files_json=json.dumps([path]),
            source="pr",
            artifacts_gone=flag,
        )
        for flag in (True, False)
    ]
    session.add_all(records)
    await session.flush()
    for record in records:
        await accept_decision(session, record, accepter="test", evidence=["pr#1"])
    await session.flush()

    result = await get_why("why legacy", targets=[path])

    governing = result["target_context"][path]["governing_decisions"]
    assert [d["id"] for d in governing] == ["goneFalse"]


_OFF_TOPIC = "why does the connection pool retry on timeout"


async def _accept_dec2(session) -> None:
    from repowise.core.persistence.crud.authority import accept_decision
    from repowise.core.persistence.models import DecisionRecord

    await accept_decision(
        session, await session.get(DecisionRecord, "dec2"), accepter="test", evidence=["pr#1"]
    )
    await session.flush()


@pytest.mark.asyncio
async def test_get_why_target_under_a_records_module_is_not_governed(session, setup_mcp):
    """dec2 names src/db/models.py; its module is only that file's folder.

    A sibling shares the folder, not the decision, and path mode agrees.
    """
    from repowise.server.mcp_server import get_why

    await _accept_dec2(session)
    sibling = "src/db/session.py"

    result = await get_why(_OFF_TOPIC, targets=[sibling])

    assert result["target_context"][sibling]["governing_decisions"] == []
    assert result.get("answer_basis") != "decision"
    path_result = await get_why(sibling)
    assert not path_result.get("decisions")


@pytest.mark.asyncio
async def test_get_why_governed_target_reason_agrees_with_the_basis(session, setup_mcp):
    """An off-topic question on a governed file still lists its rule, by title.

    The rule binds the file but does not answer the question, so it is not
    the basis, and the reason says the rule governs rather than answers.
    """
    from repowise.server.mcp_server import get_why

    await _accept_dec2(session)
    path = "src/db/models.py"

    result = await get_why(_OFF_TOPIC, targets=[path])

    governing = result["target_context"][path]["governing_decisions"]
    assert [d["id"] for d in governing] == ["dec2"]
    assert "decision" not in governing[0]
    assert result.get("answer_basis") != "decision"
    assert "govern them whatever the question" in result["reason"]


@pytest.mark.asyncio
async def test_a_question_naming_one_file_anchors_on_it(setup_mcp):
    from repowise.server.mcp_server import get_why

    result = await get_why("why is Service.py shaped this way?")
    assert result["mode"] == "search"
    assert list(result["target_context"]) == ["src/auth/service.py"]
    assert result["anchored_on"] == "src/auth/service.py"
    # Passed targets are the caller's own: nothing is inferred over them.
    passed = await get_why("why is service.py shaped this way?", targets=["src/db/models.py"])
    assert list(passed["target_context"]) == ["src/db/models.py"]
    assert "anchored_on" not in passed


@pytest.mark.asyncio
async def test_a_file_name_two_indexed_files_carry_anchors_nothing(setup_mcp, factory):
    from repowise.core.persistence.models import GraphNode
    from repowise.server.mcp_server import get_why

    async with factory() as session:
        session.add(
            GraphNode(
                id="gn-dup",
                repository_id=setup_mcp,
                node_id="src/billing/models.py",
                node_type="file",
                language="python",
            )
        )
        await session.commit()
    assert "target_context" not in await get_why("why is models.py shaped this way?")
    exact = await get_why("why is src/db/models.py shaped this way?")
    assert list(exact["target_context"]) == ["src/db/models.py"]


@pytest.mark.asyncio
async def test_a_question_naming_no_indexed_file_stays_unanchored(setup_mcp):
    from repowise.server.mcp_server import get_why

    assert "target_context" not in await get_why("why is nowhere.py shaped this way?")
