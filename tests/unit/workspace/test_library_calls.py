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
    budget,
    project,
    resolve_library_calls,
    values,
    with_resolved_calls,
)
from repowise.core.workspace.extractors.library_calls.expressions import (
    Call,
    Expr,
    Function,
    Module,
)
from repowise.core.workspace.extractors.library_calls.python_reader import read_python
from repowise.core.workspace.extractors.library_calls.templates import Template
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
    digit = {"a": "0", "b": "1", "c": "2", "d": "3", "e": "4"}[n]
    requests.get(f"{API}/{digit}{digit}")  # -> ?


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


def doubled():
    import os

    requests.get(f"{BASE}/items")  # -> GET /api/v1/items
    requests.get(os.getenv("STOCK_URL", "http://stock/api/") + "/items")  # -> GET /api/items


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
    "app/tables.py": """
import requests

API = "https://api.example.com/v2"
PATHS = {"users": "/users", "teams": {"all": "/teams"}}


def picked(kind, name):
    requests.get(API + PATHS["users"])  # -> GET /v2/users
    requests.get(API + PATHS["teams"]["all"])  # -> GET /v2/teams
    requests.get(API + {"a": "/a", "b": "/b"}[kind])  # -> GET /v2/a|/v2/b
    requests.get(API + {"a": "/a", kind: "/b"}["c"])  # -> GET /v2/b
    requests.get(API + {"a": "/a"}.get(kind, "/other"))  # -> GET /v2/a|/v2/other
    requests.get(API + {"a": "/a"}.get("a", "/other"))  # -> GET /v2/a
    first, last = "/first", "/last"
    requests.get(API + last)  # -> GET /v2/last
    left, right = name.split(":")
    requests.get(f"{API}/pairs/{right}")  # -> GET /v2/pairs/{param}


def operate(name, key):
    requests.get(API + PATHS[name])  # -> ?
    requests.get(API + {"a": "/a"}[key])  # -> GET /v2/a


def operated(key):
    operate("users", key)


def looped(kind):
    urls = {"x": {"one": "/one", "two": "/two"}}
    for key, path in urls[kind].items():
        requests.get(API + path)  # -> GET /v2/one|/v2/two
    for path in ("/three", "/four"):
        requests.get(API + path)  # -> GET /v2/three|/v2/four
    for number, path in enumerate(["/five"]):
        requests.get(API + path)  # -> GET /v2/five
    for path in {"/six": 1}:
        requests.get(API + path)  # -> GET /v2/six
    for path in {"x": "/seven"}.values():
        requests.get(API + path)  # -> GET /v2/seven
""",
    "app/ways.py": """
import requests

API = "https://api.example.com/v2"


def each_way(kind):
    path = "/never"
    if kind == 1:
        path = "/dropped"
        path = "/one"
        requests.get(API + path)  # -> GET /v2/one
    elif kind == 2:
        path = "/two"
        requests.get(API + path)  # -> GET /v2/two
    else:
        raise ValueError(kind)
    requests.get(API + path)  # -> GET /v2/one|/v2/two


def some_ways(kind):
    path = "/start"
    if kind == 1:
        path = "/one"
    elif kind == 2:
        path = "/gone"
        return
    requests.get(API + path)  # -> GET /v2/start|/v2/one


def nothing_yet(kind):
    path = None
    if kind:
        path = "/set"
    requests.get(API + path)  # -> GET /v2/set


def clean(url):
    url = url[:-1] if url.endswith("/") else url
    if url.startswith("ws://"):
        return url
    return f"https://{url}" if not url.startswith("http") else url


def cleaned(unknown):
    requests.get(clean("https://api.example.com/v3/") + "/kept")  # -> GET /v3/kept
    requests.get(clean(unknown) + "/open")  # -> GET /open
    requests.get(API[:-3] + "/cut")  # -> GET /cut
""",
    "app/vault.py": """
import os
from urllib.parse import quote

import requests
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Vault:
    def __init__(self, addr=None, mount=None, path=""):
        self.addr = (addr or "http://127.0.0.1:8200").rstrip("/")
        self.mount = (mount or "/secret/").strip("/")
        self.path = path or "/fallback"

    def read(self, key):
        requests.get(f"{self.addr}/v1/{quote(self.mount, safe='')}/{key}")  # -> GET /v1/secret/{param}

    def _post(self, path):
        requests.post(self.addr + path)

    def seal(self):
        self._post(f"/v1/{self.mount}/seal")  # -> POST /v1/secret/seal

    def other(self):
        requests.get(self.addr + self.path)  # -> GET /fallback


def opened():
    return Vault(os.getenv("VAULT_ADDR"), os.getenv("VAULT_MOUNT"))


def by_setting():
    base = os.getenv("BASE_URL") or "http://localhost/v9"
    requests.get(base + "/x")  # -> GET /v9/x


class Signer(Vault):
    def __init__(self, addr=None, mount="signer"):
        super().__init__(addr=addr, mount=mount)

    def sign(self):
        self._post(f"/v1/{self.mount}/sign")  # -> POST /v1/signer/sign

    def read_key(self):
        return self.read("ca")


def signer(config):
    return Signer(config.addr, getattr(config, "SIGNER_MOUNT", "signer"))


def with_client(session=None):
    session = session or requests.Session()
    session.get("http://jobs/api/run")  # -> GET /api/run


def quoted():
    requests.get("http://jobs/files/" + quote("a b/c", safe=""))  # -> GET /files/a%20b%2fc


class Billing(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BILLING_")
    url: str = "http://localhost:9000/v7"


class Settings(BaseSettings):
    feed_url: str = "https://feed.example.com/v4/"
    named_url: str | None = Field(default="https://feed.example.com/v5")


settings = Settings()


def by_settings_class():
    requests.get(settings.feed_url + "items")  # -> GET /v4/items
    requests.get(Billing().url + "/pay")  # -> GET /v7/pay
    requests.get(settings.named_url + "/items")  # -> GET /v5/items


class Analyzer:
    def _start(self):
        return requests.post(self.url)

    def _result(self, key):
        return requests.get(f"{self.url}/results/{key}")  # -> GET /results/{param}


class Scan(Analyzer):
    url = "http://tools:4002/scan"

    def run(self):
        self._start()  # -> POST /scan
        self._result("a")


class Feed:
    url = "https://feed.example.com/v3/"

    def run(self, cof, name):
        if cof:
            self.url += "cof/"
        requests.get(self.url + name)  # -> GET /v3/{param}|/v3/cof/{param}
""",
    "app/shapes.py": """
from urllib.parse import urljoin

import requests

from app.config import API

OLD = "/v2"


def unknown_ends(row, parts, thing, query):
    requests.get(API + row["next"])  # -> ?
    requests.get(API + thing.path())  # -> ?
    requests.get(API + "/users" + "/".join(parts))  # -> ?
    requests.get(API + "/users" + query)  # -> GET /v2/users
    requests.get(API + thing + query)  # -> ?
    requests.get(API + row["next-page"])  # -> ?
    requests.get(f"{API}{thing}?page=1")  # -> ?
    requests.get(API + thing + "/")  # -> ?
    requests.get("https://api.example.com/%(a)s" % ())  # -> ?


def own_import():
    from app.config import USERS as API

    requests.get(API + "/x")  # -> GET /v2/users/x


def module_import():
    requests.get(API + "/x")  # -> GET /v2/x


def absolute_or_not(path):
    if not path.startswith("http"):
        path = API + path
    requests.get(path)


def both_kinds():
    absolute_or_not("/users")  # -> GET /v2/users
    absolute_or_not("https://other.example.org/abs")  # -> GET /abs


def related(path):
    requests.get(urljoin(API + "/", path))


def both_joins():
    related("/health")  # -> GET /health
    related("teams")  # -> GET /v2/teams


def joined_default(path="/health"):
    requests.get(urljoin(API + "/", path))  # -> GET /health


def joined_unknown(path):
    requests.get(urljoin(API + "/", path))  # -> ?


def not_a_setting(money, router):
    requests.get(f"{API}/rates/{money.pair('USD', 'EUR')}")  # -> GET /v2/rates/{param}
    requests.get(API + router.path_for("GET", "/users"))  # -> ?


def slots(uid):
    requests.get(API + "/users/%(id)s" % {"id": "me"})  # -> GET /v2/users/me
    requests.get("%s/users/%05d/x%%y" % (API, uid))  # -> GET /v2/users/{param}/x%y
    requests.get("{}/{{t}}/{n:>3}".format(API, n=uid))  # -> GET /v2/{param}/{param}
    requests.get((API + "/users").replace(OLD, "/v3"))  # -> GET /v3/users


def paired():
    for name, path in {"a": "/a", "b": "/b"}.items():
        requests.get(API + path + "/" + name)  # -> GET /v2/a/{param}|/v2/b/{param}


class Resource:
    kind = "base"

    def url(self):
        return API + "/base"

    def listed(self):
        requests.get(f"{API}/{self.kind}")  # -> GET /v2/{param}

    def whole(self):
        requests.get(self.url())  # -> ?


class Users(Resource):
    kind = "users"

    def url(self):
        return API + "/users"

    def own(self):
        requests.get(self.url())  # -> ?
        requests.get(super().url())  # -> GET /v2/base


class Members(Users):
    def url(self):
        return super().url() + "/members"

    def all(self):
        requests.get(self.url())  # -> GET /v2/users/members
""",
    "app/edits.py": """
import os
from dataclasses import dataclass
from typing import NamedTuple
from urllib.parse import quote, urljoin

import httpx
import requests

from app.config import API
from app.joining import urljoin as join_all

SETTING = os.getenv("ORDERS_URL", "http://orders/root")
PATH = "/api/users"
EMPTY = ""


def trimmed_later(path):
    requests.get(f"{API}/trim/{path.lstrip('/')}")


def cut_later(path):
    requests.get(f"{API}/cut/{path[1:]}")


def replaced_later(name):
    requests.get(API + "/" + name.replace("_", "-"))


def shortened_later(path):
    requests.get(API + path.removeprefix("/api"))


def callers():
    trimmed_later("/users/list")  # -> GET /v2/trim/users/list
    cut_later("/users/list")  # -> GET /v2/cut/users/list
    replaced_later("user_groups/all")  # -> GET /v2/user-groups/all
    shortened_later("/api/users")  # -> GET /v2/users


def known(uid, n):
    requests.get(API + PATH[len("/api") :])  # -> ?
    requests.get(f"{API}/{PATH[n:]}")  # -> GET /v2/{param}
    requests.get(API + quote("/a b/c", safe="/"))  # -> GET /v2/a%20b/c
    requests.get(urljoin(f"{API}/more", f"/users/{uid}"))  # -> GET /users/{param}
    requests.get(join_all(API, "/users"))  # -> ?
    httpx.Client(base_url=API).get(f"{EMPTY}/users")  # -> GET /v2/users


def settings(uid):
    requests.get(SETTING.replace("/root", "") + "/edited")  # -> GET /edited
    requests.get(urljoin(SETTING + "/v1", f"/rooted/{uid}"))  # -> GET /rooted/{param}


def with_an_empty_default():
    bare = os.getenv("BARE_URL", "/").rstrip("/")
    requests.get(API + ("/bare" if bare.startswith("/") else "/full"))  # -> GET /v2/bare|/v2/full


def one_of_two(kind):
    if kind == "users":
        return API + "/users"
    return API + "/orders"


def chosen(kind):
    requests.get(one_of_two("users"))  # -> GET /v2/users
    requests.get(one_of_two("orders"))  # -> GET /v2/orders
    requests.get(one_of_two(kind))  # -> GET /v2/users|/v2/orders


def belong_together(prod):
    if prod:
        host, prefix = "http://a.example.com", "/v1"
    else:
        host, prefix = "http://b.example.com", "/v2"
    requests.get(host + prefix + "/x")  # -> ?
    for row in [{"host": "http://a", "path": "/a"}, {"host": "http://b", "path": "/b"}]:
        requests.get(row["host"] + row["path"])  # -> ?
    send(host, prefix + "/sent")  # -> ?


def send(host, path):
    requests.get(host + path)


def chosen_apart(prod, new):
    base = API if prod else "http://b.example.com/v1"
    path = "/new" if new else "/old"
    requests.get(base + path)  # -> GET /v2/new|/v2/old|/v1/new|/v1/old
    send(base, path)  # -> GET /v2/new|/v2/old|/v1/new|/v1/old


def fetch(path):
    if not path.startswith("/"):
        path = "/" + path
    requests.get(API + path)


def fetch_from(base, path):
    base = base[:-1] if base.endswith("/") else base
    if not base.endswith("/api"):
        base += "/api"
    requests.get(f"{base}/{path if not path.startswith('/') else path[1:]}")


def slashes():
    fetch("users/one")  # -> GET /v2/users/one
    fetch("/users/two")  # -> GET /v2/users/two
    fetch_from(API + "/", "/three/x")  # -> GET /v2/api/three/x
    fetch_from("http://h/api", "four/x")  # -> GET /api/four/x


class Slashed:
    def __init__(self, base):
        self.base = base
        if not self.base.endswith("/"):
            self.base += "/"

    def go(self):
        requests.get(self.base + "slashed")  # -> GET /v2/slashed


def slashed():
    return Slashed(API)


def slashed_otherwise(path):
    if path and path[0] != "/":
        url = API + "/" + path
    else:
        url = API + path
    requests.get(url)


def slashes_otherwise():
    slashed_otherwise("users/five")  # -> GET /v2/users/five
    slashed_otherwise("/users/six")  # -> GET /v2/users/six
    slashed_otherwise("/users/six?back=http://z/x")  # -> GET /v2/users/six


class Reused:
    def one(self):
        self.url = API + "/one"
        requests.get(self.url)  # -> GET /v2/one

    def two(self):
        self.url = API + "/two"
        self.one()
        requests.get(self.url)  # -> GET /v2/one|/v2/two|/v2/three

    def three(self):
        self.url = API + "/three"
        self.four()
        requests.get(self.url)  # -> GET /v2/three

    def four(self):
        pass


def one_condition_twice(prod):
    host = "http://a.example.com" if prod else "http://b.example.com"
    prefix = "/v1" if prod else "/v2"
    requests.get(host + prefix + "/x")  # -> ?


def ask(verb, path):
    requests.request(verb, API + path)


def verb_and_path(gone):
    ask("DELETE" if gone else "POST", "/gone" if gone else "/new")  # -> * /v2/gone|/v2/new


def client_and_path(prod):
    if prod:
        base, path = "http://a.example.com/v1", "/a"
    else:
        base, path = "http://b.example.com/v2", "/b"
    httpx.Client(base_url=base).get(path)  # -> ?


def one_of_three(version):
    if version != 1:
        if version == 2:
            return API + "/two"
    else:
        return API + "/one"
    return API + "/more"


def versions(prefix):
    requests.get(one_of_three(1))  # -> GET /v2/one
    requests.get(one_of_three(2))  # -> GET /v2/two
    requests.get("http://h.example.com" + prefix + "/x")  # -> ?


def by_default(path):
    if SETTING.startswith("http://orders"):
        return SETTING + path
    return SETTING + "/api" + path


def either_way():
    requests.get(by_default("/z"))  # -> GET /root/z|/root/api/z


class Pair(NamedTuple):
    url: str = "http://localhost/v1"


def paired():
    requests.get(Pair("http://orders/v5").url + "/x")  # -> GET /x


class Reloaded:
    def __init__(self):
        self.base = "http://localhost/v1"

    def load(self):
        self.base = "http://localhost/v2"

    def go(self):
        self.base = "http://localhost/v3"
        self.load()
        requests.get(self.base + "/q")  # -> GET /v1/q|/v2/q|/v3/q


def scheme_apart(url):
    base = f"{url.scheme}://{url.netloc}/a"
    requests.get(urljoin(base, f"/register/{url.x}"))  # -> GET /register/{param}


@dataclass
class Target:
    url: str = "http://localhost/v1"


def made(options):
    requests.get(Target(url="http://orders/v5").url + "/x")  # -> GET /v5/x
    requests.get(Target().url + "/x")  # -> GET /v1/x
    requests.get(Target("http://orders/v5").url + "/x")  # -> GET /x
    requests.get(Target(**options).url + "/x")  # -> GET /x


class Ordered:
    base = "http://localhost/v1"

    def __init__(self):
        self.base = "http://orders"
        self.base += "/v5"

    def go(self):
        requests.get(self.base + "/y")  # -> GET /v5/y
""",
    "app/joining.py": """
def urljoin(*parts):
    return "/".join(part.strip("/") for part in parts)
""",
    "app/held.py": """
import asyncio

import requests
from asgiref.sync import async_to_sync

from app.config import API


def _retry(send, url, **kwargs):
    for _ in range(3):
        return send(url, **kwargs)


def handed(big):
    _retry(requests.post, API + "/jobs")  # -> POST /v2/jobs
    _retry(requests.Session, API + "/session")  # -> ?
    send = requests.put if big else requests.patch
    send(API + "/sized")  # -> * /v2/sized
    _retry(getattr(requests, "delete"), API + "/jobs/1")  # -> DELETE /v2/jobs/1
    _retry(print, API + "/printed")  # -> ?


class Host:
    def record(self, name):
        return {"url": self.address(name), "name": name}

    def address(self, name):
        return f"https://{name}/api"

    def fork(self):
        self.send(self.record("a"))

    def send(self, repo):
        raise NotImplementedError


class Mirror(Host):
    def address(self, name):
        return f"https://{name}/mirror/v2"

    def send(self, repo):
        requests.post(f"{repo['url']}/forks")  # -> ?
        requests.post(repo.get("url") + "/forks")  # -> ?


def of_a_record(row):
    requests.get(f"{row['url']}/rows")  # -> GET /rows
    requests.get(row["base_url"] + "/rows")  # -> GET /rows


def of_records(port, prefix):
    of_a_record({"url": load(), "base_url": load()})
    of_a_record({"url": f"http://localhost:{port}/", "base_url": load()})
    of_a_record({"url": f"http://{prefix}{port}:8000", "base_url": load()})


def visit(row, left):
    requests.get(f"{row['url']}/visit")  # -> ?
    go_on(row, left)


def go_on(row, left):
    requests.get(f"{row['url']}/go-on")  # -> ?
    visit(row, left - 1)


def begin():
    visit({"url": "https://v.example.com/api/v3"}, 3)


def to_and_fro(row):
    requests.get(f"{row['url']}/fro")  # -> GET /fro
    back_again(row["url"])


def back_again(row):
    to_and_fro(row["url"])


class Api:
    def request(self, method, path):
        send = getattr(requests, method.lower())
        return send(API + path)

    def run(self):
        self.request("PUT", "/runs")  # -> PUT /v2/runs


class Queue:
    def run_sync(self, path, body=None):
        return requests.post(API + path, json=body)

    def fetch(self, path):
        return requests.get(API + path)

    def fill(self, pool):
        path = "/own"
        self.run_sync(path, {})  # -> POST /v2/own
        pool.submit(self.fetch, "/fetched")  # -> GET /v2/fetched


class Other:
    def fetch(self, path):
        return requests.delete(API + path)  # -> ?


def two_of_a_name(pool, queue: Queue, other: Other):
    # Which `fetch` gets which path is not stored.
    pool.submit(queue.fetch, "/one")
    pool.submit(other.fetch, "/two")


def of_a_written_verb(kind):
    verb = {"a": "POST", "b": "DELETE"}[kind]
    requests.request(verb, API + "/verb")  # -> * /v2/verb


def with_a_verb():
    of_a_written_verb("a")


def by_table(kind):
    {"a": requests.get, "b": requests.put}[kind](API + "/tables")  # -> * /v2/tables


def never_called(send):
    return send(API + "/never")  # -> ?


async def _load(verb, url):
    return requests.request(verb.upper(), url)


async def elsewhere(pool):
    await asyncio.to_thread(requests.get, API + "/threads")  # -> GET /v2/threads
    async_to_sync(_load)("get", API + "/sync")  # -> GET /v2/sync
    pool.submit(_load, "post", url=API + "/pool")  # -> POST /v2/pool
""",
    "app/held_twice.py": """
import json

import httpx
import requests

from app.config import API
from elsewhere import fetch


def load(path):
    return requests.get(API + path)


def called_and_handed(pool):
    load("/called")  # -> GET /v2/called
    pool.submit(load, "/handed")  # -> GET /v2/handed
    return [load("/one"), pool.submit(load, "/two")]  # -> GET /v2/one|/v2/two


def of_another_object(pool, cache):
    # `cache` has a `load` of its own.
    pool.submit(load, "/in-order")  # -> GET /v2/in-order
    pool.submit(cache.load, "/unknown")


def and_a_callback(url, log):
    log(url)
    return requests.post(url)


def with_a_callback():
    and_a_callback(API + "/logged", print)  # -> POST /v2/logged


def of_another_class(pool, bus, other: Cache):
    first = First()
    bus.on("x", first.fetch)
    pool.submit(other.fetch, "/other")


def of_a_name_used_twice(pool, jobs):
    first = First()
    first.fetch("/again")  # -> GET /v2/again
    for first in jobs:
        pool.submit(first.fetch, "/looped")


def of_a_name_used_again_inside(pool, jobs):
    first = First()
    first.fetch("/outside")  # -> GET /v2/outside
    return [pool.submit(first.fetch, "/inside") for first in jobs]


def of_a_package(pool):
    first = First()
    first.fetch("/of-ours")  # -> GET /v2/of-ours
    pool.submit(fetch, "/of-theirs")


def beside_another_load(pool, text):
    json.loads(text), json.load(text)
    pool.submit(load, "/beside")  # -> GET /v2/beside


class First:
    def fetch(self, path):
        return requests.get(API + path)


class Second:
    def fetch(self, path):
        return requests.delete(API + path)  # -> ?


def one_called_one_handed(pool):
    first, second = First(), Second()
    first.fetch("/first")  # -> GET /v2/first
    pool.submit(second.fetch, "/second")


def _send(send, url):
    return send(url)


def _pass_on(send, url):
    return _send(send, url)


def with_either_library():
    _send(httpx.post, API + "/either")  # -> POST /v2/either
    _send(requests.get, API + "/r")  # -> GET /v2/r
    _pass_on(httpx.put, API + "/deep")  # -> PUT /v2/deep


def with_a_variable():
    send = requests.patch
    _in_turn(send, API + "/in-turn")  # -> PATCH /v2/in-turn


def _in_turn(send, url):
    return send(url)


def _by_name(name, url):
    return getattr(requests, name)(url)


def with_a_name():
    _by_name("Session", API + "/session")  # -> ?
    _by_name("post", API + "/named")  # -> POST /v2/named


class Link:
    def __init__(self, row):
        self.url = row["url"] + "/x"
        requests.get(row["url"] + "/first")  # -> ?

    def copy(self):
        return Link({"url": self.url})


class LinkReadFirst:
    def again(self):
        requests.get(self.url + "/second")  # -> ?

    def __init__(self, row):
        self.url = row["url"] + "/x"
        requests.get(row["url"] + "/first")  # -> ?

    def copy(self):
        return LinkReadFirst({"url": self.url})


HOSTS = {"a": {"url": "http://a:80"}, "b": {"url": "http://b:80"}}


def of_a_kind(kind):
    host = HOSTS[kind]
    requests.get(f"{host['url']}/kind")  # -> GET /kind


def with_a_kind():
    of_a_kind("a")


class Local:
    TEMPLATE = "http://{host}"

    def plain(self):
        return {"url": "http://localhost:1"}

    def deep(self):
        return {"url": "http://localhost:1"}

    def made(self):
        return {"url": self.TEMPLATE.format(host="h")}

    def go(self):
        requests.get(self.plain()["url"] + "/plain")  # -> GET /plain
        requests.get(self.deep()["url"] + "/deep")  # -> ?
        self.ask(self.made())

    def ask(self, row):
        requests.get(f"{row['url']}/made")  # -> ?


class Remote(Local):
    TEMPLATE = "http://{host}/api/v1"

    def plain(self):
        return {"url": "http://localhost:2"}

    def deep(self):
        return {"url": "http://localhost:2/api"}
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


async def test_a_setting_keeps_its_name_beside_its_default(resolved: list[ResolvedCall]) -> None:
    by_path = {c.contract.meta["path"]: c.contract.meta for c in resolved if c.contract}
    keys = ("base_token", "default_base", "host")
    assert [by_path["/v9/x"].get(k) for k in keys] == ["BASE_URL", "/v9", "localhost"]
    # A deployed value would come without the edit, or with a path that `urljoin` drops.
    assert "base_token" not in by_path["/edited"]
    assert by_path["/rooted/{param}"]["base_host_only"] is True
    assert [by_path["/v7/pay"].get(k) for k in keys] == ["BILLING_URL", "/v7", "localhost"]


async def test_a_held_function_keeps_its_own_library(resolved: list[ResolvedCall]) -> None:
    by_path = {c.contract.meta["path"]: c for c in resolved if c.contract}
    assert [by_path[p].library_symbol for p in ("/v2/either", "/v2/r", "/v2/deep")] == [
        "httpx.request",
        "requests.request",
        "httpx.request",
    ]


async def test_the_workspace_store_holds_the_resolved_calls(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo.parent / "other" / ".repowise").mkdir(parents=True)  # a workspace has two repos
    config = WorkspaceConfig(
        version=1, repos=[RepoEntry(path=name, alias=name) for name in ("repo", "other")]
    )
    index = await open_workspace_index(config, repo.parent)
    try:
        store = await run_contract_extraction(config, repo.parent, ["repo"], workspace_index=index)
        monkeypatch.setattr(budget, "MAX_FILE_STEPS", 0)
        cut = await run_contract_extraction(config, repo.parent, ["repo"], workspace_index=index)
    finally:
        await index.close()
    [call] = [c for c in store.contracts if c.contract_id == "http::GET::/api/v1/projects/all"]
    assert (call.file_path, call.origin, call.meta["hops"]) == ("app/uses_helper.py", "dataflow", 2)
    assert "library_calls_cut_short" not in store.extraction_stats["repo"]
    assert cut.extraction_stats["repo"]["library_calls_cut_short"] > 0
    assert not [c for c in cut.contracts if c.origin == "dataflow" and "hops" in c.meta]


def test_a_statement_too_deep_to_read_leaves_the_file_unread() -> None:
    assert read_python("a.py", "x = " + " + ".join(["'a'"] * 5000)) is None
    assert read_python("a.py", "x = 0x" + "f" * 5000) is None


def test_a_settings_class_names_its_settings_with_its_prefix() -> None:
    module = read_python(
        "settings.py",
        """
class Plain(BaseSettings):
    url: str = "/a"
    renamed: str = Field("/b", validation_alias="OTHER_URL")
    unread: str = Field("/c", alias=NAME)

class App(BaseSettings):
    model_config = {"env_prefix": "APP_"}
    url: str = "/a"

class Child(App):
    url: str = "/a"

class Computed(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=PREFIX)
    url: str = "/a"

class Elsewhere(CommonSettings):
    url: str = "/a"
""",
    )
    assert module is not None
    named = {
        (cls.name, name): given.value.args[0].text if isinstance(given.value, Call) else None
        for cls in module.classes.values()
        for name, [given] in cls.fields.items()
        if name != "model_config"
    }
    assert named == {
        ("Plain", "url"): "URL",
        ("Plain", "renamed"): "OTHER_URL",
        ("Plain", "unread"): None,
        ("App", "url"): "APP_URL",
        ("Child", "url"): "APP_URL",
        ("Computed", "url"): None,
        ("Elsewhere", "url"): None,
    }


async def test_many_subclasses_do_not_use_up_the_steps_of_a_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = "\n".join(
        [
            "import requests",
            "class Api:",
            "    base = 'https://api.example.com/v1'",
            "    def go(self):",
            "        requests.get(self.base + '/x')",
            *(f"class M{i}(Api): pass" for i in range(60)),
            "class Last(Api):",
            "    base = 'https://api.example.com/v2'",
        ]
    )
    (tmp_path / "api.py").write_text(source, encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("requests\n", encoding="utf-8")
    await index_repo_full(tmp_path)
    monkeypatch.setattr(values, "_MAX_STEPS", 40)
    index = await open_repo_index("repo", tmp_path)
    assert index is not None
    try:
        [call] = await resolve_library_calls("repo", index, {"api.py": source})
    finally:
        await index.close()
    assert call.contract is not None
    assert call.contract.meta["path"] == "/x"  # not `/v1/x`: `Last` has another base


async def test_a_file_or_a_call_that_fails_costs_no_other_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    call = "import requests\n\n\ndef {}():\n    requests.get('https://api.example.com/{}')\n"
    files = {
        "bad.py": call.format("a", "a"),
        "b.py": call.format("odd", "b") + call.format("c", "c"),
    }
    for path, source in {**files, "requirements.txt": "requests\n"}.items():
        (tmp_path / path).write_text(source, encoding="utf-8")
    await index_repo_full(tmp_path)
    texts = values.Values.texts

    def read(path: str, source: str) -> Module | None:
        return read_python(path, source) if path != "bad.py" else 1 / 0  # type: ignore[return-value]

    def fail(self: values.Values, expr: Expr, frame: values.Frame) -> list[Template]:
        return texts(self, expr, frame) if frame.fn.name != "odd" else 1 / 0  # type: ignore[return-value]

    monkeypatch.setattr(project, "read_python", read)
    monkeypatch.setattr(values.Values, "texts", fail)
    index = await open_repo_index("repo", tmp_path)
    assert index is not None
    try:
        resolved = await resolve_library_calls("repo", index, files)
    finally:
        await index.close()
    assert [c.contract and c.contract.contract_id for c in resolved] == ["http::GET::/c"]
    logged = [
        r.getMessage() for r in caplog.records if r.name == "repowise.workspace.library_calls"
    ]
    assert any("bad.py" in m for m in logged) and any("b.py:5" in m for m in logged)


async def _resolve_within(
    steps: int, repo: Path, files: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> list[ResolvedCall]:
    monkeypatch.setattr(budget, "MAX_FILE_STEPS", steps)
    index = await open_repo_index("repo", repo)
    assert index is not None
    try:
        return await resolve_library_calls("repo", index, files)
    finally:
        await index.close()


async def test_a_file_that_takes_too_many_steps_leaves_every_call_of_the_repo_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "big.py": """import requests

API = "https://a.example.com/api"


def fetch(path):
    if path.startswith("/"):
        requests.get(API + path)
    else:
        requests.get(API + "/" + path)


def save(path, new):
    if new:
        requests.post(API + path)
    else:
        requests.put(API + path)


def go():
    fetch("users/all")
    save("/orders", None)
""",
        "small.py": """import requests


def f():
    requests.get("https://a.example.com/y")
""",
        "near.py": """import requests

import far


def near(path):
    if path.startswith("/"):
        requests.get("https://a.example.com/api" + path)
    else:
        far.far(path)


def go():
    near("teams/all")
""",
        "far.py": """import requests


def far(path):
    requests.get("https://a.example.com/api/" + path)
"""
        + "".join(
            f"    requests.get('https://a.example.com/{i}/' + str(path) + '/x')\n" for i in range(9)
        ),
    }
    for path, source in {**files, "requirements.txt": "requests\n"}.items():
        (tmp_path / path).write_text(source, encoding="utf-8")
    await index_repo_full(tmp_path)
    whole = {"http::GET::/y", "http::GET::/api/users/all", "http::*::/api/orders"}
    whole |= {"http::GET::/api/teams/all", *(f"http::GET::/{i}/teams/all/x" for i in range(9))}
    seen = set()
    for steps in (*range(0, 150, 3), 500_000):
        resolved = await _resolve_within(steps, tmp_path, files, monkeypatch)
        rows = {c.contract.contract_id for c in resolved if c.contract is not None}
        cut = [(c.file_path, c.library_symbol) for c in resolved if c.cut_short]
        # `near.py` without `far.py` would show `/apiteams/all`.
        assert (rows, len(cut)) in ((whole, 0), (set(), 16))
        seen.add(bool(cut))
    assert rows == whole and seen == {True, False}


async def test_a_client_made_in_many_places_is_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = """import requests


class Api:
    def __init__(self, base):
        self.base = base

    def _get(self, path):
        return requests.get(self.base + path)
"""
    client += "".join(f"\n    def m{i}(self):\n        self._get('/r{i}')\n" for i in range(40))
    uses = "".join(
        f"\n\ndef v{i}():\n    Api('https://a.example.com/v1').m{i}()\n" for i in range(40)
    )
    # A helper in a vendored file is followed as any other is.
    files = {
        "third_party/client.py": client,
        "app.py": f"from third_party.client import Api\n{uses}",
    }
    (tmp_path / "third_party").mkdir()
    for path, source in {**files, "requirements.txt": "requests\n"}.items():
        (tmp_path / path).write_text(source, encoding="utf-8")
    await index_repo_full(tmp_path)
    resolved = await _resolve_within(1000, tmp_path, files, monkeypatch)
    rows = {c.contract.contract_id for c in resolved if c.contract is not None}
    assert rows == {f"http::GET::/v1/r{i}" for i in range(40)}


async def test_looking_through_the_values_of_a_name_takes_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ways = "".join(
        f"    if n == {i}:\n        url = 'https://a.example.com/{i}'\n        requests.get(url)\n"
        for i in range(60)
    )
    files = {"a.py": f"import requests\n\n\ndef f(n):\n    url = 'https://a.example.com/q'\n{ways}"}
    (tmp_path / "a.py").write_text(files["a.py"], encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("requests\n", encoding="utf-8")
    await index_repo_full(tmp_path)
    # Without the 61 values that each call looks through, 400 steps would do.
    for steps, is_cut in ((400, True), (500_000, False)):
        resolved = await _resolve_within(steps, tmp_path, files, monkeypatch)
        assert len(resolved) == 60
        assert {c.cut_short for c in resolved} == {is_cut}


async def test_each_caller_that_is_looked_at_takes_a_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sends = "".join(f"    requests.get(base + '/{i}')\n" for i in range(40))
    callers = "".join(f"\n\ndef g{i}():\n    f('https://a.example.com')\n" for i in range(40))
    files = {"a.py": f"import requests\n\n\ndef f(base):\n{sends}{callers}"}
    (tmp_path / "a.py").write_text(files["a.py"], encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("requests\n", encoding="utf-8")
    await index_repo_full(tmp_path)
    # 40 requests look at 40 callers each.
    resolved = await _resolve_within(1600, tmp_path, files, monkeypatch)
    assert {c.cut_short for c in resolved} == {True}
    resolved = await _resolve_within(500_000, tmp_path, files, monkeypatch)
    assert {c.cut_short for c in resolved} == {False}


async def test_each_function_a_caller_can_reach_takes_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = "".join(f"def u{i}():\n    return 'https://a.example.com/{i}'\n\n\n" for i in range(160))
    sent = "".join(f"    requests.get(u{i}())\n" for i in range(160))
    files = {"a.py": f"import requests\n\n\n{made}def f():\n{sent}"}
    (tmp_path / "a.py").write_text(files["a.py"], encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("requests\n", encoding="utf-8")
    await index_repo_full(tmp_path)
    # Each call is looked up among the 160 functions `f` calls. Without that, 1,600 steps would do.
    for steps, is_cut in ((2400, True), (500_000, False)):
        resolved = await _resolve_within(steps, tmp_path, files, monkeypatch)
        assert len(resolved) == 160
        assert {c.cut_short for c in resolved} == {is_cut}


def test_the_smallest_lookup_takes_a_step(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(budget, "MAX_FILE_STEPS", 3)
    left, fn = budget.Budget(), Function("a.py", "f")
    for _ in range(3):
        assert left.reaching(fn, "url", 1) == ([], False)
    with pytest.raises(budget.OutOfStepsError):
        left.reaching(fn, "url", 1)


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
        # One of two readings of the line completes the row, and both are sent.
        (["/users"], ["/v1/users", "/users"], ["/v1/users", "/users"]),
        (["/users"], ["/v1/users", "/orders"], ["/v1/users", "/orders"]),
        (["/v1/users", "/users"], ["/v1/users"], ["/v1/users"]),
    ],
)
def test_a_call_read_twice_keeps_one_reading(
    read: list[str], known: list[str], kept: list[str]
) -> None:
    rows = with_resolved_calls([_call(p, 4) for p in read], [_resolved(p, (3, 5)) for p in known])
    assert [c.contract_id.rpartition("::")[2] for c in rows] == kept


def test_two_calls_on_one_line_each_keep_a_reading() -> None:
    read = [_call(p, 4) for p in ("/users", "/orders")]
    known = [_resolved(p, (4, 4)) for p in ("/v1/users", "/orders")]
    for rows in (read, read[::-1]):
        ids = [c.contract_id.rpartition("::")[2] for c in with_resolved_calls(rows, known)]
        assert ids == ["/orders", "/v1/users"]

    row, other = _call("/users", 4), _resolved("/v1/users", (4, 4))
    row.meta["host"], other.contract.meta["host"] = "a.example.com", "b.example.com"
    assert with_resolved_calls([row], [other]) == [row]


def test_a_route_on_the_same_line_is_not_a_reading_of_the_call() -> None:
    rows = with_resolved_calls([_call("/users", 3, role="provider")], [_resolved("/users", (3, 3))])
    assert [c.role for c in rows] == ["provider", "consumer"]


def test_a_call_with_another_verb_inside_a_call_keeps_its_row() -> None:
    rows = with_resolved_calls([_call("/users", 4, verb="POST")], [_resolved("/v1/users", (3, 5))])
    assert {c.contract_id for c in rows} == {"http::POST::/users", "http::GET::/v1/users"}
