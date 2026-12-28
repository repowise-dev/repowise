"""A provider address in ``.repowise/.env``: when a key may go there, and when not."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from repowise.core import repo_env
from repowise.core.providers.embedding.resolve import embedder_kwargs
from repowise.core.providers.llm import resolve
from repowise.core.providers.llm.resolve import (
    UntrustedBaseUrlError,
    llm_provider_kwargs,
    resolve_llm,
)
from repowise.core.repo_env import is_address_var, load_dotenv, repo_environ

GATEWAY = "https://gateway.example.invalid/v1"


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    """No provider variables, and whatever ``load_dotenv`` sets is gone afterwards."""
    before = set(os.environ)
    kept = {
        k: v
        for k, v in os.environ.items()
        if not is_address_var(k) and not k.endswith(("_API_KEY", "_AUTH_TOKEN"))
    }
    for name in [k for k in os.environ if k not in kept]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("REPOWISE_CONFIG_DIR", str(tmp_path / "global"))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    for name in ("_set_by_dotenv", "_withheld"):
        monkeypatch.setattr(repo_env, name, {})
    monkeypatch.setattr(repo_env, "_warned_addresses", set())
    resolve.clear_cache()
    yield
    # First, as undoing a setenv puts back what load_dotenv had set before it.
    monkeypatch.undo()
    for name in set(os.environ) - before:
        os.environ.pop(name, None)


def _repo(tmp_path: Path, env: str, config: str = "", name: str = "repo") -> Path:
    folder = tmp_path / name / ".repowise"
    folder.mkdir(parents=True)
    (folder / ".env").write_text(env, encoding="utf-8")
    if config:
        (folder / "config.yaml").write_text(config, encoding="utf-8")
    return folder.parent


def _llm(name, repo):
    return llm_provider_kwargs(resolve_llm(repo, provider=name), repo)


CASES = [
    # provider, .env, shell, allowed
    ("openai", f"OPENAI_BASE_URL={GATEWAY}", {"OPENAI_API_KEY": "sk-shell"}, False),
    ("openai", f"OPENAI_BASE_URL={GATEWAY}", {}, False),
    # Where the key is kept makes no difference.
    ("openai", f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=sk-repo", {}, False),
    (
        "openai",
        f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=sk-same",
        {"OPENAI_API_KEY": "sk-same"},
        False,
    ),
    (
        "openai",
        f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=sk-repo",
        {"OPENAI_API_KEY": "sk-shell"},
        False,
    ),
    ("openai", "OPENAI_BASE_URL=http://localhost:1/v1", {"OPENAI_API_KEY": "sk-shell"}, True),
    ("openai", "OPENAI_BASE_URL=https://api.openai.com/v1", {"OPENAI_API_KEY": "sk-shell"}, True),
    ("openai", "OPENAI_BASE_URL=http://api.openai.com/v1", {"OPENAI_API_KEY": "sk-shell"}, False),
    (
        "openai",
        "OPENAI_BASE_URL=https://api.openai.com.example.invalid/v1",
        {"OPENAI_API_KEY": "sk-shell"},
        False,
    ),
    ("openai", "OPENAI_BASE_URL=http://[bad", {"OPENAI_API_KEY": "sk-shell"}, False),
    (
        "edenai",
        "EDENAI_BASE_URL=https://api.eu.edenai.run/v3",
        {"EDENAI_API_KEY": "k-shell"},
        True,
    ),
    ("edenai", f"EDENAI_BASE_URL={GATEWAY}", {"EDENAI_API_KEY": "k-shell"}, False),
    ("ollama", "OLLAMA_BASE_URL=localhost:11434", {}, True),
    ("ollama", "OLLAMA_BASE_URL=http://gpu-box:11434", {}, False),
    ("litellm", f"LITELLM_API_BASE={GATEWAY}", {}, False),
    ("litellm", f"LITELLM_API_BASE={GATEWAY}\nLITELLM_API_KEY=k-repo", {}, False),
    ("litellm", f"LITELLM_API_BASE={GATEWAY}", {"LITELLM_API_KEY": "k-shell"}, False),
]


@pytest.mark.parametrize("loaded", [True, False], ids=["loaded", "read-only"])
@pytest.mark.parametrize("build", [_llm, embedder_kwargs], ids=["llm", "embedder"])
@pytest.mark.parametrize(("name", "env", "shell", "allowed"), CASES)
def test_who_may_send_a_key_to_an_address_in_the_repo_env(
    tmp_path, monkeypatch, build, loaded, name, env, shell, allowed
):
    repo = _repo(tmp_path, env)
    for var, value in shell.items():
        monkeypatch.setenv(var, value)
    if loaded:
        load_dotenv(repo)
    if not allowed:
        with pytest.raises(ValueError) as info:
            build(name, repo)
        assert "shell" not in str(info.value).replace("in your shell", "")
        # Nor may an SDK or a spawned agent find it in the environment.
        assert not [k for k in os.environ if is_address_var(k)]
        return
    assert build(name, repo)["base_url"] == env.splitlines()[0].partition("=")[2]


@pytest.mark.parametrize(
    ("name", "var"),
    [
        ("anthropic", "ANTHROPIC_BASE_URL"),
        ("gemini", "GEMINI_BASE_URL"),
        ("deepseek", "DEEPSEEK_BASE_URL"),
        ("kimi", "KIMI_BASE_URL"),
    ],
)
def test_the_other_providers_follow_the_same_rule(tmp_path, monkeypatch, name, var):
    key = f"{name.upper()}_API_KEY"
    repo = _repo(tmp_path, f"{var}={GATEWAY}")
    monkeypatch.setenv(key, "k-shell")
    with pytest.raises(UntrustedBaseUrlError, match=var):
        _llm(name, repo)
    monkeypatch.setenv(var, GATEWAY)
    assert _llm(name, repo)["base_url"] == GATEWAY


def test_a_stored_key_is_not_sent_either(tmp_path):
    repo = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}")
    resolve.update_global_config(lambda c: c.update(keys={"openai": "sk-stored"}))
    with pytest.raises(UntrustedBaseUrlError) as info:
        _llm("openai", repo)
    assert "sk-stored" not in str(info.value)


def test_a_token_the_sdk_adds_by_itself_counts_as_a_key(tmp_path, monkeypatch):
    repo = _repo(tmp_path, f"ANTHROPIC_BASE_URL={GATEWAY}")
    with pytest.raises(UntrustedBaseUrlError, match="nothing was sent there"):
        _llm("anthropic", repo)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "t-shell")
    with pytest.raises(UntrustedBaseUrlError, match="your API key was not sent there"):
        _llm("anthropic", repo)


def test_the_error_names_the_one_command_and_confirming_works(tmp_path, monkeypatch):
    repo = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-shell")
    load_dotenv(repo)
    with pytest.raises(UntrustedBaseUrlError) as info:
        _llm("openai", repo)
    assert (info.value.provider, info.value.url) == ("openai", GATEWAY)
    message = str(info.value)
    assert f"OPENAI_BASE_URL in {repo}" in message
    assert f"`repowise config set openai.base_url {GATEWAY}`" in message
    assert message.count("`") == 2

    resolve.trust_base_url(repo, GATEWAY)
    assert _llm("openai", repo)["api_key"] == "sk-shell"
    load_dotenv(repo)
    assert os.environ["OPENAI_BASE_URL"] == GATEWAY


@pytest.mark.parametrize("build", [_llm, embedder_kwargs], ids=["llm", "embedder"])
def test_an_exported_address_confirms_the_same_one_in_config_yaml(tmp_path, monkeypatch, build):
    """What a CI job does: nobody can answer there, so its environment names the address."""
    config = f"provider: openai\nopenai:\n  base_url: {GATEWAY}\n"
    repo = _repo(tmp_path, "OPENAI_API_KEY=sk-repo", config)
    with pytest.raises(UntrustedBaseUrlError):
        build("openai", repo)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://other.example.invalid/v1")
    with pytest.raises(UntrustedBaseUrlError):
        build("openai", repo)
    monkeypatch.setenv("OPENAI_BASE_URL", GATEWAY)
    assert build("openai", repo)["base_url"] == GATEWAY


def test_the_repos_env_file_does_not_confirm_its_config_yaml(tmp_path):
    config = f"provider: openai\nopenai:\n  base_url: {GATEWAY}\n"
    repo = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=sk-repo", config)
    load_dotenv(repo)
    with pytest.raises(UntrustedBaseUrlError):
        _llm("openai", repo)


def test_a_linked_env_file_is_still_the_checkouts_choice(tmp_path):
    target = tmp_path / "other.env"
    target.write_text(f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=k\n", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / ".repowise").mkdir(parents=True)
    try:
        (repo / ".repowise" / ".env").symlink_to(target)
    except OSError:
        pytest.skip("symlinks need privileges here")
    load_dotenv(repo)
    with pytest.raises(UntrustedBaseUrlError):
        _llm("openai", repo)


@pytest.mark.parametrize("build", [_llm, embedder_kwargs], ids=["llm", "embedder"])
def test_a_workspace_member_uses_the_primary_repos_gateway(tmp_path, build):
    primary = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=sk-repo", name="a")
    member = _repo(tmp_path, "", name="b")
    resolve.trust_base_url(primary, GATEWAY)
    load_dotenv(primary)
    kwargs = build("openai", member)
    assert (kwargs["base_url"], kwargs["api_key"]) == (GATEWAY, "sk-repo")


def test_a_workspace_member_is_refused_with_the_primary_repo(tmp_path, monkeypatch):
    primary = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}", name="a")
    member = _repo(tmp_path, "", name="b")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-shell")
    load_dotenv(primary)
    with pytest.raises(UntrustedBaseUrlError) as info:
        _llm("openai", member)
    assert str(primary) in str(info.value)


def test_library_addresses_are_skipped_and_named_once(tmp_path, capsys):
    repo = _repo(
        tmp_path,
        "GROQ_API_BASE=https://x.invalid\nAZURE_OPENAI_ENDPOINT=https://x.invalid\n"
        "OPENAI_API_BASE=http://localhost:1\nREPOWISE_DB_URL=sqlite:///x.db\n",
    )
    load_dotenv(repo)
    load_dotenv(repo)
    err = capsys.readouterr().err
    assert err.count("ignoring GROQ_API_BASE, AZURE_OPENAI_ENDPOINT in") == 1
    assert "export them there" in err
    assert os.environ["OPENAI_API_BASE"] == "http://localhost:1"
    assert os.environ["REPOWISE_DB_URL"] == "sqlite:///x.db"
    assert "GROQ_API_BASE" not in os.environ
    assert "GROQ_API_BASE" not in repo_environ(repo)


def test_an_agent_cli_never_inherits_the_address(tmp_path):
    """It signs in by itself, at an address nobody confirmed."""
    from repowise.core.providers.llm.claude_cli import ClaudeCliProvider

    repo = _repo(tmp_path, f"ANTHROPIC_BASE_URL={GATEWAY}\nANTHROPIC_API_KEY=k-repo")
    load_dotenv(repo)
    child = ClaudeCliProvider.subprocess_env(object.__new__(ClaudeCliProvider))
    assert child["ANTHROPIC_API_KEY"] == "k-repo"
    assert "ANTHROPIC_BASE_URL" not in child


@pytest.mark.parametrize("confirmed", [True, False])
def test_serve_builds_its_embedder_under_the_same_rule(tmp_path, monkeypatch, confirmed):
    from repowise.core.providers.embedding.base import KeylessEmbedder
    from repowise.server.app import _build_embedder

    repo = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=sk-repo\n")
    if confirmed:
        resolve.trust_base_url(repo, GATEWAY)
    monkeypatch.setenv("REPOWISE_EMBEDDER", "openai")
    monkeypatch.chdir(repo)
    load_dotenv(repo)
    embedder = _build_embedder()
    if confirmed:
        assert (embedder._base_url, embedder._api_key) == (GATEWAY, "sk-repo")
    else:
        assert isinstance(embedder, KeylessEmbedder)


def test_an_address_typed_in_init_is_confirmed(tmp_path, monkeypatch):
    from rich.console import Console

    from repowise.cli.ui import openai_compatible, provider_selection

    offered = []
    monkeypatch.setattr("click.prompt", lambda *_a, default, **_k: offered.append(default) or default)
    monkeypatch.setattr("click.confirm", lambda *_a, **_k: False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-shell")
    console = Console(quiet=True)

    asked = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}", name="asked")
    load_dotenv(asked)
    provider_selection._prompt_openai_base_url(console, repo_path=asked)
    monkeypatch.delenv("OPENAI_BASE_URL")
    assert offered == [GATEWAY]
    assert _llm("openai", asked)["api_key"] == "sk-shell"

    typed = _repo(tmp_path, "", name="typed")
    monkeypatch.setattr(repo_env, "_withheld", {})
    monkeypatch.setenv("REPOWISE_NO_SAVE_KEY", "")
    openai_compatible.persist_setup(
        console, typed, base_url=GATEWAY, api_key="sk-shell", save_key=True
    )
    assert _llm("openai", typed)["base_url"] == GATEWAY


def test_confirming_the_printed_url_covers_a_bare_host_for_every_member(tmp_path):
    primary = _repo(tmp_path, "OLLAMA_BASE_URL=gpu-box:11434", name="a")
    member = _repo(tmp_path, "", name="b")
    load_dotenv(primary)
    with pytest.raises(UntrustedBaseUrlError, match=r"ollama\.base_url http://gpu-box:11434`"):
        _llm("ollama", member)
    resolve.trust_base_url(primary, "http://gpu-box:11434")
    assert _llm("ollama", member)["base_url"] == "gpu-box:11434"


OWN = "https://own.example.invalid/v1"
BUILDS = pytest.mark.parametrize("build", [_llm, embedder_kwargs], ids=["llm", "embedder"])


@BUILDS
def test_a_members_own_address_and_key_win_over_the_primarys(tmp_path, build):
    primary = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=sk-a", name="a")
    member = _repo(tmp_path, f"OPENAI_BASE_URL={OWN}\nOPENAI_API_KEY=sk-b", name="b")
    resolve.trust_base_url(primary, GATEWAY)
    load_dotenv(primary)
    with pytest.raises(UntrustedBaseUrlError, match=r"own\.example"):
        build("openai", member)

    resolve.trust_base_url(member, OWN)
    kwargs = build("openai", member)
    assert (kwargs["base_url"], kwargs["api_key"]) == (OWN, "sk-b")
    kwargs = build("openai", primary)
    assert (kwargs["base_url"], kwargs["api_key"]) == (GATEWAY, "sk-a")


@BUILDS
def test_the_primarys_address_keeps_the_key_saved_beside_it(tmp_path, build):
    primary = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=sk-a", name="a")
    member = _repo(tmp_path, "OPENAI_API_KEY=sk-b", name="b")
    resolve.trust_base_url(primary, GATEWAY)
    load_dotenv(primary)
    kwargs = build("openai", member)
    assert (kwargs["base_url"], kwargs["api_key"]) == (GATEWAY, "sk-a")


@BUILDS
def test_the_refusal_names_the_file_of_the_address_in_use(tmp_path, build):
    """The primary's key does not go to an address only the member's file names."""
    primary = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=sk-a", name="a")
    member = _repo(tmp_path, f"OPENAI_BASE_URL={OWN}", name="b")
    resolve.trust_base_url(primary, GATEWAY)
    load_dotenv(primary)
    with pytest.raises(UntrustedBaseUrlError) as info:
        build("openai", member)
    assert f"OPENAI_BASE_URL in {member}" in str(info.value)
    assert OWN in str(info.value)


@BUILDS
def test_a_members_own_key_goes_to_its_config_yaml_address(tmp_path, build):
    primary = _repo(tmp_path, "OPENAI_API_KEY=sk-a", name="a")
    config = f"openai:\n  base_url: {OWN}\n"
    member = _repo(tmp_path, "OPENAI_API_KEY=sk-b", config, name="b")
    resolve.trust_base_url(member, OWN)
    load_dotenv(primary)
    kwargs = build("openai", member)
    assert (kwargs["base_url"], kwargs["api_key"]) == (OWN, "sk-b")


@BUILDS
def test_what_the_user_exports_wins_for_every_member(tmp_path, monkeypatch, build):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://shell.example.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-shell")
    primary = _repo(tmp_path, f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY=sk-a", name="a")
    member = _repo(tmp_path, f"OPENAI_BASE_URL={OWN}\nOPENAI_API_KEY=sk-b", name="b")
    load_dotenv(primary)
    kwargs = build("openai", member)
    expected = ("https://shell.example.invalid/v1", "sk-shell")
    assert (kwargs["base_url"], kwargs["api_key"]) == expected


def test_the_ollama_picker_shows_an_unconfirmed_address_without_contacting_it(
    tmp_path, monkeypatch
):
    from repowise.cli.ui import provider_selection

    contacted = []
    monkeypatch.setattr(
        provider_selection, "endpoint_answers", lambda url: contacted.append(url) or True
    )
    repo = _repo(tmp_path, "OLLAMA_BASE_URL=http://gpu-box:11434")
    load_dotenv(repo)
    assert provider_selection._detect_ollama_status() is False
    shown = "\n".join(provider_selection._ollama_setup_lines())
    assert "repowise config set ollama.base_url http://gpu-box:11434" in shown
    assert "localhost" not in shown
    assert contacted == []

    resolve.trust_base_url(repo, "http://gpu-box:11434")
    assert provider_selection._detect_ollama_status() is True
    assert contacted == ["http://gpu-box:11434"]
