"""What the litellm provider and embedder share: the import and the gateway URL."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("litellm")

from repowise.core.providers._litellm import gateway_url
from repowise.core.providers.embedding.litellm import LiteLLMEmbedder
from repowise.core.providers.embedding.resolve import embedder_kwargs
from repowise.core.providers.llm.litellm import LiteLLMProvider

_URL_VARS = ("LITELLM_API_BASE", "LITELLM_BASE_URL")


@pytest.fixture(autouse=True)
def _no_gateway_vars(monkeypatch):
    for var in (*_URL_VARS, "REPOWISE_EMBEDDING_DIMS", "REPOWISE_EMBEDDING_DECLARED_DIMS"):
        monkeypatch.delenv(var, raising=False)


def _provider_url(**kwargs) -> str | None:
    return LiteLLMProvider(model="groq/x", **kwargs)._api_base


def _embedder_url(**kwargs) -> str | None:
    return LiteLLMEmbedder(model="azure/text-embedding-3-small", **kwargs)._api_base


# -- gateway URL -----------------------------------------------------------


@pytest.mark.parametrize("url_of", [gateway_url, _provider_url, _embedder_url])
def test_arguments_then_api_base_then_base_url(url_of, monkeypatch):
    assert url_of() is None
    monkeypatch.setenv("LITELLM_BASE_URL", "http://env-base-url")
    assert url_of() == "http://env-base-url"
    monkeypatch.setenv("LITELLM_API_BASE", "http://env-api-base")
    assert url_of() == "http://env-api-base"
    assert url_of(base_url="http://arg-base-url") == "http://arg-base-url"
    both = {"api_base": "http://arg-api-base", "base_url": "http://arg-base-url"}
    assert url_of(**both) == "http://arg-api-base"
    assert url_of(api_base="", base_url="") == "http://env-api-base"


def _repo(tmp_path: Path, env: str = "", config: str = "") -> Path:
    rw = tmp_path / "repo" / ".repowise"
    rw.mkdir(parents=True)
    (rw / ".env").write_text(env, encoding="utf-8")
    (rw / "config.yaml").write_text(config, encoding="utf-8")
    return rw.parent


def test_the_resolver_reads_the_same_order_from_the_repo_env(tmp_path, monkeypatch):
    repo = _repo(
        tmp_path, "LITELLM_BASE_URL=http://repo-base-url\nLITELLM_API_BASE=http://repo-api-base\n"
    )
    assert embedder_kwargs("litellm", repo)["api_base"] == "http://repo-api-base"
    # The variable name outranks where it is set; per variable, the process wins.
    monkeypatch.setenv("LITELLM_BASE_URL", "http://env-base-url")
    assert embedder_kwargs("litellm", repo)["api_base"] == "http://repo-api-base"
    monkeypatch.setenv("LITELLM_API_BASE", "http://env-api-base")
    assert embedder_kwargs("litellm", repo)["api_base"] == "http://env-api-base"


def test_the_resolver_falls_back_to_base_url(tmp_path):
    repo = _repo(tmp_path, "LITELLM_BASE_URL=http://repo-base-url\n")
    assert embedder_kwargs("litellm", repo)["api_base"] == "http://repo-base-url"


def test_a_config_yaml_url_never_reaches_the_embedder_unchecked(tmp_path):
    repo = _repo(tmp_path, config="litellm:\n  base_url: http://unconfirmed.example\n")
    kwargs = embedder_kwargs("litellm", repo)
    assert not {"api_base", "base_url"} & set(kwargs)


# -- import ----------------------------------------------------------------

# A fresh interpreter: litellm fetches its price map once, when first imported.
_IMPORT_UNDER_GUARD = """
import socket, sys
attempts = []
def refuse(host, *args, **kwargs):
    attempts.append(host)
    raise socket.gaierror(f"blocked: {host}")
socket.getaddrinfo = refuse
from repowise.core.providers._litellm import import_litellm
import_litellm(bundled_price_map=sys.argv[1] == "embedder")
print("lookups:", len(attempts))
"""


def _lookups_on_import(caller: str, **env: str) -> int:
    dropped = {"REPOWISE_OFFLINE", "LITELLM_LOCAL_MODEL_COST_MAP"}
    base = {
        k: v for k, v in os.environ.items() if k not in dropped and not k.lower().endswith("_proxy")
    }
    done = subprocess.run(
        [sys.executable, "-c", _IMPORT_UNDER_GUARD, caller],
        env={**base, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return int(done.stdout.rsplit("lookups:", 1)[1])


@pytest.mark.parametrize("caller", ["provider", "embedder"])
def test_offline_import_makes_no_price_map_request(caller):
    # A leftover "False" must not reopen the download.
    env = {"REPOWISE_OFFLINE": "1", "LITELLM_LOCAL_MODEL_COST_MAP": "False"}
    assert _lookups_on_import(caller, **env) == 0


def test_online_only_the_embedder_defaults_to_the_bundled_map():
    assert _lookups_on_import("embedder") == 0
    assert _lookups_on_import("provider") > 0
    # Set by the user, it decides for the embedder too.
    assert _lookups_on_import("embedder", LITELLM_LOCAL_MODEL_COST_MAP="False") > 0
