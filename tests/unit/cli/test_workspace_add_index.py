"""``workspace add``'s per-repo index step, with the pipeline and LLM stubbed.

Pins what ``_run_index_for_repo`` writes and prints on each path: docs off,
built from code, written by a model, a provider that fails to resolve, a
generation error, and an index failure.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from repowise.cli.commands.init_cmd import workspace as init_workspace
from repowise.cli.commands.workspace_cmd import _index
from repowise.cli.helpers import load_state
from repowise.core.docs_mode import resolve_docs_mode
from repowise.core.pipeline import PhaseTimingRecorder
from repowise.core.workspace.config import WorkspaceConfig


def _indexed(**result):
    """Init's index step, with *result* on what it returns."""

    def index_repo(_repo, _ctx, _provider):
        found = SimpleNamespace(file_count=3, symbol_count=1234, generated_pages=None, **result)
        return init_workspace._RepoIndex(found, PhaseTimingRecorder(), None, "abc123")

    return index_repo


def _pages(count):
    return [SimpleNamespace(metadata={}, page_type="file_page")] * count


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in ("primary", "added"):
        (tmp_path / name / ".git").mkdir(parents=True)
    (tmp_path / ".repowise-workspace.yaml").write_text(
        yaml.dump(
            {
                "version": 1,
                "default_repo": "primary",
                "repos": [
                    {"path": "primary", "alias": "primary", "is_primary": True},
                    {"path": "added", "alias": "added"},
                ],
            }
        ),
        encoding="utf-8",
    )
    calls: dict[str, list] = {"save_config": [], "hooks": [], "warn": []}

    async def fake_hooks(_cfg, _root, aliases):
        calls["hooks"].append(aliases)

    monkeypatch.setattr(init_workspace, "_index_repo", _indexed())
    monkeypatch.setattr(init_workspace, "_persist_repo_index", lambda *_a: [])
    monkeypatch.setattr("repowise.core.workspace.update.run_cross_repo_hooks", fake_hooks)
    monkeypatch.setattr(
        init_workspace, "save_config", lambda *a, **k: calls["save_config"].append((a, k))
    )
    monkeypatch.setattr(_index, "warn", lambda msg: calls["warn"].append(msg))
    return tmp_path, WorkspaceConfig.load(tmp_path), calls


def _provider():
    return SimpleNamespace(provider_name="fake", model_name="fake-1")


def _run(ws_root, cfg, **kwargs):
    _index._run_index_for_repo(ws_root / "added", "added", ws_root, cfg, **kwargs)


def test_docs_off_writes_state_and_stamps_the_entry(ws, capsys):
    ws_root, cfg, calls = ws
    _run(ws_root, cfg, docs_skip_reason="no provider configured")

    state = load_state(ws_root / "added")
    assert state["last_sync_commit"] == "abc123"
    assert state["total_pages"] == 0
    assert resolve_docs_mode(state) == "none"
    assert "provider" not in state
    assert calls["save_config"] == []
    assert calls["hooks"] == [["added"]]
    reloaded = WorkspaceConfig.load(ws_root).get_repo("added")
    assert reloaded.last_commit_at_index == "abc123"
    assert reloaded.indexed_at
    out = capsys.readouterr().out
    assert "indexed without docs (no provider configured)" in out


def test_docs_on_records_the_provider(ws, monkeypatch, capsys):
    ws_root, cfg, calls = ws
    monkeypatch.setattr("repowise.cli.helpers.resolve_provider", lambda *a, **k: _provider())
    seen = {}
    monkeypatch.setattr(
        init_workspace, "_run_workspace_generation", lambda **k: seen.update(k) or _pages(5)
    )
    _run(ws_root, cfg, docs_mode="llm", save_key=False)

    assert seen["yes"] is True, "--docs asked for the model, so no question follows"
    state = load_state(ws_root / "added")
    assert state["total_pages"] == 5
    assert state["provider"] == "fake"
    assert state["model"] == "fake-1"
    assert resolve_docs_mode(state) == "llm"
    # The scope names the docs model; add mines no decisions, so lanes stay pending.
    from repowise.core.decision_lanes import PENDING_DECISION_LANES_KEY, lanes_needing_model
    from repowise.core.index_scope import resolve_index_scope

    scope_provider = resolve_index_scope(state)["provider"]
    assert (scope_provider["name"], scope_provider["model"]) == ("fake", "fake-1")
    assert lanes_needing_model(ws_root / "added")
    assert state[PENDING_DECISION_LANES_KEY] == list(lanes_needing_model(ws_root / "added"))
    (args, kwargs), = calls["save_config"]
    assert args[1:3] == ("fake", "fake-1")
    assert kwargs["save_key"] is False
    out = capsys.readouterr().out
    assert "Wrote 5 pages with the model" in out
    assert "indexed without docs" not in out


def test_provider_failure_falls_back_to_built_from_code(ws, monkeypatch, capsys):
    ws_root, cfg, calls = ws

    def boom(*_a, **_k):
        raise RuntimeError("no key")

    seen = {}

    def fake_generate(**kwargs):
        seen.update(kwargs)
        return _pages(4)

    monkeypatch.setattr("repowise.cli.helpers.resolve_provider", boom)
    monkeypatch.setattr(init_workspace, "run_repo_generation", fake_generate)
    _run(ws_root, cfg, docs_mode="llm")

    assert seen["gen_config"].deterministic
    assert seen["embedder_name_resolved"] == "mock"
    state = load_state(ws_root / "added")
    assert resolve_docs_mode(state) == "deterministic"
    assert "provider" not in state
    assert calls["save_config"] == []
    out = capsys.readouterr().out
    assert "Provider unavailable (no key); building documentation from code" in out
    assert "Built 4 pages from code" in out


def test_default_builds_from_code_without_a_model(ws, monkeypatch, capsys):
    ws_root, cfg, calls = ws

    def no_model(*_a, **_k):
        raise AssertionError("built from code must not resolve a provider")

    seen = {}

    def fake_generate(**kwargs):
        seen.update(kwargs)
        return _pages(7)

    monkeypatch.setattr("repowise.cli.helpers.resolve_provider", no_model)
    monkeypatch.setattr(init_workspace, "run_repo_generation", fake_generate)
    _run(ws_root, cfg, docs_mode="deterministic")

    assert seen["gen_config"].deterministic
    assert seen["embedder_name_resolved"] == "mock"
    state = load_state(ws_root / "added")
    assert state["total_pages"] == 7
    assert resolve_docs_mode(state) == "deterministic"
    assert calls["save_config"] == []
    out = capsys.readouterr().out
    assert "Built 7 pages from code" in out
    assert "indexed without docs" not in out


def test_generation_error_keeps_the_provider_state(ws, monkeypatch, capsys):
    ws_root, cfg, calls = ws
    monkeypatch.setattr("repowise.cli.helpers.resolve_provider", lambda *a, **k: _provider())

    def boom(**_k):
        raise RuntimeError("rate limited")

    monkeypatch.setattr(init_workspace, "_run_workspace_generation", boom)
    _run(ws_root, cfg, docs_mode="llm")

    state = load_state(ws_root / "added")
    assert state["provider"] == "fake"
    assert state["total_pages"] == 0
    assert len(calls["save_config"]) == 1
    assert "Generation failed: rate limited" in capsys.readouterr().out


def test_index_failure_stops_before_any_state(ws, monkeypatch):
    ws_root, cfg, calls = ws

    def boom(*_a, **_k):
        raise RuntimeError("parse crash")

    monkeypatch.setattr(init_workspace, "_index_repo", boom)
    _run(ws_root, cfg)

    assert calls["warn"] == ["Indexing failed for 'added': parse crash"]
    assert "last_sync_commit" not in load_state(ws_root / "added")
    assert calls["hooks"] == []
    assert WorkspaceConfig.load(ws_root).get_repo("added").last_commit_at_index is None


def test_state_matches_what_workspace_init_writes(ws, monkeypatch):
    """The added repo carries init's stamps and scope, so the first update has nothing to redo."""
    from repowise.cli.helpers import config_fingerprint
    from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION
    from repowise.core.analysis.security_scan import SECURITY_SCANNER_VERSION
    from repowise.core.index_scope import resolve_index_scope

    ws_root, cfg, _calls = ws
    coverage = SimpleNamespace(to_dict=lambda: {"mode": "full", "commits": 12})

    index_repo = _indexed(
        git_summary=SimpleNamespace(history_coverage=coverage), health_report=object()
    )
    monkeypatch.setattr(init_workspace, "_index_repo", index_repo)
    monkeypatch.setattr(init_workspace, "run_repo_generation", lambda **_k: _pages(2))
    _run(ws_root, cfg, docs_mode="deterministic")

    repo = ws_root / "added"
    state = load_state(repo)
    assert state["config_fingerprint"] == config_fingerprint(repo)
    assert state["config_dependency_fingerprints"]
    assert state["renderer_fingerprint"]
    assert state["health_analyzer_version"] == HEALTH_ANALYZER_VERSION
    assert state["security_scanner_version"] == SECURITY_SCANNER_VERSION
    assert state["git_history_coverage"] == {"mode": "full", "commits": 12}
    scope = resolve_index_scope(state)
    assert scope["git_tier"] == "full"
    assert scope["content_provenance"] == "template"
    assert scope["search"]["full_text"] == "available"


def test_a_failed_render_is_named_and_the_index_stays(ws, monkeypatch, capsys):
    ws_root, cfg, _calls = ws

    def boom(**_k):
        raise RuntimeError("bad template")

    monkeypatch.setattr(init_workspace, "run_repo_generation", boom)
    _run(ws_root, cfg, docs_mode="deterministic")

    state = load_state(ws_root / "added")
    assert state["last_sync_commit"] == "abc123"
    assert resolve_docs_mode(state) == "none"
    out = capsys.readouterr().out
    assert "Documentation failed: bad template" in out
    assert "generation error: bad template" in out


def test_pages_a_model_wrote_earlier_are_kept(ws, monkeypatch):
    """Adding a removed repo again has init's rule: only a model replaces them."""
    from repowise.cli.helpers import save_state

    ws_root, cfg, _calls = ws
    repo = ws_root / "added"
    (repo / ".repowise").mkdir()
    save_state(repo, {"docs_mode": "llm", "docs_enabled": True, "total_pages": 9})

    def no_render(**_k):
        raise AssertionError("the written pages must stay")

    monkeypatch.setattr(init_workspace, "run_repo_generation", no_render)
    _run(ws_root, cfg, docs_mode="deterministic")

    state = load_state(repo)
    assert resolve_docs_mode(state) == "llm"
    assert state["total_pages"] == 9
    assert state["last_sync_commit"] == "abc123"


@pytest.mark.parametrize("docs_mode", ["deterministic", "none"])
def test_the_next_update_reads_the_settings_the_index_was_built_with(ws, monkeypatch, docs_mode):
    from repowise.cli.helpers import load_config, save_config_partial

    ws_root, cfg, _calls = ws
    (ws_root / "primary" / ".repowise").mkdir()
    save_config_partial(
        ws_root / "primary", exclude_patterns=["vendor/"], commit_limit=40, follow_renames=True
    )
    (ws_root / "added" / ".repowise").mkdir()
    save_config_partial(ws_root / "added", embedder="openai", commit_limit=70)
    with (ws_root / "added" / ".repowise" / "config.yaml").open("a") as config:
        config.write("exclude_patterns:\n")  # set to nothing: the primary's apply
    monkeypatch.setattr(init_workspace, "run_repo_generation", lambda **_k: _pages(2))
    _run(ws_root, cfg, docs_mode=docs_mode)

    saved = load_config(ws_root / "added")
    assert saved["exclude_patterns"] == ["vendor/"]
    assert saved["commit_limit"] == 70, "the repo's own setting wins"
    assert saved["follow_renames"] is True
    assert saved["embedder"] == "openai"
    assert "embedding_model" not in saved


def test_a_failed_model_run_does_not_leave_the_wiki_empty_for_good(ws, monkeypatch):
    ws_root, cfg, calls = ws
    monkeypatch.setattr("repowise.cli.helpers.resolve_provider", lambda *a, **k: _provider())

    def boom(**_k):
        raise RuntimeError("rate limited")

    monkeypatch.setattr(init_workspace, "_run_workspace_generation", boom)
    _run(ws_root, cfg, docs_mode="llm")
    _model_pages(monkeypatch, False)
    monkeypatch.setattr(init_workspace, "run_repo_generation", lambda **_k: _pages(3))
    _run(ws_root, cfg, docs_mode="deterministic")

    state = load_state(ws_root / "added")
    assert (resolve_docs_mode(state), state["total_pages"]) == ("deterministic", 3)

    # Written pages stay when a second model fails.
    monkeypatch.setattr(init_workspace, "_run_workspace_generation", lambda **_k: _pages(5))
    _run(ws_root, cfg, docs_mode="llm")
    calls["save_config"].clear()
    monkeypatch.setattr(init_workspace, "_run_workspace_generation", boom)
    _run(ws_root, cfg, docs_mode="llm")
    assert calls["save_config"] == []
    assert load_state(ws_root / "added")["total_pages"] == 5


def _model_pages(monkeypatch, answer):
    async def model_wrote_pages(_repo_path):
        return answer

    target = "repowise.cli.commands.update_cmd.deterministic.model_wrote_pages"
    monkeypatch.setattr(target, model_wrote_pages)


@pytest.mark.parametrize(("stored", "kept"), [(True, True), (None, True), (False, False)])
def test_a_page_total_of_zero_asks_the_store(tmp_path, monkeypatch, stored, kept):
    """A resume that skipped every page leaves the total at 0 over a written wiki."""
    from repowise.cli.helpers import save_state

    (tmp_path / ".repowise").mkdir()
    save_state(tmp_path, {"docs_mode": "llm", "docs_enabled": True, "total_pages": 0})
    _model_pages(monkeypatch, stored)
    ctx, docs = SimpleNamespace(asked_for_code=False), init_workspace._RepoDocs()
    assert init_workspace._keep_written_docs(SimpleNamespace(path=tmp_path), ctx, docs) is kept
    assert docs.kept is kept
