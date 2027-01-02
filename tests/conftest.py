"""Root test configuration — fixtures available to all test modules."""

from __future__ import annotations

import errno
import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# Git's auto-maintenance runs detached after commands like ``git commit`` and
# creates and removes ``.git/objects/maintenance.lock`` while a test may be
# copying that ``.git`` with ``shutil.copytree``. Turn it off for every git
# process the suite starts, appending to any GIT_CONFIG_* pairs already set.
_count = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
for _i, (_key, _value) in enumerate((("maintenance.auto", "false"), ("gc.auto", "0")), _count):
    os.environ[f"GIT_CONFIG_KEY_{_i}"] = _key
    os.environ[f"GIT_CONFIG_VALUE_{_i}"] = _value
os.environ["GIT_CONFIG_COUNT"] = str(_count + 2)

#: Seconds per test file from a CI run, written by scripts/shard_weights.py.
SHARD_WEIGHTS = Path(__file__).with_name("shard_weights.json")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--shard",
        metavar="K/N",
        help="Run only shard K of N (1-based). Whole test files go to one shard: "
        "files in tests/shard_weights.json are packed by their recorded time, "
        "the rest go by a hash of their path, so every run splits the same way.",
    )


def _shard(value: str) -> tuple[int, int]:
    try:
        k, n = (int(part) for part in value.split("/"))
    except ValueError:
        raise pytest.UsageError(f"--shard takes K/N, e.g. 1/2; got {value!r}") from None
    if not 1 <= k <= n:
        raise pytest.UsageError(f"--shard {value}: K must be between 1 and N")
    return k, n


def shard_buckets(files: set[str], n: int, weights: dict[str, float]) -> dict[str, int]:
    """0-based shard per test file.

    Weighted files are packed greedily, heaviest first, into the lightest
    shard; ties break by path so every xdist worker agrees. A file with no
    weight (new, or under the recorded floor) goes by an md5 of its path;
    ``hash()`` is salted per process.
    """
    totals = [0.0] * n
    out: dict[str, int] = {}
    for path in sorted(files & weights.keys(), key=lambda p: (-weights[p], p)):
        out[path] = totals.index(min(totals))
        totals[out[path]] += weights[path]
    for path in files - out.keys():
        out[path] = int(hashlib.md5(path.encode(), usedforsecurity=False).hexdigest(), 16) % n
    return out


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    value = config.getoption("--shard")
    if not value:
        return
    k, n = _shard(value)
    rel = {item: item.path.relative_to(config.rootpath).as_posix() for item in items}
    weights = json.loads(SHARD_WEIGHTS.read_text(encoding="utf-8")) if SHARD_WEIGHTS.exists() else {}
    buckets = shard_buckets(set(rel.values()), n, weights)
    keep = [item for item in items if buckets[rel[item]] == k - 1]
    if len(keep) < len(items):
        config.hook.pytest_deselected(items=[item for item in items if buckets[rel[item]] != k - 1])
        items[:] = keep


@pytest.fixture(scope="session")
def new_temp_dir(tmp_path_factory: pytest.TempPathFactory):
    """Makes a new empty directory in the run's temp root, named *prefix* plus a number.

    ``tmp_path_factory.mktemp`` lists the whole temp root to find the next
    number, so its cost grows with every test already run: about 100 ms a test
    by the end of a CI shard. A counter needs no listing, and no path is ever
    used twice, so a cache keyed on a path cannot carry over between tests.
    """
    root = tmp_path_factory.getbasetemp()
    numbers = itertools.count()

    def make(prefix: str) -> Path:
        path = root / f"{prefix}-{next(numbers)}"
        path.mkdir(mode=0o700)
        return path

    return make


@pytest.fixture
def tmp_path(request: pytest.FixtureRequest, new_temp_dir) -> Path:
    """pytest's ``tmp_path``, numbered by a counter (see :func:`new_temp_dir`)."""
    return new_temp_dir(re.sub(r"\W", "_", request.node.name)[:30])


@pytest.fixture(autouse=True)
def _ceiling_workspace_walk(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Keep the workspace walk inside the run's temp root.

    ``find_workspace_root`` walks up to the filesystem root, so a tmp_path
    that sits below a directory holding ``.repowise-workspace.yaml`` (say
    ``~/work/.tmp``) makes unit tests find the developer's real workspace
    instead of none. Ceiling the walk at the root of every tmp_path, which no
    test writes to. Asking for tmp_path itself would make a directory for each
    test, most of which never use one.
    """
    from repowise.core.workspace.config import WORKSPACE_CEILING_ENV_VAR

    monkeypatch.setenv(WORKSPACE_CEILING_ENV_VAR, str(tmp_path_factory.getbasetemp()))


@pytest.fixture(scope="session", autouse=True)
def _no_telemetry_network(tmp_path_factory: pytest.TempPathFactory):
    """Guarantee no test emits telemetry over the network or into real state.

    The MCP instrument seam emits an ``mcp_tool_call`` event via the core
    emitter's ``_post``; a test that drives the real wrapper with consent
    enabled would otherwise POST to the production ingest endpoint. Patch that
    sink to a no-op. Tests that assert emit behaviour re-patch it at function
    scope and still never touch the network.

    The CLI's ``command_run`` path is not patched here — its tests patch
    ``PlatformClient.post`` at the class level, so patching the
    ``default_client`` instance would shadow those patches. Its delivery is
    already off under pytest (``emitter._under_test``); what this fixture adds
    is redirecting the event spool, so a test that records an event cannot
    leave it queued in the real ``~/.repowise`` for a later real invocation to
    deliver.
    """
    from _pytest.monkeypatch import MonkeyPatch

    mp = MonkeyPatch()
    try:
        from repowise.core.platform import telemetry as _core_telemetry

        mp.setattr(_core_telemetry, "_post", lambda envelope: None, raising=False)
    except Exception:
        pass
    try:
        from repowise.cli.platform.telemetry import spool as _cli_spool

        spool_path = tmp_path_factory.mktemp("telemetry") / _cli_spool.SPOOL_FILENAME
        mp.setattr(_cli_spool, "_path", lambda: spool_path)
    except Exception:
        pass
    yield
    mp.undo()


@pytest.fixture(scope="session", autouse=True)
def _no_real_editor_setup():
    """Guarantee no test repoints the developer's real global editor config.

    ``repowise init`` (and ``doctor``'s self-heal path) defaults to
    ``--editor-setup`` on, which rewrites the *global*, machine-wide MCP
    server registration (e.g. ``~/.claude/settings.json``) to point at
    whatever repo path was just indexed. A test that drives the real CLI
    against a ``tmp_path`` fixture repo — e.g.
    ``tests/integration/test_cli.py``'s lock/watcher tests, which call
    ``init`` through ``CliRunner`` in-process rather than mocking it out —
    was doing exactly that: it repointed the developer's actual Claude Code
    MCP entry at a pytest temp directory that gets wiped on reboot, breaking
    every other project's ``repowise`` MCP tools until the *next*
    ``doctor``/``update`` run happened to self-heal it back (and even then,
    an already-running Claude Code session keeps using the stale spawn
    command it cached at connect time, since it has no reason to re-read
    the file mid-session).

    ``REPOWISE_SKIP_EDITOR_SETUP`` is the exact env var editor_setup.py and
    doctor's self-heal migrations already gate on — set once, for the whole
    session, so no test (present or future) can hit this by omission the
    way the lock/watcher tests did.
    """
    from _pytest.monkeypatch import MonkeyPatch

    mp = MonkeyPatch()
    mp.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _no_declared_claude_plugin(monkeypatch):
    """The developer's plugin declaration never reaches a test.

    With it set, registration writes nothing and every test expecting a write fails.
    """
    monkeypatch.delenv("REPOWISE_CLAUDE_PLUGIN_INSTALLED", raising=False)


@pytest.fixture(autouse=True)
def _not_run_from_a_worktree(monkeypatch):
    """Registration tests read the same whether pytest runs from a worktree's venv or not."""
    from repowise.cli.editor_integrations import claude_config

    monkeypatch.setattr(claude_config, "running_from_worktree", lambda: False)


@pytest.fixture(autouse=True)
def _no_local_ollama_probe(monkeypatch):
    """No test reaches an Ollama on this machine: the probe answers "not running".

    Provider checks connect to localhost:11434, so a test would pass or fail by
    whether the developer has Ollama up. Tests about a running server patch it to True.
    """
    from repowise.cli.ui import provider_selection

    monkeypatch.setattr(provider_selection, "endpoint_answers", lambda _url: False)


@pytest.fixture(scope="session", autouse=True)
def _no_claude_config_dir():
    """A developer's CLAUDE_CONFIG_DIR must not send a faked HOME's Claude writes elsewhere."""
    from _pytest.monkeypatch import MonkeyPatch

    mp = MonkeyPatch()
    mp.delenv("CLAUDE_CONFIG_DIR", raising=False)
    yield
    mp.undo()


@pytest.fixture(scope="session", autouse=True)
def _no_background_commit_health():
    """Keep updates and inits under test from leaving detached scanner processes behind."""
    from _pytest.monkeypatch import MonkeyPatch

    mp = MonkeyPatch()
    mp.setenv("REPOWISE_COMMIT_HEALTH_BACKGROUND", "0")
    mp.setenv("REPOWISE_CHANGE_SUMMARIES_BACKGROUND", "0")
    yield
    mp.undo()


@pytest.fixture(scope="session", autouse=True)
def _no_background_pricing_scan():
    """Keep servers under test from scanning the developer's agent transcripts."""
    from _pytest.monkeypatch import MonkeyPatch

    mp = MonkeyPatch()
    mp.setenv("REPOWISE_PRICING_WARM", "0")
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _isolate_db_url_env():
    """Stop one test's database URL from redirecting every later test.

    ``resolve_db_url`` checks ``REPOWISE_DB_URL`` / ``REPOWISE_DATABASE_URL``
    *before* the explicit ``repo_path`` it is handed, so whatever holds those
    variables decides where every index write in the process lands.

    ``serve_cmd`` assigns ``REPOWISE_DB_URL`` directly on ``os.environ`` when it
    finds a ``.repowise/`` beside the cwd, which is right for a real ``serve``
    process and wrong inside pytest: a test that drives the real ``serve``
    command in-process leaves the *developer's own* database pinned for the
    rest of the session, and every later test that indexes a ``tmp_path``
    fixture repo writes its rows there instead of into its own store. That is
    how a suite run leaves hundreds of ``repo`` rows, pointing at temp
    directories, in the checkout you are working in.

    Snapshot and restore rather than pin a value: a test that sets its own URL
    must keep working, and one that sets none must still fall through to
    ``<repo>/.repowise/wiki.db``. Only the leak across the test boundary is
    closed.
    """
    saved = {k: os.environ.get(k) for k in ("REPOWISE_DB_URL", "REPOWISE_DATABASE_URL")}
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture(autouse=True)
def _isolate_tokens_file(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory):
    """Keep a developer's ``~/.repowise/tokens.yaml`` from turning server auth on."""
    missing = tmp_path_factory.getbasetemp() / "no-tokens.yaml"
    monkeypatch.setenv("REPOWISE_TOKENS_FILE", str(missing))


@pytest.fixture(autouse=True)
def _strict_graph_build(monkeypatch: pytest.MonkeyPatch):
    """A resolver bug fails the test instead of being skipped per file."""
    monkeypatch.setenv("REPOWISE_STRICT_GRAPH", "1")


_REAL_HOME = Path.home()


@pytest.fixture(autouse=True)
def _isolate_provider_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
):
    """Keep a developer's ``~/.repowise`` provider and embedder settings out.

    Every LLM resolver reads ``provider_config.json`` (global default, stored
    keys) and the embedder resolver reads ``~/.repowise/config.yaml``, so real
    ones on the machine would decide what a test resolves. A test that moves
    ``Path.home`` on purpose still gets its own home.
    """
    scratch = tmp_path_factory.mktemp("provider-config")
    monkeypatch.setenv("REPOWISE_CONFIG_DIR", str(scratch))
    from repowise.core.providers.embedding import resolve as embedding_resolve

    def _global_embedder_config() -> Path:
        home = Path.home()
        return (scratch if home == _REAL_HOME else home / ".repowise") / "config.yaml"

    monkeypatch.setattr(embedding_resolve, "global_config_path", _global_embedder_config)
    sys.modules["repowise.core.providers.llm.resolve"].clear_cache()


@pytest.fixture(autouse=True)
def _fresh_per_index_caches():
    """Drop the MCP server's per-index caches before every test.

    Test repositories share one id and one ``updated_at`` and have no state file,
    so every test's index looks the same to the cache key. Looked up in
    ``sys.modules`` so a test that never loads the server pays nothing.
    """
    for name in ("_basis", "_scope", "_graph_files", "tool_overview.graph", "_components"):
        module = sys.modules.get(f"repowise.server.mcp_server.{name}")
        if module is not None:
            module.reset_cache()


@pytest.fixture(autouse=True)
def _isolate_structlog_config():
    """Restore structlog's global configuration after every test.

    ``configure_cli_logging`` / ``silence_logs_for_machine_output`` install a
    filtering bound logger at ERROR process-wide and never undo it, so the
    first test to exercise a CLI command silences every ``info`` and
    ``warning`` for the rest of the session.

    That is invisible until a test asserts on a log record.
    ``structlog.testing.capture_logs`` swaps the *processor chain*, not the
    *wrapper class*, so a filtering logger drops the event before ``LogCapture``
    ever runs and the test reads an empty list. Tests collected after
    ``tests/unit/cli`` therefore pass alone and fail in a full run.

    Snapshot and restore rather than reset to defaults: a test that configures
    structlog on purpose keeps working, and the next test still starts clean.
    """
    import structlog

    saved = structlog.get_config()
    try:
        yield
    finally:
        structlog.configure(**saved)

@pytest.fixture(autouse=True)
def _isolate_silenced_logger_levels():
    """Restore stdlib logger levels mutated by silence_logs_for_machine_output.

    That helper also calls ``logging.getLogger(name).setLevel(logging.ERROR)``
    on ``httpx``, ``httpcore``, ``repowise.core``, and ``repowise.server`` —
    process-global state that ``_isolate_structlog_config`` (above) does not
    touch, since it only snapshots structlog's own configuration.

    Without this, a test that exercises any ``--format json``/``--format md``
    command leaves those loggers raised to ERROR for the rest of the session.
    A later test asserting a ``caplog`` record from a module under
    ``repowise.core`` or ``repowise.server`` then reads an empty list: the
    module's own logger has no level set, so its *effective* level is
    inherited from the ancestor now pinned at ERROR, and
    ``logger.warning(...)`` is dropped before any handler — including
    ``caplog``'s — ever runs. Same failure shape as the structlog case
    above: passes when the file is run alone, fails only in a full run,
    depending on whether a machine-output command executed first (#1976).

    Snapshot and restore rather than reset to ``NOTSET``: a test that sets a
    level on purpose keeps working, and the next test still starts clean.
    """
    import logging

    from repowise.cli.helpers import MACHINE_OUTPUT_LOGGER_NAMES

    loggers = [logging.getLogger(name) for name in MACHINE_OUTPUT_LOGGER_NAMES]
    previous_levels = [logger.level for logger in loggers]
    try:
        yield
    finally:
        for logger, level in zip(loggers, previous_levels, strict=True):
            logger.setLevel(level)

@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Absolute path to the repository root."""
    return Path(__file__).parent.parent


@pytest.fixture(scope="session")
def sample_repo_path(repo_root: Path) -> Path:
    """Path to the multi-language sample repository used in integration tests."""
    path = repo_root / "tests" / "fixtures" / "sample_repo"
    assert path.exists(), (
        f"Sample repo not found at {path}. Run 'make install' to ensure test fixtures are in place."
    )
    return path


@pytest.fixture
def sample_repo_copy(sample_repo_path: Path, tmp_path: Path) -> Path:
    """A git-backed copy of sample_repo for tests that write into it.

    The pipeline reads git history, so the copy gets one commit of its own.
    """
    dest = tmp_path / "sample_repo"
    shutil.copytree(sample_repo_path, dest)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e.x",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e.x",
    }
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", *args], cwd=dest, check=True, capture_output=True, env=env)
    return dest


@pytest.fixture(scope="session")
def fixtures_dir(repo_root: Path) -> Path:
    """Path to the tests/fixtures/ directory."""
    return repo_root / "tests" / "fixtures"


@pytest.fixture
def dry_violation_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    """Show ``dry_violation`` and its plans for tests of the clone mechanics the registry hides."""
    from repowise.core.analysis import finding_registry

    for name in ("dry_violation", "extract_helper"):
        monkeypatch.delitem(finding_registry.REGISTRY, name)


@pytest.fixture
def deny_listing(monkeypatch: pytest.MonkeyPatch):
    """``deny(path, error)`` makes listing *path* raise *error*; ``deny(path, None)`` allows it again.

    ``os.walk`` sees the same failure on every system, where a real permission
    change needs a non-root POSIX user or a Windows ACL.
    """
    denied: dict[str, type[OSError]] = {}
    real = os.scandir

    def scandir(path="."):
        error = None if isinstance(path, int) else denied.get(os.path.normcase(os.path.abspath(path)))
        if error is not None:
            code = {PermissionError: errno.EACCES, FileNotFoundError: errno.ENOENT}[error]
            raise error(code, os.strerror(code), os.fspath(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)

    def deny(path: Path, error: type[OSError] | None = PermissionError) -> None:
        key = os.path.normcase(os.path.abspath(path.resolve()))
        denied.pop(key, None)
        if error is not None:
            denied[key] = error

    return deny
