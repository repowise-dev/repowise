"""Python library calls: the repo below is indexed for real, then read once.

Each request says on its own line what it resolves to: ``# -> GET /path``, several
paths joined by ``|``, ``# -> ?`` for one whose path is not known.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from repowise.core.pipeline.full_index import index_repo_full
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.contracts import Contract, run_contract_extraction
from repowise.core.workspace.extractors.library_calls import (
    ResolvedCall,
    resolve_library_calls,
    with_resolved_calls,
)
from repowise.core.workspace.extractors.library_calls.python_reader import read_python
from repowise.core.workspace.repo_index import open_repo_index, open_workspace_index

FILES = {
    "app/config.py": """
import os

API = "https://api.example.com/v2"
USERS = API + "/users"
ENV_URL = os.getenv("BILLING_URL", "http://billing")
""",
    "app/direct.py": """
import requests
from requests import get as fetch
from urllib.parse import urljoin
from app import config
from app.config import API, ENV_URL, USERS

SUFFIX = "/users"


def names(user_id):
    requests.get(USERS)  # -> GET /v2/users
    requests.get(config.API + "/teams")  # -> GET /v2/teams
    requests.post(f"{ENV_URL}/invoices", json={})  # -> POST /invoices
    url = "%s/users/%s" % (API, user_id)
    fetch(url)  # -> GET /v2/users/{param}
    requests.get("{}/a/{}".format(API, user_id))  # -> GET /v2/a/{param}
    requests.get(urljoin(API, "/root"))  # -> GET /root
    requests.get(urljoin(API, "sibling"))  # -> GET /sibling
    requests.get(urljoin(f"http://{user_id}/a/b", "/c"))  # -> GET /c
    requests.get(f"{API}/page#part")  # -> GET /v2/page
    requests.request("PATCH", USERS)  # -> PATCH /v2/users


def joined(shard, urls):
    requests.get(urljoin(API, "?q=1"))  # -> GET /v2
    requests.get(urljoin(API + "/a/b", "../c"))  # -> GET /v2/c
    requests.get(urljoin(f"http://{shard}/a/b", "../c"))  # -> ?
    requests.get(f"{API}/shards/{17 % 4}")  # -> GET /v2/shards/{param}
    [requests.get(USERS) for USERS in urls]  # -> ?
    requests.get(USERS, hooks=lambda USERS: 1)  # -> GET /v2/users


def _rest(*USERS):
    return USERS


def rest():
    requests.get(_rest())  # -> ?


def trimmed(unknown):
    requests.get(USERS.removesuffix(SUFFIX))  # -> GET /v2
    requests.get(API + "/" + "/teams/".strip("/"))  # -> GET /v2/teams
    requests.get(USERS.rstrip(unknown))  # -> ?


def branches(kind, body):
    path = "/orders" if kind else "/carts"
    requests.get(API + path)  # -> GET /v2/orders|/v2/carts
    requests.request("POST" if body else "GET", USERS)  # -> * /v2/users
    url = API + "/first"
    url = API + "/second"
    requests.get(url)  # -> GET /v2/second


def not_known(link, n):
    requests.get(link)  # -> ?
    requests.get("/avatar.png")  # -> ?
    requests.get("data:image/png;base64,x")  # -> ?
    requests.get(API + "/a b")  # -> ?


def too_many(n):
    path = "/0"
    if n == 1:
        path = "/1"
    if n == 2:
        path = "/2"
    if n == 3:
        path = "/3"
    if n == 4:
        path = "/4"
    if n == 5:
        path = "/5"
    if n == 6:
        path = "/6"
    if n == 7:
        path = "/7"
    if n == 8:
        path = "/8"
    requests.get(API + path)  # -> ?


def not_a_request(cache, url):
    cache.get("/v2/users")
    return {}.get(url)
""",
    "app/helper.py": """
import requests

BASE = "https://api.example.com/api/v1/"


def _send(method, path, **kwargs):
    return requests.request(method, BASE + path, **kwargs)


def _get(path):
    return _send("GET", path)


def by_id(item_id):
    return requests.get(f"{BASE}items/{item_id}")  # -> GET /api/v1/items/{param}


def with_parts(path, *parts, suffix="/all"):
    return requests.get(BASE + path + suffix)
""",
    "app/uses_helper.py": """
from app.helper import _get, _send, by_id, with_parts


def load(name):
    _get("projects/all")  # -> GET /api/v1/projects/all
    _send("DELETE", f"projects/{name}")  # -> DELETE /api/v1/projects/{param}
    by_id("ab")
    with_parts("users", "ignored")  # -> GET /api/v1/users/all
""",
    "app/client.py": """
import httpx
import requests


class Client:
    prefix = "/api"
    teams = prefix + "/teams"

    def __init__(self, base_url, token):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()

    @property
    def root(self):
        return f"{self.base_url}{self.prefix}"

    def members(self, team):
        return self.session.get(f"{self.root}/teams/{team}")  # -> GET /api/teams/{param}

    def all(self):
        return self.session.get(self.base_url + self.teams)  # -> GET /api/teams


class Named:
    url = "http://scanner:4000/scan"


class Scanner(Client, Named):
    def start(self):
        return requests.post(self.url)  # -> POST /scan


async def typed(client: httpx.AsyncClient | None, other):
    await client.get("/status")  # -> GET /status
    await other.get("/nothing")


def based():
    with httpx.Client(base_url="http://core:80/internal/") as http:
        http.get("jobs")  # -> GET /internal/jobs
""",
    "app/based.py": """
import aiohttp
import httpx


async def rooted():
    async with aiohttp.ClientSession(base_url="http://node:3000/v1/") as session:
        await session.get("/health")  # -> GET /health
        await session.get("health")  # -> GET /v1/health


class Wallet:
    def __init__(self):
        self.client = httpx.AsyncClient(base_url="http://node:3000/v1/")

    async def _request(self, method, path):
        return await self.client.request(method, path)

    async def balance(self):
        await self._request("GET", "/balance")  # -> GET /v1/balance
        await self._request("POST", "invoices")  # -> POST /v1/invoices
        await self._request("GET", "https://rates.example.com/btc")  # -> GET /btc
""",
    "app/sessions.py": """
import requests


def make_session():
    session = requests.Session()
    session.verify = False
    return session
""",
    "app/uses_session.py": """
from app.sessions import make_session


def poll():
    session = make_session()
    session.get("http://jobs/api/poll")  # -> GET /api/poll
""",
    "app/flask_app.py": """
import requests
from flask import Flask

app = Flask(__name__)
app.config["LOGIN_URL"] = "http://users/login"


def login():
    requests.get(app.config["LOGIN_URL"])  # -> GET /login
""",
}


def _expected() -> dict[tuple[str, int], set[str]]:
    """The ids the comments of :data:`FILES` name, by file and line; none for a ``?``."""
    out: dict[tuple[str, int], set[str]] = {}
    for path, source in FILES.items():
        for number, line in enumerate(source.split("\n"), 1):
            if found := re.search(r"# -> (?:(\S+) (\S+)|\?)$", line):
                verb, paths = found.groups()
                named = paths.split("|") if paths else []
                out[path, number] = {f"http::{verb}::{p}" for p in named}
    return out


@pytest.fixture
async def repo(tmp_path) -> Path:
    """:data:`FILES` as an indexed repo."""
    repo = tmp_path / "repo"
    for path, source in FILES.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(source, encoding="utf-8")
    (repo / "requirements.txt").write_text("requests\nhttpx\nflask\n", encoding="utf-8")
    await index_repo_full(repo)
    return repo


@pytest.fixture
async def resolved(repo: Path) -> list[ResolvedCall]:
    index = await open_repo_index("repo", repo)
    assert index is not None
    try:
        return await resolve_library_calls("repo", index, FILES)
    finally:
        await index.close()


async def test_a_real_index_resolves_each_call_to_what_its_comment_says(
    resolved: list[ResolvedCall],
) -> None:
    found: dict[tuple[str, int], set[str]] = {}
    for call in resolved:
        ids = found.setdefault((call.file_path, call.lines[1]), set())
        if call.contract is not None:
            ids.add(call.contract.contract_id)
    assert found == _expected()

    # A climbed call sits in its caller and names the library call it reaches.
    [call] = [
        c for c in resolved if c.contract and c.contract.contract_id.endswith("/projects/all")
    ]
    assert call.contract is not None
    assert (call.contract.origin, call.contract.meta["hops"], call.hops) == ("dataflow", 2, 2)
    assert call.caller_id == "app/uses_helper.py::load"
    assert (call.library_symbol, call.sink) == ("requests.request", ("app/helper.py", 8))


async def test_the_workspace_store_holds_the_resolved_calls(repo: Path) -> None:
    (repo.parent / "other" / ".repowise").mkdir(parents=True)  # a workspace has two repos
    config = WorkspaceConfig(
        version=1, repos=[RepoEntry(path=name, alias=name) for name in ("repo", "other")]
    )
    index = await open_workspace_index(config, repo.parent)
    try:
        store = await run_contract_extraction(config, repo.parent, ["repo"], workspace_index=index)
    finally:
        await index.close()
    [call] = [c for c in store.contracts if c.contract_id == "http::GET::/api/v1/projects/all"]
    assert (call.file_path, call.origin, call.meta["hops"]) == ("app/uses_helper.py", "dataflow", 2)


def test_a_statement_too_deep_to_read_leaves_the_file_unread() -> None:
    assert read_python("a.py", "x = " + " + ".join(["'a'"] * 5000)) is None


async def test_no_index_resolves_nothing() -> None:
    assert await resolve_library_calls("repo", None, FILES) == []


def _call(path: str, line: int, *, role: str = "consumer", verb: str = "GET") -> Contract:
    return Contract(
        repo="r",
        contract_id=f"http::{verb}::{path}",
        contract_type="http",
        role=role,
        file_path="a.py",
        symbol_name="f",
        confidence=0.7,
        service=None,
        line=line,
    )


def _resolved(path: str, lines: tuple[int, int]) -> ResolvedCall:
    contract = _call(path, lines[0])
    return ResolvedCall(contract, "requests.get", ("a.py", lines[0]), "a.py", lines, None, 0)


@pytest.mark.parametrize(
    ("read", "known", "kept"),
    [
        ([], ["/v1/users"], ["/v1/users"]),
        (["/users"], ["/users"], ["/users"]),
        # The text reader did not know the base; the longer path replaces its row.
        (["/users"], ["/v1/users"], ["/v1/users"]),
        # The two do not describe one path: the text reader's row stays alone.
        (["/users"], ["/teams"], ["/users"]),
        (["/users"], ["/v1/users", "/users"], ["/users"]),
    ],
)
def test_a_call_read_twice_keeps_one_reading(
    read: list[str], known: list[str], kept: list[str]
) -> None:
    rows = with_resolved_calls([_call(p, 4) for p in read], [_resolved(p, (3, 5)) for p in known])
    assert [c.contract_id.rpartition("::")[2] for c in rows] == kept


def test_a_route_on_the_same_line_is_not_a_reading_of_the_call() -> None:
    rows = with_resolved_calls([_call("/users", 3, role="provider")], [_resolved("/users", (3, 3))])
    assert [c.role for c in rows] == ["provider", "consumer"]


def test_a_call_with_another_verb_inside_a_call_keeps_its_row() -> None:
    rows = with_resolved_calls([_call("/users", 4, verb="POST")], [_resolved("/v1/users", (3, 5))])
    assert {c.contract_id for c in rows} == {"http::POST::/users", "http::GET::/v1/users"}
