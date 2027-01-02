"""Picking a change for a blast radius: the candidate list and the change analysis."""

from __future__ import annotations

import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from repowise.core.analysis.pr_blast import PRBlastRadiusAnalyzer
from repowise.core.analysis.risk_semantics import STRUCTURAL_REACH_MODERATE_DEPENDENTS
from repowise.core.persistence.models import (
    GitCommit,
    GitCommitFile,
    GitMetadata,
    GraphEdge,
    GraphNode,
    HealthFileMetric,
)
from tests.unit.server.conftest import create_test_repo


@pytest.fixture(autouse=True)
async def _finish_warm_ups():
    """Listing changes starts a warm-up task; let this test's finish before its database closes."""
    import asyncio

    from repowise.server.routers import blast_radius as route

    yield
    await asyncio.gather(*_warming_here(route), return_exceptions=True)


def _warming_here(route) -> list:
    """The warm-up tasks this test's event loop started; other tests' loops own the rest."""
    import asyncio

    loop = asyncio.get_running_loop()
    return [t for t in route._WARMING.values() if t.get_loop() is loop]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _git_repo(tmp_path: Path) -> Path:
    """main with one commit, a branch one commit ahead, and an uncommitted edit."""
    repo = tmp_path / "test-repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / "core.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "app.py").write_text("import core\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "checkout", "-q", "-b", "feat/x")
    (repo / "core.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "feat: change core")
    _git(repo, "checkout", "-q", "main")
    (repo / "app.py").write_text("import core\nprint(core.x)\n", encoding="utf-8")
    return repo


async def test_lists_work_in_progress_branches_and_commits(client, session, tmp_path):
    _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    session.add(
        GitCommit(
            repository_id=repo["id"],
            sha="a" * 40,
            subject="fix: indexed commit",
            committed_at=datetime(2026, 10, 1, tzinfo=UTC),
            files_changed=1,
        )
    )
    await session.commit()

    resp = await client.get(f"/api/repos/{repo['id']}/blast-radius/changes")

    assert resp.status_code == 200
    body = resp.json()
    assert body["working_tree_supported"] is True
    assert body["health_check_supported"] is True
    kinds = [(c["kind"], c["label"]) for c in body["changes"]]
    assert kinds == [
        ("working_tree", "Uncommitted changes"),
        ("branch", "feat/x"),
        ("commit", "aaaaaaaa"),
    ]
    branch = body["changes"][1]
    assert (branch["ahead"], branch["files_changed"], branch["title"]) == (
        1,
        1,
        "feat: change core",
    )
    # Never pushed: the picker shows it as local scratch work.
    assert branch["pushed"] is False
    # Uncommitted work opens first.
    assert body["default_id"] == "working-tree"


async def test_analyzes_a_branch_with_reach_edges_and_signals(client, session, tmp_path):
    _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    rid = repo["id"]
    for i, path in enumerate(("core.py", "app.py")):
        session.add(GraphNode(id=f"n{i}", repository_id=rid, node_id=path, node_type="file"))
    session.add(
        GraphEdge(
            id="e0",
            repository_id=rid,
            source_node_id="app.py",
            target_node_id="core.py",
            edge_type="imports",
        )
    )
    session.add(
        GitMetadata(
            repository_id=rid,
            file_path="app.py",
            is_hotspot=True,
            primary_owner_email="ann@example.com",
            primary_owner_name="Ann Lee",
            primary_owner_commit_pct=0.8,
        )
    )
    session.add(HealthFileMetric(repository_id=rid, file_path="app.py", score=4.2, module="src"))
    await session.commit()

    url = f"/api/repos/{rid}/blast-radius/change"
    resp = await client.post(
        url, json={"change_id": "branch:feat/x", "max_depth": 2, "with_graph": True}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["changed_files"] == ["core.py"]
    assert body["changed_files_total"] == 1
    assert body["transitive_affected"][0]["path"] == "app.py"
    assert body["transitive_affected"][0]["via"] == "core.py"
    # The edges a drawing needs come only when asked for.
    plain = (await client.post(url, json={"change_id": "branch:feat/x", "max_depth": 2})).json()
    assert plain["transitive_affected"] == [{"path": "app.py", "depth": 1, "via": None}]
    signals = {s["path"]: s for s in body["affected_signals"]}
    assert signals["app.py"]["is_hotspot"] is True
    assert signals["app.py"]["health_score"] == 4.2
    # No health row is unknown, never a score.
    assert signals["core.py"]["health_score"] is None
    assert body["recommended_reviewers"][0]["name"] == "Ann Lee"
    assert signals["app.py"]["is_test"] is False
    # Both files are graph nodes in the index; a file new since the last index is not.
    assert signals["app.py"]["indexed"] is True
    assert signals["core.py"]["indexed"] is True
    # Owners of the changed file itself; core.py has no history row, so none.
    assert body["changed_owners"] == []
    assert body["test_commands"] == []


async def test_counts_tests_apart_and_names_the_changed_files_owner(client, session, tmp_path):
    _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    rid = repo["id"]
    for i, path in enumerate(("core.py", "tests/test_core.py")):
        session.add(
            GraphNode(
                id=f"n{i}",
                repository_id=rid,
                node_id=path,
                node_type="file",
                is_test=path.startswith("tests/"),
            )
        )
    session.add(
        GraphEdge(
            id="e0",
            repository_id=rid,
            source_node_id="tests/test_core.py",
            target_node_id="core.py",
            edge_type="imports",
        )
    )
    session.add(
        GitMetadata(
            repository_id=rid,
            file_path="core.py",
            primary_owner_email="bo@example.com",
            primary_owner_name="Bo Chen",
            primary_owner_commit_pct=0.9,
        )
    )
    await session.commit()

    body = (
        await client.post(
            f"/api/repos/{rid}/blast-radius/change", json={"change_id": "branch:feat/x"}
        )
    ).json()

    signals = {s["path"]: s for s in body["affected_signals"]}
    assert signals["tests/test_core.py"]["is_test"] is True
    assert signals["core.py"]["is_test"] is False
    assert body["changed_owners"] == [
        {"email": "bo@example.com", "name": "Bo Chen", "files": 1, "other_emails": []}
    ]


async def test_signals_flag_a_test_by_its_code_origin(session, client, tmp_path):
    repo = await create_test_repo(client, tmp_path)
    rid = repo["id"]
    session.add(
        HealthFileMetric(
            repository_id=rid, file_path="src/checks/verify.py", score=8.0, code_origin="test"
        )
    )
    await session.commit()
    paths = ["spec/models/user_spec.rb", "src/checks/verify.py", "src/spec/models.py"]

    result = await PRBlastRadiusAnalyzer(session, rid).analyze_files(paths, with_graph=True)

    signals = {s["path"]: s["is_test"] for s in result["affected_signals"]}
    assert signals == {
        "spec/models/user_spec.rb": True,
        "src/checks/verify.py": True,
        "src/spec/models.py": False,
    }


async def test_dependents_flagged_as_tests_do_not_raise_the_band(session, client, tmp_path, monkeypatch):
    repo = await create_test_repo(client, tmp_path)
    rid = repo["id"]
    paths = [f"src/checks/c{i}.py" for i in range(STRUCTURAL_REACH_MODERATE_DEPENDENTS + 1)]
    analyzer = PRBlastRadiusAnalyzer(session, rid)

    async def reached(*_args, **_kwargs):
        return [{"path": p, "depth": 1, "via": "src/core.py"} for p in paths]

    monkeypatch.setattr(analyzer, "_transitive_affected", reached)
    monkeypatch.setattr(analyzer, "_compute_overall_risk", lambda *_: 0.0)
    before = await analyzer.analyze_files(["src/core.py"], with_graph=True)
    session.add_all(
        HealthFileMetric(repository_id=rid, file_path=p, score=8.0, code_origin="test") for p in paths
    )
    await session.commit()
    after = await analyzer.analyze_files(["src/core.py"], with_graph=True)

    assert before["structural_impact_band"] == "moderate"
    assert after["structural_impact_band"] == "localized"


async def test_plain_analysis_keeps_its_shape(session, client, tmp_path):
    """The MCP risk tool reuses analyze_files; the drawing data stays opt-in."""
    repo = await create_test_repo(client, tmp_path)
    result = await PRBlastRadiusAnalyzer(session, repo["id"]).analyze_files(["core.py"])
    assert "affected_signals" not in result
    assert "changed_owners" not in result
    assert "test_commands" not in result
    assert all("name" not in r for r in result["recommended_reviewers"])
    assert all("via" not in row for row in result["transitive_affected"])


async def test_commit_resolves_from_the_index_without_a_checkout(client, session, tmp_path):
    repo = await create_test_repo(client, tmp_path)
    shutil.rmtree(tmp_path / "test-repo")
    rid = repo["id"]
    sha = "b" * 40
    session.add(GitCommit(repository_id=rid, sha=sha, subject="feat: y", files_changed=1))
    session.add(GitCommitFile(repository_id=rid, sha=sha, file_path="src/y.py"))
    await session.commit()

    resp = await client.post(
        f"/api/repos/{rid}/blast-radius/change", json={"change_id": f"commit:{sha}"}
    )

    assert resp.status_code == 200
    assert resp.json()["changed_files"] == ["src/y.py"]

    # The listing offers the indexed commits and no health check.
    body = (await client.get(f"/api/repos/{rid}/blast-radius/changes")).json()
    assert (body["working_tree_supported"], body["health_check_supported"]) == (False, False)
    assert [c["id"] for c in body["changes"]] == [f"commit:{sha}"]


async def test_a_folder_without_git_lists_commits_only_and_has_no_health_check(client, tmp_path):
    """A folder that is not a git repo is not a checkout, even though it exists."""
    repo = await create_test_repo(client, tmp_path)
    shutil.rmtree(tmp_path / "test-repo" / ".git")
    rid = repo["id"]

    body = (await client.get(f"/api/repos/{rid}/blast-radius/changes")).json()
    assert (body["working_tree_supported"], body["health_check_supported"]) == (False, False)

    resp = await client.post(
        f"/api/repos/{rid}/blast-radius/health-check", json={"change_id": "working-tree"}
    )
    assert resp.status_code == 404
    assert resp.json()["detail"] == "This server has no checkout to read the change from."


async def test_a_failed_git_call_is_asked_again_on_the_next_request(client, tmp_path, monkeypatch):
    """A git call that fails (a timeout, say) is not kept as "not a checkout":
    the next request asks again and sees the checkout, which is then kept."""
    from repowise.core import git_refs

    _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    checkout = str(tmp_path / "test-repo")
    real = git_refs.toplevel
    asked: list[str] = []

    def flaky(path):
        asked.append(path)
        # The first call fails the way git_refs reports a failure: an empty answer.
        return "" if len(asked) == 1 else real(path)

    monkeypatch.setattr(git_refs, "toplevel", flaky)
    url = f"/api/repos/{repo['id']}/blast-radius/changes"

    first = (await client.get(url)).json()
    assert first["working_tree_supported"] is False

    second = (await client.get(url)).json()
    assert second["working_tree_supported"] is True

    await client.get(url)
    assert asked.count(checkout) == 2  # the yes is kept; the failure was not


async def test_rejects_a_change_it_did_not_list(client, tmp_path):
    _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    for change_id in ("branch:--output=x", "branch:main..feat/x", "commit:not-a-sha", "nonsense"):
        resp = await client.post(
            f"/api/repos/{repo['id']}/blast-radius/change", json={"change_id": change_id}
        )
        assert resp.status_code == 404, change_id


async def test_paths_are_relative_to_a_checkout_below_the_git_root(client, tmp_path):
    """The index names files from its checkout, which can sit below the git top level."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    _git(tmp_path, "config", "user.name", "Dev")
    (tmp_path / "test-repo").mkdir()
    (tmp_path / "test-repo" / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")
    (tmp_path / "test-repo" / "a.py").write_text("x = 2\n", encoding="utf-8")
    repo = await create_test_repo(client, tmp_path)

    resp = await client.post(
        f"/api/repos/{repo['id']}/blast-radius/change", json={"change_id": "working-tree"}
    )

    assert resp.status_code == 200
    assert resp.json()["changed_files"] == ["a.py"]


async def _working_tree(client, repo_id: str) -> tuple[dict, dict]:
    """``(the candidate listing, the working tree's change reply)``."""
    base = f"/api/repos/{repo_id}/blast-radius"
    listing = (await client.get(f"{base}/changes", params={"warm": False})).json()
    reply = await client.post(f"{base}/change", json={"change_id": "working-tree"})
    assert reply.status_code == 200, reply.text
    return listing, reply.json()


async def test_repowise_own_files_are_not_uncommitted_work(client, tmp_path):
    """``init`` leaves its config and its agent entries in the tree; neither is the reader's change."""
    repo_dir = _git_repo(tmp_path)
    _git(repo_dir, "checkout", "-q", "--", "app.py")
    (repo_dir / ".repowise").mkdir()
    (repo_dir / ".repowise" / "config.yaml").write_text("provider: mock\n", encoding="utf-8")
    entry = '{"mcpServers": {"repowise": {"command": "repowise", "args": ["mcp"]}}}\n'
    (repo_dir / ".mcp.json").write_text(entry, encoding="utf-8")
    repo = await create_test_repo(client, tmp_path)

    listing, tree = await _working_tree(client, repo["id"])
    assert [c["kind"] for c in listing["changes"]] == ["branch"]
    assert listing["default_id"] == "branch:feat/x"
    # A saved link to the uncommitted changes shows none, not the last commit's score.
    assert (tree["changed_files"], tree["review"]) == ([], None)
    assert tree["review_unavailable"]

    # The user's own work beside them is listed alone, and scored.
    (repo_dir / "app.py").write_text("import core\nprint(core.x)\n", encoding="utf-8")
    listing, tree = await _working_tree(client, repo["id"])
    assert (listing["default_id"], listing["changes"][0]["files_changed"]) == ("working-tree", 1)
    assert tree["changed_files"] == ["app.py"]
    assert tree["review"] is not None, tree["review_unavailable"]

    # So is their own entry in a file repowise writes to as well.
    (repo_dir / ".mcp.json").write_text(
        entry.replace('"repowise": {', '"mine": {"command": "x"}, "repowise": {'), encoding="utf-8"
    )
    _, tree = await _working_tree(client, repo["id"])
    assert tree["changed_files"] == [".mcp.json", "app.py"]


async def test_files_the_score_skips_do_not_show_the_last_commits_score(client, tmp_path):
    repo_dir = _git_repo(tmp_path)
    _git(repo_dir, "checkout", "-q", "--", "app.py")
    (repo_dir / "notes.txt").write_text("todo\n", encoding="utf-8")
    repo = await create_test_repo(client, tmp_path)

    _, tree = await _working_tree(client, repo["id"])

    assert tree["changed_files"] == ["notes.txt"]
    assert tree["review"] is None
    assert tree["review_unavailable"] == "No uncommitted change the score reads."


async def test_branch_file_count_matches_what_the_analysis_reads(client, tmp_path):
    """Two branches sharing a commit each count its files, as their diffs do."""
    repo_dir = _git_repo(tmp_path)
    _git(repo_dir, "checkout", "-q", "-b", "feat/y", "feat/x")
    (repo_dir / "extra.py").write_text("y = 1\n", encoding="utf-8")
    _git(repo_dir, "add", "extra.py")
    _git(repo_dir, "commit", "-q", "-m", "feat: y on top of x")
    _git(repo_dir, "checkout", "-q", "main")
    repo = await create_test_repo(client, tmp_path)

    body = (await client.get(f"/api/repos/{repo['id']}/blast-radius/changes")).json()
    counts = {c["label"]: c["files_changed"] for c in body["changes"] if c["kind"] == "branch"}
    for name, count in counts.items():
        resp = await client.post(
            f"/api/repos/{repo['id']}/blast-radius/change", json={"change_id": f"branch:{name}"}
        )
        assert resp.json()["changed_files_total"] == count, name
    assert counts == {"feat/x": 1, "feat/y": 2}


async def test_branch_listing_is_reused_until_head_moves(client, tmp_path, monkeypatch):
    from repowise.core import git_refs

    repo_dir = _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    reads = 0
    real = git_refs.list_branches

    def counted(path):
        nonlocal reads
        reads += 1
        return real(path)

    monkeypatch.setattr(git_refs, "list_branches", counted)
    url = f"/api/repos/{repo['id']}/blast-radius/changes"
    first = (await client.get(url)).json()
    again = (await client.get(url)).json()
    assert again == first
    assert reads == 1

    # The listing warms the default change, which reads the checkout; let it finish first.
    import asyncio

    from repowise.server.routers import blast_radius as route

    await asyncio.gather(*_warming_here(route))
    # A commit moves HEAD, so the branches are read again.
    _git(repo_dir, "commit", "-q", "-am", "main moves")
    await client.get(url)
    assert reads == 2


async def test_ahead_counts_hold_across_chunks(client, tmp_path, monkeypatch):
    """Refs are asked about a few at a time, so a repository with hundreds stays under the command-line cap."""
    from repowise.core.analysis import change_candidates

    repo_dir = _git_repo(tmp_path)
    _git(repo_dir, "branch", "feat/y", "feat/x")
    monkeypatch.setattr(change_candidates, "_AHEAD_CHUNK", 1)
    repo = await create_test_repo(client, tmp_path)

    body = (await client.get(f"/api/repos/{repo['id']}/blast-radius/changes")).json()

    ahead = {c["label"]: c["ahead"] for c in body["changes"] if c["kind"] == "branch"}
    assert ahead == {"feat/x": 1, "feat/y": 1}


async def test_health_check_judges_a_listed_change_from_git(client, tmp_path):
    """The same check as `repowise health check`, on demand, for each kind of change."""
    _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    url = f"/api/repos/{repo['id']}/blast-radius/health-check"

    wip = await client.post(url, json={"change_id": "working-tree"})
    assert wip.status_code == 200, wip.text
    assert wip.json()["revspec"] == "working tree"
    assert wip.json()["gate"]["verdict"] in {"pass", "warn", "fail"}
    assert (wip.json()["gate"]["fail_on"], wip.json()["gate"]["fail_at"]) == ("introduced", "high")

    branch = await client.post(url, json={"change_id": "branch:feat/x"})
    assert branch.status_code == 200, branch.text
    assert branch.json()["revspec"].endswith("...feat/x")

    assert (await client.post(url, json={"change_id": "branch:--output=x"})).status_code == 404


async def test_listing_warms_the_default_change_and_repeats_reuse_it(client, tmp_path, monkeypatch):
    """The page asks for the list, then the default change: the second finds it ready."""
    import asyncio

    from repowise.server.routers import blast_radius as route

    _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    runs = 0
    real = PRBlastRadiusAnalyzer.analyze_files

    async def counted(self, **kwargs):
        nonlocal runs
        runs += 1
        return await real(self, **kwargs)

    monkeypatch.setattr(PRBlastRadiusAnalyzer, "analyze_files", counted)
    listing = (await client.get(f"/api/repos/{repo['id']}/blast-radius/changes")).json()
    await asyncio.gather(*_warming_here(route))
    assert runs == 1

    url = f"/api/repos/{repo['id']}/blast-radius/change"
    body = {"change_id": listing["default_id"], "max_depth": 3}
    first = await client.post(url, json=body)
    again = await client.post(url, json=body)
    assert first.status_code == 200, first.text
    assert again.json() == first.json()
    assert runs == 1

    # Another depth is another analysis.
    await client.post(url, json={**body, "max_depth": 1})
    assert runs == 2


async def test_a_page_opening_its_own_change_lists_without_warming_the_default(client, tmp_path):
    """A shared link asks for its change at once; a warm-up would hold its test selection back."""
    from repowise.server.routers import blast_radius as route

    _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    resp = await client.get(f"/api/repos/{repo['id']}/blast-radius/changes?warm=false")

    assert resp.status_code == 200
    assert resp.json()["default_id"]
    assert _warming_here(route) == []


async def _fan_in(session, rid: str, importers: list[str]) -> None:
    """``core.py`` imported by each of *importers*."""
    for i, path in enumerate(["core.py", *importers]):
        session.add(
            GraphNode(
                id=f"n{i}",
                repository_id=rid,
                node_id=path,
                node_type="file",
                is_test=path.startswith("tests/"),
            )
        )
    for i, path in enumerate(importers):
        session.add(
            GraphEdge(
                id=f"e{i}",
                repository_id=rid,
                source_node_id=path,
                target_node_id="core.py",
                edge_type="imports",
            )
        )
    await session.commit()


async def test_pages_the_reached_files_and_counts_all_of_them(client, session, tmp_path):
    _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    rid = repo["id"]
    await _fan_in(session, rid, ["a0.py", "a1.py", "a2.py", "a3.py", "tests/test_core.py"])
    url = f"/api/repos/{rid}/blast-radius/change"

    first = (await client.post(url, json={"change_id": "branch:feat/x", "limit": 2})).json()

    assert [r["path"] for r in first["transitive_affected"]] == ["a0.py", "a1.py"]
    assert first["transitive_total"] == 5
    assert first["next_offset"] == 2
    assert first["reach_summary"] == {
        "files": 4,
        "tests": 1,
        "direct": 4,
        "modules": 1,
        "max_depth": 1,
        "imported": ["core.py"],
        "by_depth": [4],
    }
    # Signals cover the changed files and this page, not every reached file.
    assert {s["path"] for s in first["affected_signals"]} == {"core.py", "a0.py", "a1.py"}
    assert first["review"] is not None, first["review_unavailable"]

    last = (
        await client.post(url, json={"change_id": "branch:feat/x", "limit": 2, "offset": 4})
    ).json()
    assert [r["path"] for r in last["transitive_affected"]] == ["tests/test_core.py"]
    assert last["next_offset"] is None
    assert last["reach_summary"] == first["reach_summary"]
    # A later page is a list of files, not a second review.
    assert last["review"] is None and last["review_unavailable"] is None

    whole = (await client.post(url, json={"change_id": "branch:feat/x", "with_graph": True})).json()
    assert whole["next_offset"] is None
    assert {r["via"] for r in whole["transitive_affected"]} == {"core.py"}
    # The map's read reuses the review the page already shows.
    assert whole["review"] is None


async def test_page_lists_the_strongest_pairs_and_tests_and_counts_the_rest(monkeypatch):
    from repowise.server.routers import blast_radius as route
    from repowise.server.schemas.blast_radius import ChangeBlastRadiusRequest

    monkeypatch.setattr(route, "_LIST_ROWS", 2)
    monkeypatch.setattr(route, "_PER_TEST", 1)
    pairs = [
        {"changed": "a.py", "missing_partner": p, "score": s}
        for p, s in (("x.py", 9), ("y.py", 5), ("x.py", 4), ("z.py", 1))
    ]
    result = {
        "transitive_affected": [],
        "affected_signals": [],
        "test_gaps": ["a.py", "far.py"],
        "cochange_warnings": pairs,
        "test_impact": {
            "recommendations": [
                {"test_id": t, "source_files": ["a.py", "b.py"], "evidence": [{"x": 1}, {"x": 2}]}
                for t in ("t1", "t2", "t3")
            ],
            "recommendations_total": 3,
            "files": [{"source_file": p} for p in ("a.py", "b.py", "c.py")],
            "files_total": 3,
            "files_without_measured_tests": ["a.py", "b.py", "c.py"],
            "unknown_files": ["a.py", "b.py", "c.py"],
        },
    }

    page = route._page(result, ["a.py"], ChangeBlastRadiusRequest(change_id="commit:" + "a" * 40))

    assert [w["missing_partner"] for w in page["cochange_warnings"]] == ["x.py", "y.py"]
    assert page["missing_partners_total"] == 3
    tests = page["test_impact"]
    assert [t["test_id"] for t in tests["recommendations"]] == ["t1", "t2"]
    assert (tests["recommendations_total"], tests["recommendations_emitted"]) == (3, 2)
    assert (tests["recommendations_truncated"], tests["recommendations_omitted"]) == (True, 1)
    first = tests["recommendations"][0]
    assert (first["source_files"], first["source_files_total"], first["evidence"]) == (
        ["a.py"],
        2,
        [{"x": 1}],
    )
    # Per changed file rows are cut too; their total stays whole.
    assert [f["source_file"] for f in tests["files"]] == ["a.py", "b.py"]
    assert tests["files_total"] == 3
    assert tests["unknown_files"] == ["a.py", "b.py"]
    # Gaps are the changed files' and the page's, not every reached file's.
    assert page["test_gaps"] == ["a.py"]


async def test_review_is_kept_per_change_until_its_commits_move(client, tmp_path, monkeypatch):
    from repowise.core import git_refs
    from repowise.server.routers import blast_radius as route

    repo_dir = _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    reviews: list[str] = []
    real = route._review

    async def counted(factory, repo_id, checkout, change_id):
        reviews.append(change_id)
        return await real(factory, repo_id, checkout, change_id)

    def no_listing(_path):
        raise AssertionError("a branch is looked up by its ref, not by listing every branch")

    monkeypatch.setattr(route, "_review", counted)
    monkeypatch.setattr(git_refs, "list_branches", no_listing)
    url = f"/api/repos/{repo['id']}/blast-radius/change"
    branch = {"change_id": "branch:feat/x"}

    first = (await client.post(url, json=branch)).json()
    again = (await client.post(url, json=branch)).json()
    assert first["review"] is not None, first["review_unavailable"]
    assert again["review"] == first["review"]
    assert reviews == ["branch:feat/x"]

    # The branch moves: its review is read again.
    _git(repo_dir, "checkout", "-q", "feat/x")
    (repo_dir / "core.py").write_text("x = 3\n", encoding="utf-8")
    _git(repo_dir, "commit", "-q", "-am", "feat: again")
    _git(repo_dir, "checkout", "-q", "main")
    await client.post(url, json=branch)
    assert reviews == ["branch:feat/x"] * 2

    # Uncommitted work moves without a commit, so it is never kept.
    (repo_dir / "app.py").write_text("import core\nprint(core.x)\n", encoding="utf-8")
    for _ in range(2):
        await client.post(url, json={"change_id": "working-tree"})
    assert reviews[2:] == ["working-tree"] * 2


def test_a_stale_branch_listing_is_served_while_one_read_replaces_it(tmp_path, monkeypatch):
    from repowise.core.analysis import change_candidates as cc

    repo = str(_git_repo(tmp_path))
    cc.clear_branch_cache()
    reads: list[int] = []
    real = cc._list_branches
    gate = __import__("threading").Event()

    def slow(*args):
        reads.append(1)
        if len(reads) > 1:
            gate.wait(10)
        return real(*args)

    monkeypatch.setattr(cc, "_list_branches", slow)
    first = cc._cached_branches(repo, "main", "main", 12)
    monkeypatch.setattr(cc, "_BRANCH_TTL_SECONDS", 0.0)

    # Stale: the kept listing comes back at once, and only one read starts.
    assert cc._cached_branches(repo, "main", "main", 12) == first
    assert cc._cached_branches(repo, "main", "main", 12) == first
    running = cc._REFRESHING[repo]
    gate.set()
    running.join(10)
    assert len(reads) == 2

    # A failed read keeps the listing.
    def broken(*_args):
        raise RuntimeError("git failed")

    monkeypatch.setattr(cc, "_list_branches", broken)
    assert cc._cached_branches(repo, "main", "main", 12) == first
    cc._REFRESHING.get(repo, running).join(10)
    assert cc._cached_branches(repo, "main", "main", 12) == first
    cc._REFRESHING.get(repo, running).join(10)
    cc.clear_branch_cache()


async def test_a_page_reads_the_blast_radius_and_the_review_apart(client, tmp_path, monkeypatch):
    """The blast radius answers without the review; the review's own request gives
    the block a first page carries, and both share one kept review."""
    from repowise.server.routers import blast_radius as route

    _git_repo(tmp_path)
    repo = await create_test_repo(client, tmp_path)
    reviews: list[str] = []
    real = route._review

    async def counted(factory, repo_id, checkout, change_id):
        reviews.append(change_id)
        return await real(factory, repo_id, checkout, change_id)

    monkeypatch.setattr(route, "_review", counted)
    url = f"/api/repos/{repo['id']}/blast-radius/change"
    branch = {"change_id": "branch:feat/x"}

    alone = (await client.post(url, json={**branch, "review": False})).json()
    assert alone["changed_files"] == ["core.py"]
    assert alone["review"] is None and alone["review_unavailable"] is None
    assert reviews == []

    own = await client.post(f"{url}/review", json=branch)
    assert own.status_code == 200, own.text
    together = (await client.post(url, json=branch)).json()
    assert own.json() == {
        "change_id": "branch:feat/x",
        "review": together["review"],
        "review_unavailable": together["review_unavailable"],
    }
    assert together["review"] is not None
    assert reviews == ["branch:feat/x"]

    assert (await client.post(f"{url}/review", json={"change_id": "branch:nope"})).status_code == 404


async def test_a_test_the_branch_deletes_is_not_one_to_run(client, session, tmp_path):
    checkout = _git_repo(tmp_path)
    _git(checkout, "checkout", "-q", "--", ".")
    (checkout / "tests").mkdir()
    for name in ("test_core.py", "test_old.py"):
        (checkout / "tests" / name).write_text("import core\n", encoding="utf-8")
    _git(checkout, "add", ".")
    _git(checkout, "commit", "-q", "-m", "test: core")
    _git(checkout, "checkout", "-q", "-b", "feat/drop")
    _git(checkout, "rm", "-q", "tests/test_old.py")
    (checkout / "core.py").write_text("x = 3\n", encoding="utf-8")
    _git(checkout, "commit", "-q", "-am", "feat: drop a test")
    _git(checkout, "checkout", "-q", "main")
    repo = await create_test_repo(client, tmp_path)
    rid = repo["id"]
    for path in ("core.py", "tests/test_core.py", "tests/test_old.py"):
        is_test = path.startswith("tests/")
        session.add(
            GraphNode(id=path, repository_id=rid, node_id=path, node_type="file", is_test=is_test)
        )
        if is_test:
            session.add(
                GraphEdge(
                    id=f"e-{path}",
                    repository_id=rid,
                    source_node_id=path,
                    target_node_id="core.py",
                    edge_type="imports",
                )
            )
    await session.commit()

    body = (
        await client.post(
            f"/api/repos/{rid}/blast-radius/change", json={"change_id": "branch:feat/drop"}
        )
    ).json()

    impact = body["test_impact"]
    assert [r["test_file"] for r in impact["recommendations"]] == ["tests/test_core.py"]
    assert impact["recommendations_total"] == 1
    assert "test_old" not in " ".join(body["test_commands"])
    assert "test_core" in " ".join(body["test_commands"])


async def test_one_person_with_two_addresses_is_asked_once(session, client, tmp_path):
    repo = await create_test_repo(client, tmp_path)
    owners = {
        "a.py": ("Bo Chen", "bo@home.example"),
        "b.py": ("Bo Chen", "bo@work.example"),
        "c.py": ("bo chen", "bo@work.example"),
        "d.py": ("Sam", "sam@home.example"),
        "e.py": ("Sam", "sam@work.example"),
    }
    session.add_all(
        GitMetadata(repository_id=repo["id"], file_path=path, primary_owner_name=name,
                    primary_owner_email=email, primary_owner_commit_pct=0.5)
        for path, (name, email) in owners.items()
    )
    await session.commit()
    analyzer = PRBlastRadiusAnalyzer(session, repo["id"])
    bo, *sams = await analyzer._changed_owners(list(owners))
    assert bo == {
        "email": "bo@work.example", "other_emails": ["bo@home.example"],
        "name": "Bo Chen", "files": 3,
    }
    # A single first name is shared by too many people to join on.
    assert [s["email"] for s in sams] == ["sam@home.example", "sam@work.example"]
    first = (await analyzer._recommend_reviewers(list(owners)))[0]
    assert (first["email"], first["other_emails"], first["files"], first["ownership_pct"]) == (
        "bo@work.example", ["bo@home.example"], 3, 0.5,
    )
