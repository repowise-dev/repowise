"""generate persists the provider it wrote with into config.yaml (#4280)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.cli.commands.generate_cmd.command import _write_state
from repowise.cli.commands.update_cmd.config_changes import classify_config_changes
from repowise.cli.helpers import (
    config_fingerprint,
    load_config,
    load_state,
    save_config_partial,
    save_state,
)
from repowise.cli.ui.mode_names import BUILT_FROM_CODE, mode_label
from repowise.core.index_scope import resolve_index_scope
from repowise.core.repo_config import config_dependency_fingerprints


def test_write_state_persists_provider_when_all_pages_written(tmp_path):
    """When all concept pages are written, provider/model should be persisted to config.yaml."""
    repowise_dir = tmp_path / ".repowise"
    repowise_dir.mkdir()

    state = {"docs_mode": "deterministic"}
    outcome = SimpleNamespace(
        total_pages=5, remaining_template_pages=0, has_model_page=True, generated_pages=[]
    )
    provider = SimpleNamespace(provider_name="anthropic", model_name="claude-3-5-sonnet")

    _write_state(tmp_path, state, provider, outcome)

    cfg = load_config(tmp_path)
    assert cfg.get("provider") == "anthropic"
    assert cfg.get("model") == "claude-3-5-sonnet"
    assert state.get("docs_mode") == "llm"
    assert state.get("config_fingerprint") == config_fingerprint(tmp_path)


def _page(page_id: str, **metadata) -> SimpleNamespace:
    return SimpleNamespace(page_id=page_id, metadata=metadata)


def test_write_state_persists_provider_when_a_partial_run_wrote_pages(tmp_path):
    """Pages left unwritten no longer keep the provider out of config.yaml: the
    MCP server reads it there, so the prose this run wrote gets answers too."""
    (tmp_path / ".repowise").mkdir()
    state = {"docs_mode": "deterministic"}
    outcome = SimpleNamespace(
        total_pages=5,
        remaining_template_pages=2,
        has_model_page=True,
        generated_pages=[_page("module_page:a"), _page("module_page:b", stub_fallback_error="x")],
    )
    provider = SimpleNamespace(provider_name="claude_cli", model_name="claude_cli/claude-haiku")

    _write_state(tmp_path, state, provider, outcome)

    assert load_config(tmp_path).get("provider") == "claude_cli"
    # A mixed wiki is not claimed to be model-written.
    assert state.get("docs_mode") == "deterministic"
    assert state.get("config_fingerprint") == config_fingerprint(tmp_path)


def test_write_state_does_not_persist_provider_when_no_page_was_written(tmp_path):
    repowise_dir = tmp_path / ".repowise"
    repowise_dir.mkdir()

    state = {"docs_mode": "deterministic"}
    outcome = SimpleNamespace(
        total_pages=5,
        remaining_template_pages=2,
        has_model_page=True,
        generated_pages=[
            _page("module_page:a", stub_fallback_error="not signed in"),
            _page("module_page:b", reused_from_prior_run=True),
        ],
    )
    provider = SimpleNamespace(provider_name="anthropic", model_name="claude-3-5-sonnet")

    _write_state(tmp_path, state, provider, outcome)

    cfg = load_config(tmp_path)
    assert not cfg.get("provider")


def test_write_state_does_not_overwrite_existing_provider(tmp_path):
    repowise_dir = tmp_path / ".repowise"
    repowise_dir.mkdir()
    save_config_partial(tmp_path, provider="openai", model="gpt-4o")

    state = {"docs_mode": "deterministic"}
    outcome = SimpleNamespace(
        total_pages=5, remaining_template_pages=0, has_model_page=True, generated_pages=[]
    )
    provider = SimpleNamespace(provider_name="anthropic", model_name="claude-3-5-sonnet")

    _write_state(tmp_path, state, provider, outcome)

    cfg = load_config(tmp_path)
    assert cfg.get("provider") == "openai"
    assert cfg.get("model") == "gpt-4o"


def _all_failed(**overrides) -> SimpleNamespace:
    fields = {
        "total_pages": 5,
        "remaining_template_pages": 2,
        "has_model_page": False,
        "generated_pages": [_page("module_page:a", stub_fallback_error="401")],
    }
    return SimpleNamespace(**{**fields, **overrides})


def test_a_run_whose_pages_all_failed_claims_no_model(tmp_path):
    (tmp_path / ".repowise").mkdir()
    provider = SimpleNamespace(provider_name="openai", model_name="m")
    # What an earlier failed run left behind.
    state = {
        "docs_mode": "deterministic",
        "last_sync_commit": "old",
        "provider": "openai",
        "model": "m",
        "index_scope": {"content_provenance": "mixed", "provider": {"name": "openai"}},
    }

    _write_state(tmp_path, state, provider, _all_failed())

    saved = load_state(tmp_path)
    scope = resolve_index_scope(saved)
    assert mode_label(scope) == BUILT_FROM_CODE
    assert "provider" not in saved and "model" not in saved
    assert scope["provider"]["name"] is None
    assert saved["last_sync_commit"] == "old"


def test_a_failed_run_keeps_the_model_that_wrote_the_earlier_pages(tmp_path):
    (tmp_path / ".repowise").mkdir()
    provider = SimpleNamespace(provider_name="openai", model_name="m")
    state = {
        "docs_mode": "deterministic",
        "provider": "anthropic",
        "model": "claude",
        "index_scope": {
            "content_provenance": "mixed",
            "provider": {"name": "anthropic", "model": "claude"},
        },
    }

    _write_state(tmp_path, state, provider, _all_failed(has_model_page=True))

    assert mode_label(resolve_index_scope(load_state(tmp_path))) == "Written by claude"


_WRITER = SimpleNamespace(provider_name="openai", model_name="m")


def _indexed(root, **config) -> dict:
    """A code-built repo as `init --no-prose` leaves it: every setting stamped."""
    (root / ".repowise").mkdir()
    save_config_partial(root, embedder="mock", **config)
    state = {
        "docs_mode": "deterministic",
        "config_fingerprint": config_fingerprint(root),
        "config_dependency_fingerprints": config_dependency_fingerprints(root),
    }
    save_state(root, state)
    return state


def _written() -> SimpleNamespace:
    return SimpleNamespace(
        total_pages=5, remaining_template_pages=0, has_model_page=True, generated_pages=[]
    )


def _owed(root) -> bool:
    return classify_config_changes(root, load_state(root), load_config(root)).generation_changed


@pytest.mark.parametrize("prompted", [False, True])
def test_the_provider_generate_records_owes_the_next_update_nothing(tmp_path, prompted):
    state = _indexed(tmp_path)
    before = (config_fingerprint(tmp_path), config_dependency_fingerprints(tmp_path))
    if prompted:  # the provider prompt saves its answer before a page is written
        save_config_partial(tmp_path, provider="openai", model="m")

    _write_state(tmp_path, state, _WRITER, _written(), config_before=before)

    saved = load_state(tmp_path)
    assert saved["config_dependency_fingerprints"] == config_dependency_fingerprints(tmp_path)
    assert not _owed(tmp_path)


def test_a_setting_edited_before_generate_is_still_owed(tmp_path):
    state = _indexed(tmp_path)
    save_config_partial(tmp_path, exclude_patterns=["vendor/"])

    _write_state(tmp_path, state, _WRITER, _written())

    changes = classify_config_changes(tmp_path, load_state(tmp_path), load_config(tmp_path))
    assert changes.traversal_changed


@pytest.mark.parametrize(
    ("recorded", "vectors", "extra", "owed"),
    [
        ({"provider": "openai", "model": "m"}, "unavailable", {}, False),
        ({"provider": "openai", "model": "m", "embedder": "openai"}, "available", {}, False),
        # The vectors are still the mock's, so the switch is work for an update.
        ({"provider": "openai", "model": "m", "embedder": "openai"}, "unavailable", {}, True),
        (
            {
                "provider": "openai",
                "model": "m",
                "embedder": "openai",
                "embedding_model": "text-embedding-3-large",
            },
            "available",
            {},
            True,
        ),
        # Another model than the one that wrote the pages, and another setting.
        ({"provider": "openai", "model": "other"}, "available", {}, True),
        ({"provider": "openai", "model": "m"}, "available", {"language": "fr"}, True),
    ],
)
def test_an_index_with_an_unstamped_provider_resends_only_what_changed(
    tmp_path, recorded, vectors, extra, owed
):
    state = _indexed(tmp_path)
    save_config_partial(tmp_path, **recorded, **extra)
    state |= {
        "docs_mode": "llm",
        "provider": "openai",
        "model": "m",
        "config_fingerprint": config_fingerprint(tmp_path),
        "index_scope": {
            "provider": {"embedder": recorded.get("embedder", "mock")},
            "search": {"semantic": vectors},
        },
    }
    save_state(tmp_path, state)

    assert _owed(tmp_path) is owed


@pytest.mark.parametrize(("writer", "owed"), [("m", False), ("other", True)])
def test_removing_the_provider_that_wrote_the_pages_resends_none(tmp_path, writer, owed):
    _indexed(tmp_path)
    save_config_partial(tmp_path, provider="openai", model="m")
    state = load_state(tmp_path) | {
        "docs_mode": "llm",
        "provider": "openai",
        "model": writer,
        "config_fingerprint": config_fingerprint(tmp_path),
        "config_dependency_fingerprints": config_dependency_fingerprints(tmp_path),
    }
    save_state(tmp_path, state)

    (tmp_path / ".repowise" / "config.yaml").write_text("embedder: mock\n", encoding="utf-8")

    assert _owed(tmp_path) is owed
