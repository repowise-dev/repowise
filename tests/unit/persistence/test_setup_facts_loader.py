"""``load_setup_facts`` over a real index and checkout: each fact from its own read."""

from __future__ import annotations

import datetime
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from repowise.core.persistence import create_engine, create_session_factory, get_session
from repowise.core.persistence.crud import upsert_repository
from repowise.core.persistence.crud.analysis.actions import load_actions_view
from repowise.core.persistence.crud.analysis.setup_facts import (
    dismiss_setup,
    load_setup_facts,
    with_current_call,
)
from repowise.core.persistence.database import init_db
from repowise.core.persistence.models import GitCommit

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "evidence"


@pytest.fixture
async def indexed(tmp_path: Path):
    root = (tmp_path / "repo").resolve()
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / ".repowise").mkdir()
    engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
    await init_db(engine)
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        repo = await upsert_repository(session, name="repo", local_path=str(root), url="")
        later = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1)
        session.add_all(
            GitCommit(repository_id=repo.id, sha=f"c{i}", author_name="Ada",
                      author_email="ada@x.io", committed_at=later, subject="feat")
            for i in range(3)
        )  # fmt: skip
        await session.commit()
        repo_id = repo.id
    try:
        yield root, factory, repo_id
    finally:
        await engine.dispose()


async def test_facts_come_from_the_index_and_the_checkout(indexed) -> None:
    root, factory, repo_id = indexed
    (root / "coverage.xml").write_text("<coverage/>", encoding="utf-8")
    bench = root / ".benchmarks" / "Linux-CPython-3.13-64bit"
    bench.mkdir(parents=True)
    shutil.copy(_FIXTURES / "pytest_benchmark.json", bench / "0001_base.json")

    async with get_session(factory) as session:
        facts = await load_setup_facts(session, repo_id, root, rewrite_hook=False)
    assert facts.sync_hook is False
    assert facts.coverage_ingested is False and facts.runtime_stored is False
    assert [r.path for r in facts.coverage_reports] == ["coverage.xml"]
    assert [(f.path, f.kind) for f in facts.evidence_files] == [
        (".benchmarks/Linux-CPython-3.13-64bit/0001_base.json", "pytest-benchmark")
    ]
    assert facts.synced_commits == 3
    assert facts.agent_calls == 0 and facts.first_call_at is None
    assert facts.always_load is False and facts.rewrite_hook is False
    assert facts.distill_declined is False
    assert not facts.unavailable


async def test_a_distill_decline_init_recorded_is_read(indexed) -> None:
    root, factory, repo_id = indexed
    (root / ".repowise" / "config.yaml").write_text(
        "distill:\n  commands:\n    enabled: false\n", encoding="utf-8"
    )
    async with get_session(factory) as session:
        facts = await load_setup_facts(session, repo_id, root, rewrite_hook=False)
    assert facts.distill_declined is True


async def test_the_view_records_the_answer_and_a_dismissal_holds(indexed) -> None:
    root, factory, repo_id = indexed
    async with get_session(factory) as session:
        facts = with_current_call(await load_setup_facts(session, repo_id, root))
        view = await load_actions_view(session, repo_id, setup=facts)
        assert view["setup"]["offer"] == "finish_setup"
        assert (root / ".repowise" / "setup.json").exists()

        await dismiss_setup(session, repo_id)
        await session.commit()
        view = await load_actions_view(session, repo_id, setup=facts)
    assert view["setup"]["dismissed"] is True and view["setup"]["offer"] is None
    assert view["setup"]["open"] >= 1


async def test_the_offer_is_made_once_per_rung(indexed) -> None:
    from repowise.core.setup_state import offered_steps, read_setup_state

    root, factory, repo_id = indexed
    async with get_session(factory) as session:
        facts = with_current_call(await load_setup_facts(session, repo_id, root))
        offered = await load_actions_view(session, repo_id, setup=facts)
        assert offered["setup"]["offer"] == "finish_setup"
        assert offered_steps(root) == offered["setup"]["open"]

        # Every step done: zero left, recorded as completed.
        done = replace(facts, sync_hook=True, background_records=0, provider_none=False)
        view = await load_actions_view(session, repo_id, setup=done)
        assert view["setup"]["open"] == 0 and view["setup"]["completed"] is True
        assert read_setup_state(root)["completed"] is True

        # A row unlocked later appears, but the offer and the lines stay gone.
        facts = with_current_call(await load_setup_facts(session, repo_id, root))
        # Nothing of the running system is connected here, so that rung stays open.
        assert facts.rungs_done == frozenset(range(1, 8)) - {5}
        later = replace(
            facts, sync_hook=True, background_records=0, provider_none=False, claude_code_calls=25
        )
        view = await load_actions_view(session, repo_id, setup=later)
    # Depth rows show in the list but are tuning, not a setup step.
    assert view["setup"]["open"] == 0 and view["setup"]["offer"] is None
    assert "always_load_suggested" in {a["rule"] for a in view["horizons"]["week"]["actions"]}
    assert offered_steps(root) == 0
    assert read_setup_state(root)["completed"] is True


async def test_the_cli_probe_runs_once_and_a_set_provider_clears_the_step(
    indexed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """get_overview and the Setup page load these facts per request: the agent
    CLI is probed once per process, and the provider check stays live."""
    from repowise.core.providers.llm import subscription

    root, factory, repo_id = indexed
    probes: list[str] = []
    plan = subscription.CliAuth("Claude max plan: uses your plan quota", plan_quota=True)

    def _auth(name: str):
        probes.append(name)
        return plan if name == "claude_cli" else None

    monkeypatch.setattr(subscription, "agent_cli_auth", _auth)
    monkeypatch.setattr(
        "repowise.core.providers.llm.resolve.credentialed_providers", lambda _repo: ()
    )
    monkeypatch.delenv("REPOWISE_PROVIDER", raising=False)
    for _ in range(2):
        async with get_session(factory) as session:
            facts = await load_setup_facts(session, repo_id, root, rewrite_hook=False)
        assert facts.free_route == (
            "claude_cli",
            "Claude Code",
            "uses your Claude Code sign-in and plan quota",
        )
    assert probes == ["claude_cli"]

    (root / ".repowise" / "config.yaml").write_text("provider: claude_cli\n", encoding="utf-8")
    async with get_session(factory) as session:
        facts = await load_setup_facts(session, repo_id, root, rewrite_hook=False)
    assert facts.free_route is None
    assert probes == ["claude_cli"]


def test_a_signed_in_agent_cli_is_a_model_for_the_docs_step(monkeypatch, tmp_path) -> None:
    """No key, but Claude Code on a paid plan: the docs row names it, probed once per process."""
    import repowise.core.index_scope as index_scope
    from repowise.core.index_scope import FreeRoute
    from repowise.core.persistence.crud.analysis import setup_facts
    from repowise.core.providers.llm import subscription

    calls: list[bool] = []

    def route(_root, *, cached=False):
        calls.append(cached)
        return FreeRoute(provider="claude_cli", cli_name="Claude Code")

    monkeypatch.setattr(
        index_scope, "load_index_scope", lambda _r: {"content_provenance": "template"}
    )
    monkeypatch.setattr(subscription, "keyed_model_source", lambda _r: None)
    monkeypatch.setattr(subscription, "detect_free_route", route)
    assert setup_facts._model(tmp_path)["model_source"] == (
        "claude_cli",
        "Uses your Claude Code sign-in and plan quota",
        "repowise generate --provider claude_cli",
    )
    assert calls == [True]
    # A key wins, and the CLI is not probed.
    monkeypatch.setattr(
        subscription, "keyed_model_source", lambda _r: ("anthropic", "Uses your Anthropic key")
    )
    assert setup_facts._model(tmp_path)["model_source"][0] == "anthropic"
    assert calls == [True]


@pytest.mark.parametrize("provenance", ["template", "model"])
def test_nothing_set_up_is_the_provider_none_fact_until_a_provider_is_set(
    monkeypatch, tmp_path, provenance
) -> None:
    """No key, local model or signed-in CLI, and no provider: the dead zone, either docs state."""
    import repowise.core.index_scope as index_scope
    from repowise.core.persistence.crud.analysis import setup_facts
    from repowise.core.providers.llm import subscription

    monkeypatch.setattr(
        index_scope, "load_index_scope", lambda _r: {"content_provenance": provenance}
    )
    monkeypatch.setattr(subscription, "keyed_model_source", lambda _r: None)
    monkeypatch.setattr(subscription, "detect_free_route", lambda _r, *, cached=False: None)
    monkeypatch.delenv("REPOWISE_PROVIDER", raising=False)
    (tmp_path / ".repowise").mkdir()
    facts = setup_facts._model(tmp_path)
    assert facts["provider_none"] is True
    assert facts["model_source"] is None and facts.get("free_route") is None

    config = tmp_path / ".repowise" / "config.yaml"
    config.write_text("provider: anthropic\n", encoding="utf-8")
    assert setup_facts._model(tmp_path)["provider_none"] is False


@pytest.mark.parametrize("provenance", ["template", "model"])
def test_configured_provider_without_key_sets_provider_unkeyed_until_key_or_local(
    monkeypatch, tmp_path, provenance
) -> None:
    """When config names a provider with no key, provider_unkeyed names it in both index states."""
    import repowise.core.index_scope as index_scope
    from repowise.core.persistence.crud.analysis import setup_facts
    from repowise.core.providers.llm import resolve, subscription

    monkeypatch.setattr(
        index_scope, "load_index_scope", lambda _r: {"content_provenance": provenance}
    )
    monkeypatch.setattr(subscription, "keyed_model_source", lambda _r: None)
    monkeypatch.setattr(subscription, "detect_free_route", lambda _r, *, cached=False: None)
    monkeypatch.delenv("REPOWISE_PROVIDER", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(resolve, "read_global_config", lambda: {})
    (tmp_path / ".repowise").mkdir()
    config = tmp_path / ".repowise" / "config.yaml"
    config.write_text("provider: anthropic\n", encoding="utf-8")

    # Without a key in env, .repowise/.env, or global config.
    facts = setup_facts._model(tmp_path)
    assert facts["provider_unkeyed"] == "anthropic"
    assert facts["provider_none"] is False
    assert facts["model_source"] is None

    # With a key in environment (or stored / .repowise/.env): provider_ready is True.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    keyed = setup_facts._model(tmp_path)
    assert keyed.get("provider_unkeyed") is None
    assert keyed["provider_none"] is False

    # With a local (keyless) provider: provider_ready is True.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    config.write_text("provider: ollama\n", encoding="utf-8")
    local = setup_facts._model(tmp_path)
    assert local.get("provider_unkeyed") is None
    assert local["provider_none"] is False


def test_the_cached_route_probes_the_clis_once(monkeypatch) -> None:
    from repowise.core.providers.llm import resolve, subscription

    probes: list[str] = []
    monkeypatch.setattr(subscription, "_route_cache", {})
    monkeypatch.setattr(resolve, "credentialed_providers", lambda _p: [])
    monkeypatch.setattr(
        resolve, "resolve_llm", lambda _p, autodetect=False: type("S", (), {"provider": None})()
    )
    monkeypatch.setattr(subscription, "agent_cli_auth", lambda name: probes.append(name))
    assert subscription.detect_free_route(None, cached=True) is None
    first = len(probes)
    assert first and subscription.detect_free_route(None, cached=True) is None
    assert len(probes) == first
    subscription.detect_free_route(None)
    assert len(probes) == 2 * first


async def test_an_error_tracker_production_code_reports_to_is_read_until_an_error_run_is_stored(
    indexed,
) -> None:
    from repowise.core.evidence.runtime_setup import (
        load_runtime_inputs,
        unconnected_error_reporters,
    )
    from repowise.core.persistence.models import EvidenceRun, ExternalSystem, HealthFileMetric

    root, factory, repo_id = indexed
    declared = (
        ("sentry-sdk", "pypi", "requirements.txt", False),
        # A Java service's pom.xml is a build file, yet its folder holds production code.
        ("io.sentry:sentry-spring-boot-starter", "maven", "svc/pom.xml", False),
        ("go.opentelemetry.io/otel/sdk", "go", "svc/go.mod", False),
        # A C++ app's find_package(sentry), and the same in a test project's CMakeLists.
        ("sentry", "cmake", "native/CMakeLists.txt", False),
        ("sentry", "cmake", "tests/native/CMakeLists.txt", False),
        # A dev dependency, a test requirements file, an API-only package, and folders
        # holding no production file (a test fixture, an example): none reports from
        # production.
        ("@sentry/react", "npm", "web/package.json", True),
        ("sentry-sdk", "pypi", "requirements-test.txt", False),
        ("@opentelemetry/api", "npm", "web/package.json", False),
        ("opentelemetry-sdk", "pypi", "tests/fixtures/app/requirements.txt", False),
        ("io.sentry:sentry", "maven", "examples/demo/pom.xml", False),
    )
    files = (
        ("app/main.py", "production"),
        ("svc/src/main/java/App.java", "production"),
        ("native/src/main.cpp", "production"),
        ("tests/native/crash_test.cpp", "test"),
        ("web/src/index.ts", "production"),
        ("tests/fixtures/app/main.py", "test"),
        ("examples/demo/src/Demo.java", "docs_example"),
    )
    async with get_session(factory) as session:
        session.add_all(
            ExternalSystem(repository_id=repo_id, name=name, ecosystem=eco, declared_in=path,
                           is_dev_dep=dev)
            for name, eco, path, dev in declared
        )  # fmt: skip
        session.add_all(
            HealthFileMetric(repository_id=repo_id, file_path=path, code_origin=origin)
            for path, origin in files
        )
        await session.flush()
        facts = await load_setup_facts(session, repo_id, root, rewrite_hook=False)
        inputs = await unconnected_error_reporters(session, repo_id)
        # The shared loader leaves it to `evidence setup`'s own read.
        assert (await load_runtime_inputs(session, repo_id)).error_reporters == ()
        session.add(
            EvidenceRun(id="e", repository_id=repo_id, run_key="e", kind="error_event",
                        format="repowise-evidence-v1", source="cli", workload_name="api",
                        workload_class="production")
        )  # fmt: skip
        await session.flush()
        stored = await load_setup_facts(session, repo_id, root, rewrite_hook=False)
        stored_inputs = await unconnected_error_reporters(session, repo_id)

    reporters = (
        ("opentelemetry", "svc/go.mod"),
        ("sentry", "native/CMakeLists.txt"),
        ("sentry", "requirements.txt"),
        ("sentry", "svc/pom.xml"),
    )
    assert inputs == reporters and stored_inputs == ()
    # The setup step reads the same production dependencies as catalog signals.
    assert set(facts.plugin_signals) >= {"sentry", "opentelemetry"}
    assert facts.plugin_signals["sentry"].detector == "error_reporter:sentry"
    assert facts.errors_stored is False and stored.errors_stored is True
    assert "sentry" in {r.entry.id for r in facts.plugins}
    assert "plugins" not in facts.unavailable


async def test_a_token_saved_only_in_the_repo_env_yields_the_sync_row(indexed, monkeypatch) -> None:
    """Setup facts read plugin settings as the CLI does, ``.repowise/.env`` included."""
    from repowise.core import repo_env
    from repowise.core.settings.areas.plugins import FORGE_TOKEN

    root, factory, repo_id = indexed
    var = FORGE_TOKEN.env.name
    monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(repo_env, "_set_by_dotenv", {})
    (root / ".repowise" / ".env").write_text(var + "=tok\n", encoding="utf-8")
    monkeypatch.setattr(
        "repowise.core.issues.forge.ForgeIssues.not_applicable", lambda self, root: None
    )
    async with get_session(factory) as session:
        facts = await load_setup_facts(session, repo_id, root, rewrite_hook=False)
    assert "forge" in facts.unsynced_sources
    (forge,) = [r for r in facts.plugins if r.entry.id == "forge"]
    assert forge.state == "not_synced"


def test_ready_providers_are_the_setup_steps_sources_not_every_keyless_provider(
    monkeypatch,
) -> None:
    """Installed agent CLIs and Ollama build without a key, but none of them is ready
    until signed in on a plan (or a key or local model is set): the Setup page's
    "ready on this machine" agrees with `repowise next`."""
    from repowise.core.index_scope import FreeRoute
    from repowise.core.providers.llm import resolve, subscription

    monkeypatch.setattr(resolve, "credentialed_providers", lambda _p: ["claude_cli", "mock"])
    monkeypatch.setattr(subscription, "detect_free_route", lambda _r, *, cached=False: None)
    assert subscription.ready_model_providers(None) == []

    plan = FreeRoute(provider="claude_cli", cli_name="Claude Code")
    monkeypatch.setattr(subscription, "detect_free_route", lambda _r, *, cached=False: plan)
    assert subscription.ready_model_providers(None) == ["claude_cli"]

    monkeypatch.setattr(resolve, "credentialed_providers", lambda _p: ["anthropic", "ollama"])
    assert subscription.ready_model_providers(None) == ["anthropic", "ollama"]
    assert subscription.keyed_model_source(None) == ("anthropic", "Uses your Anthropic key")


def test_the_first_call_is_timed_before_the_ledger_records_it() -> None:
    from repowise.core.analysis.actions.setup import SetupFacts, agent_fact

    first = with_current_call(SetupFacts(root=".", agent_calls=0))
    assert first.agent_calls == 1 and first.first_call_at
    assert agent_fact(first)["state"] == "called" and agent_fact(first)["first_call_at"]

    ledger = with_current_call(SetupFacts(root=".", agent_calls=4, first_call_at="2026-12-01Z"))
    assert ledger.first_call_at == "2026-12-01Z"
