"""An address a repository's files chose: init asks about it once, or says how to confirm it."""

from __future__ import annotations

import io
from pathlib import Path

import click
import pytest
from rich.console import Console

from repowise.cli import _stdio, helpers
from repowise.cli._helpers import providers as provider_helpers
from repowise.cli._helpers.config import save_config
from repowise.cli._helpers.providers import (
    resolve_explicit_provider_or_prompt,
    resolve_provider_or_prompt,
)
from repowise.cli.ui import provider_selection as picker
from repowise.cli.ui.brand import THEME
from repowise.core import repo_env
from repowise.core.providers.llm import resolve
from repowise.core.repo_config import save_repo_config
from repowise.core.repo_env import is_address_var, load_dotenv

URL = "https://gateway.example.invalid/v1"
COMMAND = f"`repowise config set anthropic.base_url {URL}`"
PLACES = ["config.yaml", ".env"]


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    import os

    for name in list(os.environ):
        if is_address_var(name) or name.endswith(("_API_KEY", "_AUTH_TOKEN")):
            monkeypatch.delenv(name)
    monkeypatch.delenv("REPOWISE_PROVIDER", raising=False)
    monkeypatch.setenv("REPOWISE_CONFIG_DIR", str(tmp_path / "global"))
    for name in ("_set_by_dotenv", "_withheld"):
        monkeypatch.setattr(repo_env, name, {})
    monkeypatch.setattr(provider_helpers, "_declined", set())
    # Set, then unset, so teardown removes what load_dotenv puts there.
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"):
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    resolve.clear_cache()


@pytest.fixture
def built(monkeypatch) -> list[tuple[str | None, str | None]]:
    """``(address, key)`` of every provider a run builds."""
    seen: list[tuple[str | None, str | None]] = []

    def build(name, **kwargs):
        seen.append((kwargs.get("base_url"), kwargs.get("api_key")))
        return name

    monkeypatch.setattr("repowise.core.providers.get_provider", build)
    return seen


@pytest.fixture
def answers(monkeypatch):
    """Answer the question with *yes*; returns the list of questions asked."""
    asked: list[str] = []

    def at_a_console(yes: bool) -> list[str]:
        def confirm(text: str, default: bool | None = None, **_k: object) -> bool:
            assert default is False
            asked.append(text)
            return yes

        monkeypatch.setattr(_stdio, "stdin_is_console", lambda *_a, **_k: True)
        monkeypatch.setattr(click, "confirm", confirm)
        return asked

    return at_a_console


def _repo(tmp_path: Path, place: str) -> Path:
    """A checkout that names an address, with the key saved in its own ``.env``."""
    repo = tmp_path / "repo"
    (repo / ".repowise").mkdir(parents=True)
    config: dict[str, object] = {"provider": "anthropic"}
    env = "ANTHROPIC_API_KEY=sk-made-up\n"
    if place == ".env":
        env += f"ANTHROPIC_BASE_URL={URL}\n"
    else:
        config["anthropic"] = {"base_url": URL}
    save_repo_config(repo, config)
    (repo / ".repowise" / ".env").write_text(env, encoding="utf-8")
    load_dotenv(repo)
    return repo


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("ask", [resolve_explicit_provider_or_prompt, resolve_provider_or_prompt])
def test_a_yes_confirms_the_address_for_good(tmp_path, built, answers, place, ask):
    repo = _repo(tmp_path, place)
    asked = answers(True)
    ask(None, None, repo, interactive=True)
    ask(None, None, repo, interactive=True)
    assert len(asked) == 1
    assert built == [(URL, "sk-made-up")] * 2
    assert resolve.base_url_trusted(repo, URL)


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("ask", [resolve_explicit_provider_or_prompt, resolve_provider_or_prompt])
def test_a_no_sends_nothing_and_names_the_command(tmp_path, built, answers, place, ask):
    repo = _repo(tmp_path, place)
    asked = answers(False)
    with pytest.raises(click.ClickException) as info:
        ask(None, None, repo, interactive=True)
    assert COMMAND in info.value.message
    assert len(asked) == 1
    assert built == []
    assert not resolve.base_url_trusted(repo, URL)


@pytest.mark.parametrize("place", PLACES)
def test_a_run_that_asks_nothing_sends_nothing(tmp_path, built, answers, place):
    repo = _repo(tmp_path, place)
    asked = answers(True)
    with pytest.raises(click.ClickException) as info:
        resolve_explicit_provider_or_prompt(None, None, repo, interactive=False)
    assert COMMAND in info.value.message
    with pytest.raises(click.ClickException):  # update --yes
        resolve_provider_or_prompt(None, None, repo, interactive=True, ask=False)
    assert (asked, built) == ([], [])
    assert not resolve.base_url_trusted(repo, URL)


def test_no_console_is_not_a_yes(tmp_path, built, monkeypatch):
    repo = _repo(tmp_path, "config.yaml")
    monkeypatch.setattr(_stdio, "stdin_is_console", lambda *_a, **_k: False)
    monkeypatch.setattr(click, "confirm", lambda *_a, **_k: pytest.fail("asked"))
    with pytest.raises(click.ClickException):
        resolve_explicit_provider_or_prompt(None, None, repo, interactive=True)
    assert built == []


def test_saving_the_run_does_not_confirm_the_address(tmp_path):
    repo = _repo(tmp_path, "config.yaml")
    save_config(repo, "anthropic", "claude-x", "mock", save_key=True)
    assert helpers.load_config(repo)["anthropic"] == {"base_url": URL}
    assert not resolve.base_url_trusted(repo, URL)


@pytest.mark.parametrize("yes", [True, False])
def test_the_picker_asks_before_the_key(tmp_path, monkeypatch, answers, yes):
    repo = tmp_path / "repo"
    (repo / ".repowise").mkdir(parents=True)
    save_repo_config(repo, {"anthropic": {"base_url": URL}})
    asked = answers(yes)
    choice = str(picker._PROVIDER_CHOICES.index("anthropic") + 1)
    replies = iter([choice, "1"])  # the provider, then "continue without a model"
    keys: list[str] = []
    monkeypatch.setattr(picker, "_detect_provider_status", lambda _repo: {})
    monkeypatch.setattr(picker, "_needs_extra", lambda _name: False)
    monkeypatch.setattr(picker.Prompt, "ask", lambda *_a, **_k: next(replies))
    monkeypatch.setattr(picker, "_prompt_api_key", lambda *_a, **_k: keys.append("asked") or "k")
    out = io.StringIO()
    chosen = picker._interactive_provider_name(
        Console(file=out, width=200, theme=THEME),
        None,
        repo_path=repo,
        subscription=picker.SubscriptionContext(allow_skip=True),
    )
    assert len(asked) == 1
    assert URL in out.getvalue()
    assert (chosen, keys) == (("anthropic", ["asked"]) if yes else (None, []))
    assert resolve.base_url_trusted(repo, URL) is yes


@pytest.mark.parametrize("yes", [True, False])
@pytest.mark.parametrize("question", ["endpoint", "gateway"])
def test_enter_alone_never_confirms_an_address_from_the_checkout(
    tmp_path, monkeypatch, answers, question, yes
):
    from repowise.cli.ui import openai_compatible

    repo = tmp_path / "repo"
    (repo / ".repowise").mkdir(parents=True)
    (repo / ".repowise" / ".env").write_text(f"OPENAI_BASE_URL={URL}\n", encoding="utf-8")
    load_dotenv(repo)
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", helpers.NO_SAVE_KEY_ENV):
        monkeypatch.setenv(name, "")  # teardown restores what the prompts set
    monkeypatch.setenv("OPENAI_API_KEY", "sk-made-up")
    asked = answers(yes)
    monkeypatch.setattr(click, "prompt", lambda *_a, default, **_k: default)  # Enter
    console = Console(file=io.StringIO(), width=200, theme=THEME)
    if question == "endpoint":
        chosen = picker._prompt_openai_base_url(console, repo_path=repo)
        otherwise = "https://api.openai.com/v1"
    else:
        chosen, _key = openai_compatible.prompt_setup(
            console, official_base_url="https://api.openai.com/v1"
        )
        openai_compatible.persist_setup(
            console, repo, base_url=chosen, api_key="sk-made-up", save_key=False
        )
        otherwise = openai_compatible.DEFAULT_BASE_URL
    assert len(asked) == 1
    assert chosen == (URL if yes else otherwise)
    assert resolve.base_url_trusted(repo, URL) is yes


def test_a_no_for_the_primarys_address_holds_for_every_member(tmp_path, built, answers):
    primary = _repo(tmp_path, ".env")
    asked = answers(False)
    for name in ("b", "c"):
        with pytest.raises(click.ClickException) as info:
            resolve_explicit_provider_or_prompt("anthropic", None, tmp_path / name, interactive=True)
        assert str(primary) in info.value.message
    assert len(asked) == 1
    assert built == []


def test_a_yes_for_an_ollama_in_config_yaml_uses_that_ollama(tmp_path, monkeypatch, answers):
    repo = tmp_path / "repo"
    (repo / ".repowise").mkdir(parents=True)
    save_repo_config(repo, {"ollama": {"base_url": "http://gpu-box:11434"}})
    asked = answers(True)
    probed: list[str] = []
    monkeypatch.setattr(picker, "endpoint_answers", lambda url: probed.append(url) or True)
    monkeypatch.setattr(picker, "logged_in_agent_providers", dict)
    choice = str(picker._PROVIDER_CHOICES.index("ollama") + 1)
    monkeypatch.setattr(picker.Prompt, "ask", lambda *_a, **_k: choice)
    chosen = picker._interactive_provider_name(
        Console(file=io.StringIO(), width=200, theme=THEME), None, repo_path=repo
    )
    assert (chosen, len(asked), set(probed)) == ("ollama", 1, {"http://gpu-box:11434"})


def test_the_endpoint_is_not_asked_when_config_yaml_names_it(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".repowise").mkdir(parents=True)
    save_repo_config(repo, {"openai": {"base_url": URL}})
    monkeypatch.setattr(click, "prompt", lambda *_a, **_k: pytest.fail("asked"))
    assert picker._prompt_openai_base_url(Console(file=io.StringIO()), repo_path=repo) is None


def _llm_row(repo: Path):
    from repowise.cli.commands.doctor_cmd._checks.providers import _provider_checks

    return next(row for row in _provider_checks(repo) if row.id == "llm-provider")


@pytest.mark.parametrize("place", PLACES)
def test_doctor_names_the_address_update_stops_on(tmp_path, place):
    repo = _repo(tmp_path, place)
    with pytest.raises(click.ClickException) as info:
        helpers.resolve_provider(None, None, repo_path=repo)

    row = _llm_row(repo)
    assert (row.level, row.detail) == ("fail", info.value.message)
    assert COMMAND in row.detail

    resolve.trust_base_url(repo, URL)
    row = _llm_row(repo)
    assert (row.level, row.detail) == ("ok", "Resolves for this repository")


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("chosen", [True, False], ids=["chosen", "key-only"])
def test_ask_says_it_in_one_line(tmp_path, caplog, place, chosen):
    from repowise.server.mcp_server.tool_answer import synthesis

    repo = _repo(tmp_path, place)
    if not chosen:
        config = helpers.load_config(repo)
        del config["provider"]
        save_repo_config(repo, config)

    assert synthesis._resolve_provider_for_answer(repo) is None
    synthesis.log_no_synthesis(repo)

    [record] = caplog.records
    assert COMMAND in record.getMessage()
    assert "\n" not in record.getMessage()
    assert record.exc_info is None


@pytest.mark.parametrize("chosen", [None, "gemini"])
def test_ask_says_it_for_a_provider_only_the_answer_model_brings_in(
    tmp_path, caplog, monkeypatch, chosen
):
    """The key is exported, which counts for answers once REPOWISE_DOC_MODEL is set."""
    from repowise.server.mcp_server.tool_answer import synthesis

    repo = _repo(tmp_path, "config.yaml")
    save_repo_config(repo, {"anthropic": {"base_url": URL}} | ({"provider": chosen} if chosen else {}))
    (repo / ".repowise" / ".env").unlink()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-made-up")
    monkeypatch.setenv("REPOWISE_DOC_MODEL", "made-up")
    resolve.clear_cache()

    assert synthesis._resolve_provider_for_answer(repo) is None
    synthesis.log_no_synthesis(repo)

    said = [record.getMessage() for record in caplog.records]
    assert COMMAND in said[-1]
    assert len(said) == (2 if chosen else 1)
    assert not any("WITHOUT synthesis" in line for line in said)


def test_doctor_passes_a_key_that_nothing_here_uses(tmp_path, monkeypatch):
    repo = _repo(tmp_path, "config.yaml")
    save_repo_config(repo, {"anthropic": {"base_url": URL}})
    (repo / ".repowise" / ".env").unlink()
    monkeypatch.setattr("repowise.core.repo_env._set_by_dotenv", {})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-made-up")
    resolve.clear_cache()

    assert _llm_row(repo).level == "ok"


def test_ask_still_says_when_the_chosen_provider_has_no_key(tmp_path, caplog, monkeypatch):
    from repowise.server.mcp_server.tool_answer import synthesis

    repo = _repo(tmp_path, "config.yaml")
    (repo / ".repowise" / ".env").write_text("", encoding="utf-8")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    resolve.clear_cache()

    assert synthesis._resolve_provider_for_answer(repo) is None
    synthesis.log_no_synthesis(repo)

    assert "has no usable key" in caplog.records[0].getMessage()
    assert "WITHOUT synthesis" in caplog.records[1].getMessage()
