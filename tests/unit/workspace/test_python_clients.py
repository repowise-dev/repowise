"""Python HTTP consumers: module calls through ``requests`` and ``httpx``."""

from __future__ import annotations

import pytest

from repowise.core.workspace.extractors.base import ScanContext
from repowise.core.workspace.extractors.http.python_clients import PythonClientsDialect


def _ids(content: str) -> list[str]:
    ctx = ScanContext("svc", "client.py", ".py", content, {}, None)
    return [c.contract_id for c in PythonClientsDialect().extract(ctx)]


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        ('requests.get("/api/users")', "http::GET::/api/users"),
        ("requests.get('http://users/api/users')", "http::GET::/api/users"),
        ('requests.get(f"{USERS}/api/users/{uid}/")', "http::GET::/api/users/{param}"),
        ('requests.post(f"/api/users/{uid}/reset", json={})', "http::POST::/api/users/{param}/reset"),
        ('httpx.delete("/api/" + "users")', "http::DELETE::/api/users"),
        ('requests.get(BASE + "/health")', "http::GET::/health"),
    ],
)
def test_the_url_is_read_off_the_first_argument(call: str, expected: str) -> None:
    assert _ids(f"import requests, httpx\n\n{call}\n") == [expected]


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        ('requests.request("PATCH", f"{USERS}/api/users/{uid}")', "http::PATCH::/api/users/{param}"),
        ("httpx.request('delete', '/api/users/1', timeout=5)", "http::DELETE::/api/users/1"),
        ("requests.request(verb, '/api/users')", None),
        ('requests.request("GET")', None),
    ],
)
def test_a_request_call_reads_its_verb_off_the_first_argument(
    call: str, expected: str | None
) -> None:
    assert _ids(f"import requests, httpx\n\n{call}\n") == ([expected] if expected else [])


@pytest.mark.parametrize("call", ["requests.get(url)", "requests.get(build(url))", "requests.get()"])
def test_an_argument_that_names_no_url_yields_nothing(call: str) -> None:
    assert _ids(f"import requests\n\n{call}\n") == []


@pytest.mark.parametrize("receiver", ["pending_requests", "my_httpx", "cache.requests", "cache.httpx"])
def test_a_client_name_inside_an_identifier_or_attribute_is_not_a_module(receiver: str) -> None:
    assert _ids(f'{receiver}.get("/api/users")\n') == []


@pytest.mark.parametrize(
    ("module", "alias"), [("requests", "api_requests"), ("httpx", "sync_httpx"), ("httpx", "http")]
)
def test_an_explicit_module_alias_is_a_client_only_as_a_bare_name(module: str, alias: str) -> None:
    source = f"""import {module} as {alias}

def fetch_users():
    cache.{alias}.get("/cache")
    pending_{alias}.get("/pending")
    return {alias}.get("http://api/api/users")
"""
    assert _ids(source) == ["http::GET::/api/users"]


@pytest.mark.parametrize(
    "binding",
    [
        "# import requests as api_requests",
        '"""import requests as api_requests"""',
        "from cache import requests as api_requests",
        "import requests as api_requests\napi_requests = {}",
    ],
)
def test_an_unconfirmed_or_rebound_alias_is_not_a_client(binding: str) -> None:
    assert _ids(f'{binding}\napi_requests.get("/cache")\n') == []


@pytest.mark.parametrize(
    "binding",
    [
        "def lookup(http):",
        "try:\n    fetch()\nexcept ResponseError as http:",
        'match payload:\n    case {"client": http}:',
        "match payload:\n    case {**http}:",
    ],
)
def test_local_bindings_shadow_only_the_reused_client_alias(binding: str) -> None:
    source = f'''import httpx as http
import requests as api
{binding}
        http.get("/cache")
api.get("/users")
'''
    assert _ids(source) == ["http::GET::/users"]


def test_incomplete_source_keeps_direct_calls_but_cannot_confirm_aliases() -> None:
    source = '''import requests
import httpx as http
requests.get("/users")
http.get("/cache")
def unfinished(
'''
    assert _ids(source) == ["http::GET::/users"]
