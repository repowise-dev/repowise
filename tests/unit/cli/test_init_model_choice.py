"""`repowise init` spends a key or a login only when the person chose a model."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import click
import pytest
from click.testing import CliRunner

from repowise.cli import _stdio, cost_gate
from repowise.cli.commands import upgrade_flow
from repowise.cli.commands.init_cmd import _prepare, _seed
from repowise.cli.helpers import load_config, load_state, save_state, unused_key_note
from repowise.cli.main import cli
from repowise.core.providers.llm.mock import MockProvider
from repowise.core.providers.llm.registry import PROVIDER_API_KEY_ENVS
from tests.unit._cli_runner import split_runner

_NAMED = "Found ANTHROPIC_API_KEY. Not used, because no model was chosen"


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No key set; every model a run builds is a mock whose calls land here."""
    for names in PROVIDER_API_KEY_ENVS.values():
        for name in names:
            monkeypatch.delenv(name, raising=False)
    for name in ("OLLAMA_BASE_URL", "REPOWISE_PROVIDER", "REPOWISE_MODEL", "REPOWISE_EMBEDDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "repowise.cli.ui.subscription.logged_in_agent_providers", lambda: {}, raising=True
    )
    made: list[str] = []

    class Recorder(MockProvider):
        async def generate(self, *args: Any, **kwargs: Any) -> Any:
            made.append("call")
            return await super().generate(*args, **kwargs)

    monkeypatch.setattr("repowise.core.providers.get_provider", lambda *_a, **_k: Recorder())
    return made


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "app.py").write_text("def main():\n    return helper()\n", encoding="utf-8")
    (root / "pkg" / "util.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "one"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    return root


def _init(repo: Path, *flags: str, mix_stderr: bool = True) -> Any:
    args = ["init", str(repo), "--no-workspace", "--no-editor-setup", "--no-save-key", *flags]
    return (CliRunner() if mix_stderr else split_runner()).invoke(cli, args)


def _saved_provider(repo: Path) -> None:
    (repo / ".repowise").mkdir(exist_ok=True)
    (repo / ".repowise" / "config.yaml").write_text("provider: anthropic\n", encoding="utf-8")


def _nobody_answers(run: Any) -> None:
    """The plan screen on a terminal whose stdin ends before Enter."""
    run.is_interactive = False


@pytest.mark.parametrize("tty", [False, True])
@pytest.mark.parametrize(
    ("flags", "saved", "env", "uses_model"),
    [
        ([], False, {}, False),
        (["--yes"], False, {}, False),
        (["--progress", "json"], False, {}, False),
        (["--resume"], False, {}, False),
        (["--yes", "--no-prose"], True, {}, False),
        # What a script passes when its variable is unset.
        (["--yes", "--model", ""], False, {}, False),
        (["--yes", "--provider", ""], False, {}, False),
        (["--yes", "--provider", "anthropic"], False, {}, True),
        (["--provider", "anthropic"], False, {}, True),
        (["--yes", "--model", "claude-haiku-5-5"], False, {}, True),
        (["--yes", "--prose"], False, {}, True),
        (["--prose"], False, {}, True),
        (["--yes", "--docs", "llm"], False, {}, True),
        (["--yes"], True, {}, True),
        ([], True, {}, True),
        (["--yes"], False, {"REPOWISE_PROVIDER": "anthropic"}, True),
    ],
)
def test_which_runs_get_a_model(
    repo: Path,
    key: None,
    calls: list[str],
    monkeypatch: pytest.MonkeyPatch,
    tty: bool,
    flags: list[str],
    saved: bool,
    env: dict[str, str],
    uses_model: bool,
) -> None:
    """Settled before indexing: with no provider, nothing later can call a model."""
    if saved:
        _saved_provider(repo)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    seen: dict[str, Any] = {}

    def stop(run: Any) -> None:
        seen["run"] = run
        raise click.exceptions.Exit(0)

    monkeypatch.setattr("repowise.cli.commands.init_cmd.command.index_repository", stop)
    monkeypatch.setattr(_prepare, "_ask_questions", _nobody_answers)
    monkeypatch.setattr(_prepare, "stdin_is_console", lambda: tty)

    result = _init(repo, *flags)

    assert "run" in seen, result.output
    assert (seen["run"].provider is not None) is uses_model
    assert bool(calls) is uses_model
    named = _NAMED in " ".join(result.output.split())
    assert named is (not uses_model and "--no-prose" not in flags)


@pytest.mark.parametrize("gate", [2.00, -1.0], ids=["under-the-gate", "over-the-gate"])
@pytest.mark.parametrize("flags", [[], ["--yes"], ["--progress", "json"]])
def test_a_found_key_is_never_spent_at_any_price(
    repo: Path,
    key: None,
    calls: list[str],
    monkeypatch: pytest.MonkeyPatch,
    gate: float,
    flags: list[str],
) -> None:
    monkeypatch.setattr(cost_gate, "COST_GATE_USD", gate)

    result = _init(repo, *flags, mix_stderr=False)

    assert result.exit_code == 0, result.output
    assert calls == []
    assert load_state(repo)["docs_mode"] == "deterministic"
    assert "provider" not in load_config(repo)
    if "json" in flags:
        events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        assert events[-1]["status"] == "ready"
        assert "ANTHROPIC_API_KEY" in result.stderr


@pytest.mark.parametrize(
    ("flags", "gate", "written"),
    [
        (["--prose"], 2.00, True),
        (["--prose"], -1.0, False),
        (["--prose", "--yes"], -1.0, True),
    ],
)
def test_a_chosen_model_still_meets_the_cost_gate(
    repo: Path,
    key: None,
    calls: list[str],
    monkeypatch: pytest.MonkeyPatch,
    flags: list[str],
    gate: float,
    written: bool,
) -> None:
    monkeypatch.setattr(cost_gate, "COST_GATE_USD", gate)

    _init(repo, *flags)

    assert calls
    assert load_state(repo)["docs_mode"] == ("llm" if written else "deterministic")
    # Saved as writing starts, so an interrupted run resumes with the same model.
    assert ("provider" in load_config(repo)) is written


def test_an_unreachable_provider_is_an_error_not_a_traceback(
    repo: Path, key: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    class APIConnectionError(Exception):
        """Named as the SDKs name theirs."""

    class Unreachable(MockProvider):
        async def generate(self, *args: Any, **kwargs: Any) -> Any:
            raise APIConnectionError("Connection error.")

    monkeypatch.setattr("repowise.core.providers.get_provider", lambda *_a, **_k: Unreachable())

    result = _init(repo, "--yes", "--prose")

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    out = " ".join(result.output.split())
    assert "Provider validation failed: Could not reach" in out
    assert "repowise init --no-prose" in out


@pytest.mark.parametrize("flags", [["--yes"], [], ["--yes", "--force"]])
def test_written_documentation_is_kept_when_the_key_is_not_used(
    repo: Path, key: None, calls: list[str], flags: list[str]
) -> None:
    assert _init(repo, "--yes", "--prose").exit_code == 0
    (repo / ".repowise" / "config.yaml").write_text("embedder: mock\n", encoding="utf-8")
    before, pages = load_state(repo), _pages(repo)
    calls.clear()
    _commit(repo)

    result = _init(repo, *flags)

    assert result.exit_code == 0, result.output
    assert calls == []
    _assert_kept(repo, pages, before)
    assert "repowise update --provider anthropic" in " ".join(result.output.split())


def _commit(repo: Path) -> None:
    (repo / "pkg" / "util.py").write_text("def helper():\n    return 2\n", encoding="utf-8")
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "two"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _assert_kept(repo: Path, pages: list[tuple], before: dict[str, Any]) -> None:
    """The pages are untouched, and the next model update starts from the commit they describe."""
    after = load_state(repo)
    assert _pages(repo) == pages
    assert after["docs_mode"] == "llm"
    assert after["total_pages"] == before["total_pages"]
    assert after["last_sync_commit"] != before["last_sync_commit"]
    assert after["last_docs_commit"] == before["last_sync_commit"]


@pytest.fixture
def written(repo: Path, key: None, calls: list[str], monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo whose wiki a model wrote, one commit ago. Its provider setting and key are gone."""
    assert _init(repo, "--yes", "--provider", "anthropic").exit_code == 0
    (repo / ".repowise" / "config.yaml").unlink()
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    _commit(repo)
    calls.clear()
    return repo


@pytest.fixture
def sibling(tmp_path: Path) -> Path:
    """A second repo beside ``repo``, first in the alphabet, so the workspace's primary."""
    other = tmp_path / "other"
    other.mkdir()
    (other / "main.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=other, check=True, capture_output=True)
    return other


def _init_workspace(root: Path, *flags: str, every: bool = True) -> Any:
    args = ["init", str(root), "--no-editor-setup", "--no-save-key", *flags]
    return CliRunner().invoke(cli, [*args, "--all"] if every else args)


def _read_nul(monkeypatch: pytest.MonkeyPatch) -> None:
    """``< NUL`` on Windows: ``isatty()`` is true and nobody can answer."""

    class Windows:
        platform = "win32"

        def __getattr__(self, name: str) -> Any:
            return getattr(sys, name)

    monkeypatch.setattr(_stdio, "sys", Windows())
    monkeypatch.setattr(_stdio, "_windows_console", lambda _stream: False)
    monkeypatch.setattr(
        "click.testing._NamedTextIOWrapper.isatty",
        lambda self: self.name == "<stdin>",
        raising=False,
    )


@pytest.mark.parametrize("flags", [["--no-prose"], []])
def test_a_workspace_opens_no_picker_when_nobody_can_answer(
    written: Path,
    sibling: Path,
    key: None,
    calls: list[str],
    monkeypatch: pytest.MonkeyPatch,
    flags: list[str],
) -> None:
    from repowise.cli.commands.init_cmd import _workspace_repos, workspace

    _read_nul(monkeypatch)
    opened: list[str] = []
    for module, name in (
        (_workspace_repos, "interactive_repo_select"),
        (workspace, "run_workspace_plan_screen"),
    ):
        monkeypatch.setattr(module, name, lambda *_a, _name=name, **_k: opened.append(_name))
    pages = _pages(written)

    result = _init_workspace(written.parent, *flags, every=False)

    assert opened == [], result.output
    assert result.exit_code == (1 if flags else 0), result.output
    assert _pages(written) == pages
    assert calls == []


def test_written_documentation_is_kept_with_no_provider_left(written: Path) -> None:
    pages, before = _pages(written), load_state(written)

    result = _init(written, "--yes")

    assert result.exit_code == 0, result.output
    _assert_kept(written, pages, before)
    out = " ".join(result.output.split())
    assert "No model configured. The documentation a model already wrote stays as it is." in out
    assert "from code" not in out
    assert f"{before['total_pages']} pages kept as written" in out


@pytest.mark.parametrize("flags", [["--no-prose"], ["--index-only"]])
def test_a_request_for_documentation_from_code_replaces_written_pages(
    written: Path, sibling: Path, flags: list[str]
) -> None:
    assert _init_workspace(written.parent, "--yes", *flags).exit_code == 0
    assert load_state(written)["docs_mode"] == "deterministic"


@pytest.mark.parametrize("flags", [[], ["--progress", "json"]])
def test_a_workspace_asks_before_code_replaces_written_pages(
    written: Path, sibling: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    pages, before = _pages(written), load_state(written)

    refused = _init_workspace(written.parent, "--no-prose", *flags)

    assert refused.exit_code == 1, refused.output
    assert "Re-run with --yes to confirm" in " ".join(refused.output.split())
    if flags:
        return
    assert "already in: repo." in " ".join(refused.output.split())
    monkeypatch.setattr(_prepare, "_is_noninteractive_stream", lambda: False)
    asked: list[str] = []
    monkeypatch.setattr(click, "confirm", lambda text, **_k: asked.append(text))
    declined = _init_workspace(written.parent, "--no-prose")
    assert declined.exit_code == 0, declined.output
    assert len(asked) == 1 and "Nothing changed." in declined.output
    assert _pages(written) == pages
    assert load_state(written) == before
    assert not (sibling / ".repowise").exists()
    assert not (written.parent / ".repowise-workspace.yaml").exists()


@pytest.mark.parametrize("workspace", [False, True])
def test_a_dry_run_without_a_model_is_not_refused(
    written: Path, sibling: Path, workspace: bool
) -> None:
    pages, before = _pages(written), load_state(written)

    if workspace:
        result = _init_workspace(written.parent, "--no-prose", "--dry-run")
    else:
        result = _init(written, "--no-prose", "--dry-run")

    assert result.exit_code == 0, result.output
    assert _pages(written) == pages
    assert load_state(written) == before


def test_a_workspace_keeps_the_pages_of_a_repo_that_is_not_the_primary(
    written: Path, sibling: Path
) -> None:
    pages, before = _pages(written), load_state(written)

    result = _init_workspace(written.parent, "--yes")

    assert result.exit_code == 0, result.output
    _assert_kept(written, pages, before)
    assert load_state(sibling)["docs_mode"] == "deterministic"
    assert "documentation skipped" not in result.output


@pytest.mark.parametrize("workspace", [False, True])
def test_a_fast_init_leaves_the_pages_owed_their_update(
    written: Path, sibling: Path, workspace: bool
) -> None:
    pages, before = _pages(written), load_state(written)

    if workspace:
        result = _init_workspace(written.parent, "--yes", "--mode", "fast")
    else:
        result = _init(written, "--yes", "--mode", "fast")

    assert result.exit_code == 0, result.output
    _assert_kept(written, pages, before)
    assert load_state(written)["run_mode"] == "fast"


@pytest.mark.parametrize("nul", [False, True])
@pytest.mark.parametrize("workspace", [False, True])
def test_a_declined_cost_keeps_written_pages(
    written: Path,
    sibling: Path,
    calls: list[str],
    monkeypatch: pytest.MonkeyPatch,
    workspace: bool,
    nul: bool,
) -> None:
    if nul:
        _read_nul(monkeypatch)
    pages, before = _pages(written), load_state(written)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")
    monkeypatch.setattr(cost_gate, "COST_GATE_USD", -1.0)

    if workspace:
        result = _init_workspace(written.parent, "--provider", "anthropic")
    else:
        result = _init(written, "--provider", "anthropic")

    assert result.exit_code == 2, result.output
    _assert_kept(written, pages, before)
    out = " ".join(result.output.split())
    assert "documentation kept as it was" in out
    if workspace:
        assert load_state(sibling)["docs_mode"] == "deterministic"
    else:
        assert "Building documentation from code" not in out


def test_a_failed_generation_leaves_a_workspace_repo_written(
    written: Path, sibling: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.cli.commands.init_cmd import workspace

    pages, before = _pages(written), load_state(written)

    def fail(**_kwargs: Any) -> None:
        raise RuntimeError("the model went away")

    monkeypatch.setattr(workspace, "run_repo_generation", fail)

    result = _init_workspace(written.parent, "--yes", "--provider", "anthropic")

    assert result.exit_code == 2, result.output
    _assert_kept(written, pages, before)


def test_kept_documentation_is_reported_as_written(
    written: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.cli.commands.init_cmd import _finish

    seen: dict[str, Any] = {}
    monkeypatch.setattr(_finish, "record_index_outcome", lambda **fields: seen.update(fields))

    assert _init(written, "--yes").exit_code == 0

    assert seen["docs_mode"] == "llm"


def test_kept_documentation_keeps_what_it_still_owes(
    repo: Path, key: None, calls: list[str]
) -> None:
    """The new index settles its half; the pages still wait for a model."""
    from repowise.core.upgrade import STORE_FORMAT_VERSION_KEY, pending_wiki_rebuilds

    assert _init(repo, "--yes", "--prose").exit_code == 0
    state = load_state(repo)
    state["index_ahead"] = {"paths": ["pkg/util.py"], "config": {"traversal": "x"}}
    state["renderer_fingerprint"] = "older"
    state[STORE_FORMAT_VERSION_KEY] = 2
    state_file = repo / ".repowise" / "state.json"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    owed = pending_wiki_rebuilds(state)
    assert owed
    (repo / ".repowise" / "config.yaml").write_text("wiki_style: caveman\n", encoding="utf-8")
    generation = state["config_dependency_fingerprints"]["generation"]

    assert _init(repo, "--yes").exit_code == 0

    after = load_state(repo)
    assert after["index_ahead"] == {**state["index_ahead"], "settled": True}
    assert after["renderer_fingerprint"] == "older"
    assert pending_wiki_rebuilds(after) == owed
    assert after["config_dependency_fingerprints"]["generation"] == generation


@pytest.mark.parametrize(
    ("docs_mode", "writer", "saved", "wanted"),
    [
        ("deterministic", None, False, False),
        ("deterministic", None, True, True),
        ("llm", None, False, True),
        ("llm", "anthropic", False, True),
        ("llm", "openai", False, False),
        ("llm", "openai", True, True),
    ],
)
def test_background_work_leaves_a_found_key_alone(
    repo: Path, key: None, docs_mode: str, writer: str | None, saved: bool, wanted: bool
) -> None:
    """The change summaries an update starts, and the server's sync job."""
    from repowise.core.changes.summary import summaries_wanted
    from repowise.server.job_executor import _JobSpec, _resolve_llm_client

    if saved:
        _saved_provider(repo)
    (repo / ".repowise").mkdir(exist_ok=True)
    save_state(repo, {"docs_mode": docs_mode, "provider": writer})
    spec = _JobSpec("job", "repo", str(repo), {}, "sync", [], "comprehensive")

    assert summaries_wanted(repo) is wanted
    client, skipped = _resolve_llm_client(spec)
    assert (client is not None) is wanted
    assert skipped is None


def _pages(repo: Path) -> list[tuple]:
    import sqlite3

    with sqlite3.connect(repo / ".repowise" / "wiki.db") as conn:
        return conn.execute(
            "select id, provider_name, content from wiki_pages order by id"
        ).fetchall()


@pytest.mark.parametrize("with_key", [False, True])
def test_a_login_is_named_and_never_used(
    repo: Path, calls: list[str], monkeypatch: pytest.MonkeyPatch, with_key: bool
) -> None:
    auth = SimpleNamespace(offer=True, billing="Claude team plan: uses your plan quota")
    monkeypatch.setattr(
        "repowise.cli.ui.subscription.logged_in_agent_providers", lambda: {"claude_cli": auth}
    )
    if with_key:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")

    out = " ".join(_init(repo, "--yes").output.split())

    assert calls == []
    # One line about a model, never two.
    assert ("Claude Code is signed in" in out) is not with_key
    assert (_NAMED in out) is with_key


def test_a_workspace_leaves_a_found_key_alone(
    tmp_path: Path, repo: Path, sibling: Path, key: None, calls: list[str]
) -> None:
    # One member already has documentation a model wrote.
    assert _init(repo, "--yes", "--prose").exit_code == 0
    (repo / ".repowise" / "config.yaml").unlink()
    pages = _pages(repo)
    calls.clear()

    result = CliRunner().invoke(
        cli, ["init", str(tmp_path), "--yes", "--no-editor-setup", "--no-save-key"]
    )

    assert result.exit_code == 0, result.output
    assert calls == []
    assert _NAMED in " ".join(result.output.split())
    assert load_state(repo)["docs_mode"] == "llm"
    assert _pages(repo) == pages
    assert load_state(sibling)["docs_mode"] == "deterministic"


@pytest.mark.parametrize("chosen", ["other", "repo"], ids=["primary", "second"])
def test_a_workspace_writes_only_the_repo_that_names_a_provider(
    tmp_path: Path, repo: Path, sibling: Path, key: None, calls: list[str], chosen: str
) -> None:
    named = tmp_path / chosen
    found = repo if named == sibling else sibling
    _saved_provider(named)

    result = _init_workspace(tmp_path, "--yes")

    assert result.exit_code == 0, result.output
    assert calls
    assert load_state(named)["docs_mode"] == "llm"
    assert load_state(found)["docs_mode"] == "deterministic"
    assert "provider" not in load_config(found)
    out = " ".join(result.output.split())
    assert out.count(_NAMED) == 1
    assert f"{found.name} {_NAMED}" in out
    # A bare `repowise generate` is refused in the workspace root.
    assert f'repowise generate "{found}" --provider anthropic' in result.output.replace("\n", "")


def test_a_repo_picked_without_the_primary_follows_its_own_settings(
    tmp_path: Path, repo: Path, sibling: Path, key: None, calls: list[str]
) -> None:
    assert _init_workspace(tmp_path, "--yes").exit_code == 0
    _saved_provider(sibling)

    result = CliRunner().invoke(
        cli, ["init", str(tmp_path), "--yes", "--repos", "repo", "--no-editor-setup"]
    )

    assert result.exit_code == 0, result.output
    assert calls == []
    assert load_state(repo)["docs_mode"] == "deterministic"


@pytest.mark.parametrize("primary_names", ["anthropic", "openai"])
def test_prose_writes_each_workspace_repo_with_its_own_provider(
    tmp_path: Path,
    repo: Path,
    sibling: Path,
    key: None,
    calls: list[str],
    monkeypatch: pytest.MonkeyPatch,
    primary_names: str,
) -> None:
    from repowise.cli import helpers

    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake")
    second = "openai" if primary_names == "anthropic" else "anthropic"
    for path, name in ((sibling, primary_names), (repo, second)):
        (path / ".repowise").mkdir()
        (path / ".repowise" / "config.yaml").write_text(f"provider: {name}\n", encoding="utf-8")
    asked: dict[Path, tuple] = {}
    real = helpers.resolve_provider

    def resolve(name: str | None, model: str | None, repo_path: Path | None = None) -> Any:
        asked[Path(repo_path)] = (name, model)
        return real(name, model, repo_path)

    monkeypatch.setattr(helpers, "resolve_provider", resolve)

    result = _init_workspace(tmp_path, "--yes", "--prose", "--embedder", "mock")

    assert result.exit_code == 0, result.output
    assert asked == {sibling: (None, None), repo: (None, None)}


def test_a_blank_model_flag_chooses_nothing_in_a_workspace(
    tmp_path: Path, repo: Path, sibling: Path, key: None, calls: list[str]
) -> None:
    result = _init_workspace(tmp_path, "--yes", "--model", "   ")

    assert result.exit_code == 0, result.output
    assert calls == []
    assert load_state(repo)["docs_mode"] == load_state(sibling)["docs_mode"] == "deterministic"


def test_a_provider_flag_counts_for_every_workspace_repo(
    tmp_path: Path, repo: Path, sibling: Path, key: None, calls: list[str]
) -> None:
    result = _init_workspace(tmp_path, "--yes", "--provider", "anthropic")

    assert result.exit_code == 0, result.output
    assert load_state(repo)["docs_mode"] == load_state(sibling)["docs_mode"] == "llm"


def test_a_workspace_uses_the_key_with_prose(
    tmp_path: Path, repo: Path, sibling: Path, key: None, calls: list[str]
) -> None:

    CliRunner().invoke(
        cli, ["init", str(tmp_path), "--yes", "--prose", "--no-editor-setup", "--no-save-key"]
    )

    assert calls
    assert load_state(repo)["docs_mode"] == "llm"


@pytest.mark.parametrize(
    ("docs_mode", "asked", "saved", "index_only"),
    [
        ("llm", False, False, True),
        ("llm", True, False, False),
        ("llm", False, True, False),
        ("deterministic", False, False, False),
    ],
)
def test_a_seeded_worktree_updates_without_a_found_key(
    repo: Path,
    key: None,
    capsys: pytest.CaptureFixture[str],
    docs_mode: str,
    asked: bool,
    saved: bool,
    index_only: bool,
) -> None:
    from repowise.cli.commands.init_cmd._options import InitOptions

    (repo / ".repowise").mkdir()
    save_state(repo, {"docs_mode": docs_mode})
    if saved:
        _saved_provider(repo)
    fields = dict.fromkeys(InitOptions.__dataclass_fields__)
    opts = InitOptions(**{**fields, "index_only": False, "prose": True if asked else None})

    assert _seed._leave_found_key(opts, [repo]).index_only is index_only
    named = _NAMED in " ".join(capsys.readouterr().out.split())
    assert named is not (asked or saved)


@pytest.mark.parametrize(
    ("yes", "console", "provider_name", "saved", "uses_model"),
    [
        (False, False, None, False, False),
        (True, True, None, False, False),
        (False, True, None, False, True),
        (True, False, "anthropic", False, True),
        (True, False, None, True, True),
    ],
)
def test_update_full_follows_the_same_rule(
    repo: Path,
    key: None,
    monkeypatch: pytest.MonkeyPatch,
    yes: bool,
    console: bool,
    provider_name: str | None,
    saved: bool,
    uses_model: bool,
) -> None:
    monkeypatch.setattr(cost_gate, "_is_noninteractive_stream", lambda: not console)
    if saved:
        _saved_provider(repo)

    provider = upgrade_flow._resolve_upgrade_provider(
        provider_name, None, repo, {"docs_mode": "none"}, yes=yes
    )

    assert (provider is not None) is uses_model


def test_update_full_refuses_to_replace_written_documentation(repo: Path, key: None) -> None:
    with pytest.raises(click.ClickException, match="Found ANTHROPIC_API_KEY"):
        upgrade_flow._resolve_upgrade_provider(None, None, repo, {"docs_mode": "llm"}, yes=True)


def test_update_full_leaves_a_found_key_alone_on_a_full_index(
    repo: Path, key: None, calls: list[str]
) -> None:
    assert _init(repo, "--yes", "--prose").exit_code == 0
    (repo / ".repowise" / "config.yaml").unlink()
    _commit(repo)
    pages, before = _pages(repo), load_state(repo)
    calls.clear()

    result = CliRunner().invoke(cli, ["update", str(repo), "--full", "--yes", "--no-workspace"])

    assert result.exit_code != 0
    assert _NAMED in " ".join(result.output.split())
    assert calls == []
    assert _pages(repo) == pages
    assert load_state(repo) == before

    preview = CliRunner().invoke(
        cli, ["update", str(repo), "--full", "--yes", "--dry-run", "--no-workspace"]
    )
    assert preview.exit_code == 0, preview.output
    assert _NAMED in " ".join(preview.output.split())
    assert calls == []


def test_generate_in_a_workspace_root_asks_for_one_repo(tmp_path: Path) -> None:
    (tmp_path / ".repowise-workspace.yaml").write_text("version: 1\nrepos: []\n", encoding="utf-8")

    result = CliRunner().invoke(cli, ["generate", str(tmp_path)])

    assert result.exit_code != 0
    out = " ".join(result.output.split())
    assert "Run it inside a repo" in out
    assert "repowise init" not in out


def test_an_interrupted_run_resumes_with_the_model_it_was_given(
    repo: Path, key: None, calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the model writes, only the command can carry the choice."""
    from repowise.cli.commands.init_cmd import _ingest

    async def stop(*_a: Any, **_k: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(_ingest, "_index_with_resume", stop)

    result = _init(
        repo, "--provider", "anthropic", "--model", "m1", "--progress", "json", mix_stderr=False
    )

    assert result.exit_code == 130, result.stderr
    summary = json.loads(result.stdout.splitlines()[-1])
    assert summary["next"] == ["repowise init --resume --provider mock --model m1"]


def test_kept_pages_keep_their_baseline_in_a_folder_without_commits(
    tmp_path: Path, key: None, calls: list[str]
) -> None:
    from repowise.core.ingestion.content_baseline import load_baseline

    root = tmp_path / "plain"
    root.mkdir()
    (root / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    assert _init(root, "--yes", "--prose").exit_code == 0
    (root / ".repowise" / "config.yaml").unlink()
    before = load_baseline(root)
    assert before
    (root / "app.py").write_text("def main():\n    return 2\n", encoding="utf-8")

    assert _init(root, "--yes").exit_code == 0

    assert load_baseline(root) == before


def test_the_note_never_prints_the_key(repo: Path, key: None) -> None:
    note = unused_key_note("anthropic", repo, "repowise generate")

    assert "sk-ant-fake" not in note
    assert "repowise generate --provider anthropic" in note
    assert "\n" not in note
