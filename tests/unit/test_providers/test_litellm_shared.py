"""What the litellm provider and embedder share: the import and the gateway URL."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

# Not importorskip: that imports litellm here, which downloads its price map.
if importlib.util.find_spec("litellm") is None:
    pytest.skip("needs the litellm extra", allow_module_level=True)

from repowise.core.providers._litellm import gateway_url
from repowise.core.providers.embedding.litellm import LiteLLMEmbedder
from repowise.core.providers.embedding.resolve import embedder_kwargs
from repowise.core.providers.llm.litellm import LiteLLMProvider
from repowise.core.providers.llm.resolve import llm_provider_kwargs, resolve_llm, trust_base_url

_URL_VARS = ("LITELLM_API_BASE", "LITELLM_BASE_URL")


@pytest.fixture(autouse=True)
def _no_gateway_vars(monkeypatch, tmp_path):
    monkeypatch.setenv("REPOWISE_CONFIG_DIR", str(tmp_path / "global"))
    for var in (*_URL_VARS, "REPOWISE_EMBEDDING_DIMS", "REPOWISE_EMBEDDING_DECLARED_DIMS"):
        monkeypatch.delenv(var, raising=False)


def _provider_url(**kwargs) -> str | None:
    return LiteLLMProvider(model="groq/x", **kwargs)._api_base


def _embedder_url(**kwargs) -> str | None:
    return LiteLLMEmbedder(model="azure/text-embedding-3-small", **kwargs)._api_base


# -- gateway URL -----------------------------------------------------------


@pytest.mark.parametrize("url_of", [gateway_url, _provider_url, _embedder_url])
def test_arguments_then_the_exported_variables(url_of, monkeypatch):
    assert url_of() is None
    monkeypatch.setenv("LITELLM_API_BASE", "http://env-api-base")
    assert url_of() == "http://env-api-base"
    monkeypatch.setenv("LITELLM_BASE_URL", "http://env-base-url")
    assert url_of() == "http://env-base-url"
    assert url_of(base_url="http://arg-base-url") == "http://arg-base-url"
    both = {"api_base": "http://arg-api-base", "base_url": "http://arg-base-url"}
    assert url_of(**both) == "http://arg-api-base"
    assert url_of(api_base="", base_url="") == "http://env-base-url"


#: The gateway's key beside its address, so the address needs no confirming.
_KEY = "LITELLM_API_KEY=sk-repo\n"


def _repo(tmp_path: Path, env: str = "", config: str = "") -> Path:
    rw = tmp_path / "repo" / ".repowise"
    rw.mkdir(parents=True)
    (rw / ".env").write_text(env, encoding="utf-8")
    (rw / "config.yaml").write_text(config, encoding="utf-8")
    return rw.parent


def test_an_exported_alias_beats_either_one_in_the_repo_env(tmp_path, monkeypatch):
    def chat(repo):
        return llm_provider_kwargs(resolve_llm(repo, provider="litellm"), repo)

    repo = _repo(
        tmp_path, _KEY + "LITELLM_BASE_URL=http://repo-base-url\nLITELLM_API_BASE=http://repo-api-base\n"
    )
    trust_base_url(repo, "http://repo-base-url")
    # Chat and embedder agree at each step.
    for exported, expected in (
        (None, "http://repo-base-url"),
        ("LITELLM_API_BASE", "http://env-api-base"),
        ("LITELLM_BASE_URL", "http://env-base-url"),
    ):
        if exported:
            monkeypatch.setenv(exported, expected)
        assert chat(repo)["base_url"] == expected
        assert embedder_kwargs("litellm", repo)["base_url"] == expected


def test_the_resolver_falls_back_to_base_url(tmp_path):
    repo = _repo(tmp_path, _KEY + "LITELLM_BASE_URL=http://repo-base-url\n")
    trust_base_url(repo, "http://repo-base-url")
    assert embedder_kwargs("litellm", repo)["base_url"] == "http://repo-base-url"


def test_a_config_yaml_url_never_reaches_the_embedder_unchecked(tmp_path):
    repo = _repo(tmp_path, config="litellm:\n  base_url: http://unconfirmed.example\n")
    kwargs = embedder_kwargs("litellm", repo)
    assert not {"api_base", "base_url"} & set(kwargs)


# -- import ----------------------------------------------------------------

# A fresh interpreter: litellm fetches its price map once, when first imported.
# Runs each named caller's own first use of litellm, in order.
_FIRST_USE_UNDER_GUARD = """
import socket, sys
attempts = []
def refuse(host, *args, **kwargs):
    attempts.append(host)
    raise socket.gaierror(f"blocked: {host}")
socket.getaddrinfo = refuse
from repowise.core.providers.embedding.litellm import LiteLLMEmbedder
from repowise.core.providers.llm.litellm import LiteLLMProvider
def embedder():
    call = {"model": "azure/x", "input": ["a"], "mock_response": [0.5] * 8}
    LiteLLMEmbedder(model="azure/x", declared_dimensions=8)._embed_sync(call, attempts=1)
def provider():
    LiteLLMProvider(model="groq/x").supported_reasoning_modes()
for name in sys.argv[1:]:
    assert name != sys.argv[1] or "litellm" not in sys.modules
    {"embedder": embedder, "provider": provider}[name]()
assert "litellm" in sys.modules
print("lookups:", len(attempts))
"""

_DROPPED = {"REPOWISE_OFFLINE", "LITELLM_LOCAL_MODEL_COST_MAP", "LITELLM_MODEL_COST_MAP_URL"}


def _lookups(*callers: str, **env: str) -> int:
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in _DROPPED and not k.lower().endswith("_proxy")
    }
    done = subprocess.run(
        [sys.executable, "-c", _FIRST_USE_UNDER_GUARD, *callers],
        env={**base, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), **env},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    return int(done.stdout.rsplit("lookups:", 1)[1])


@pytest.mark.parametrize("caller", ["provider", "embedder"])
def test_offline_first_use_makes_no_price_map_request(caller):
    # A leftover "False" must not reopen the download.
    env = {"REPOWISE_OFFLINE": "1", "LITELLM_LOCAL_MODEL_COST_MAP": "False"}
    assert _lookups(caller, **env) == 0


def test_online_only_the_embedder_defaults_to_the_bundled_map():
    assert _lookups("provider") > 0
    # The setting is process-wide, so an embedder that runs first decides for both.
    assert _lookups("embedder", "provider") == 0
    # Set by the user, it decides for the embedder too.
    assert _lookups("embedder", LITELLM_LOCAL_MODEL_COST_MAP="False") > 0


def test_the_import_reads_no_dotenv(tmp_path):
    (tmp_path / ".env").write_text("REPOWISE_CACHE_HMAC_KEY=from-the-file\n", encoding="utf-8")
    # Under -c, python-dotenv looks for the file from the working directory up.
    code = (
        "import os; from repowise.core.providers._litellm import import_litellm; "
        "import_litellm(bundled_price_map=True); "
        "print(os.environ.get('REPOWISE_CACHE_HMAC_KEY'))"
    )
    env = {k: v for k, v in os.environ.items() if k != "REPOWISE_CACHE_HMAC_KEY"}
    env["LITELLM_MODE"] = "DEV"
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "None"
