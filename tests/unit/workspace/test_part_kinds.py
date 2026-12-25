"""What kind of part each box of the system map is, and when it stays a plain service."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from repowise.core.build_units.services import RepoServices
from repowise.core.entries.by_service import ServiceStarts
from repowise.core.entries.model import (
    API,
    CLI,
    CONSUMER,
    KINDS,
    PROGRAM,
    ROUTE,
    TOOL,
    UI_PAGE,
    Entry,
    EntryList,
)
from repowise.core.entries.store import save_entries
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.contracts import Contract, ContractStore
from repowise.core.workspace.cross_repo import CrossRepoOverlay
from repowise.core.workspace.part_kinds import PART_KINDS, code_kinds, own_code_kinds, store_kind
from repowise.core.workspace.registry import open_repo_db
from repowise.core.workspace.repo_index import load_services_by_repo, load_starts_by_repo
from repowise.core.workspace.run_view import build_run_view, read_run_view, visible_run_view
from repowise.core.workspace.service_names import build_service_name_map
from repowise.core.workspace.service_names.images import HOLDS, IMAGE_KINDS
from repowise.core.workspace.service_names.images import TOOL as TOOL_IMAGE
from repowise.core.workspace.system_graph import run_system_graph_build

from ._repo_index import _REPO_ID, make_repo_index, store_units

SERVICES = {"shop": RepoServices(("api", "lib", "part"))}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _starts(*kinds: str, **over: bool) -> ServiceStarts:
    return ServiceStarts(frozenset(kinds), **over)


def _contract(cid: str, role: str, file: str = "part/main.go", service: str = "part") -> Contract:
    kind = cid.split("::", 1)[0]
    return Contract("shop", cid, kind, role, file, "f", 0.9, service=service)


def _store(root: Path, files: dict[str, str], *contracts: Contract) -> ContractStore:
    _write(root, files)
    names = build_service_name_map({"shop": root / "shop"}, root, SERVICES)
    return ContractStore(contracts=list(contracts), service_names=names.to_dict())


def _kind(
    root: Path,
    starts: ServiceStarts | None,
    *contracts: Contract,
    files: dict[str, str] | None = None,
    shipped: bool = False,
) -> str:
    store = _store(root, files or {}, *contracts)
    by_repo = {"shop": {"part"}} if shipped else {}
    known = {"shop": {"part": starts}} if starts else {}
    return code_kinds(store, SERVICES, by_repo, known).get(("shop", "part"), "service")


ROUTE_IN_GO = _contract("http::GET::/a", "provider")
ROUTE_IN_TS = _contract("http::GET::/a", "provider", "part/app/api/a/route.ts")
READS = _contract("topic::orders", "consumer")
READS_A_TYPE_OF_ANOTHER_REPO = _contract("topic::shared.order", "consumer")
READS_A_TYPE_OF_ANOTHER_REPO.meta["broker"] = "masstransit"
COMMAND = _starts(PROGRAM, CLI, is_command=True)
CRON = """apiVersion: batch/v1
kind: CronJob
metadata: {name: part}
spec:
  schedule: '0 3 * * *'
  jobTemplate: {spec: {template: {spec: {containers: [{name: part, image: part}]}}}}
"""
BUILT = {
    "shop/part/Dockerfile": 'FROM golang\nCMD ["run"]\n',
    "shop/part/main.go": "package main\n",
}
RUN = {**BUILT, "shop/compose.yml": "services:\n  part: {build: part}\n"}
RUN_ON_PORT = {**BUILT, "shop/compose.yml": "services:\n  part: {build: part, ports: ['80:80']}\n"}


@pytest.mark.parametrize(
    ("kind", "starts", "contracts", "over"),
    [
        ("frontend", _starts(UI_PAGE), (), {}),
        ("frontend", _starts(UI_PAGE, ROUTE), (ROUTE_IN_TS,), {}),
        ("frontend", _starts(PROGRAM, in_browser=True), (), {"files": RUN_ON_PORT}),
        ("cli", COMMAND, (), {}),
        ("library", _starts(), (), {"shipped": True}),
        ("library", _starts(API), (), {"shipped": True}),
        ("plugin", _starts(PROGRAM, CLI, is_plugin=True), (), {}),
        ("worker", _starts(PROGRAM), (READS,), {"files": RUN}),
        ("worker", _starts(PROGRAM, CONSUMER), (), {"files": RUN}),
    ],
)
def test_evidence_that_stands_alone_gives_the_kind(
    tmp_path: Path, kind: str, starts: ServiceStarts, contracts: Any, over: dict[str, Any]
) -> None:
    assert _kind(tmp_path, starts, *contracts, **over) == kind


@pytest.mark.parametrize(
    ("starts", "contracts", "over"),
    [
        (None, (), {"files": {**BUILT, "shop/k8s/cron.yaml": CRON}}),
        (None, (), {"shipped": True}),  # an index that does not say what starts the code
        (_starts(), (), {}),
        (_starts(PROGRAM), (), {}),
        (_starts(API), (), {}),  # nothing here uses it
        (_starts(PROGRAM), (), {"shipped": True}),  # a library that can run too
        (_starts(), (ROUTE_IN_GO,), {"shipped": True}),
        (_starts(), (), {"shipped": True, "files": RUN}),
        (_starts(UI_PAGE), (ROUTE_IN_GO,), {}),  # pages and a server in one folder
        (_starts(PROGRAM, in_browser=True), (ROUTE_IN_TS,), {}),
        (_starts(PROGRAM, CLI), (), {}),  # a script that takes arguments
        (_starts(PROGRAM, is_command=True), (), {}),  # it may start a server
        (_starts(PROGRAM, CLI, ROUTE, is_command=True), (), {}),
        (_starts(PROGRAM, CLI, TOOL, is_command=True), (), {}),
        (COMMAND, (READS,), {}),
        (COMMAND, (), {"files": BUILT}),
        (_starts(PROGRAM), (READS_A_TYPE_OF_ANOTHER_REPO,), {"files": RUN}),
        (_starts(PROGRAM), (READS,), {}),  # nothing says it has no port
        (_starts(PROGRAM), (READS,), {"files": RUN_ON_PORT}),
        (_starts(PROGRAM), (READS, ROUTE_IN_GO), {"files": RUN}),
        (_starts(is_plugin=True), (ROUTE_IN_GO,), {}),
        (_starts(is_plugin=True), (), {"shipped": True}),
    ],
)
def test_missing_or_conflicting_evidence_leaves_a_service(
    tmp_path: Path, starts: ServiceStarts | None, contracts: Any, over: dict[str, Any]
) -> None:
    assert _kind(tmp_path, starts, *contracts, **over) == "service"


@pytest.mark.parametrize(("contracts", "kind"), [((), "job"), ((ROUTE_IN_GO,), "service")])
def test_a_program_only_a_schedule_starts_is_a_job(
    tmp_path: Path, contracts: Any, kind: str
) -> None:
    files = {**BUILT, "shop/k8s/cron.yaml": CRON}
    assert _kind(tmp_path, _starts(PROGRAM), *contracts, files=files) == kind


def test_a_service_of_two_programs_has_no_kind(tmp_path: Path) -> None:
    compose = "services:\n  a: {build: part, command: run a}\n  b: {build: part, command: run b}\n"
    files = {**BUILT, "shop/compose.yml": compose}
    assert _kind(tmp_path, _starts(PROGRAM), READS, files=files) == "service"


def test_the_graph_s_kind_of_a_part_tells_of_no_other_repo(tmp_path: Path) -> None:
    """A reader may see ``shop`` and not ``ops``, which deploys two parts of it."""
    compose = "services:\n  part: {image: part}\n  lib: {image: lib, ports: ['80:80']}\n"
    _write(tmp_path, {"shop/part/main.go": "", "shop/lib/main.go": "", "ops/compose.yml": compose})
    services = {**SERVICES, "ops": RepoServices(())}
    names = build_service_name_map({r: tmp_path / r for r in ("shop", "ops")}, tmp_path, services)
    store = ContractStore(contracts=[READS], service_names=names.to_dict())
    starts = {"shop": {"part": _starts(PROGRAM), "lib": COMMAND, "api": COMMAND}}
    assert code_kinds(store, services, {}, starts) == {
        ("shop", "part"): "worker",
        ("shop", "api"): "cli",
    }
    # ``ops`` alone says that ``part`` stays up, and it speaks against ``lib`` being a command.
    assert own_code_kinds(store, services, {}, starts) == {("shop", "api"): "cli"}
    # The run view leaves out what ``ops`` deploys.
    view = build_run_view(
        store, services, {}, ["shop", "ops"], code_kinds(store, services, {}, starts)
    )
    assert {n["name"]: n["part_kind"] for n in view["nodes"]}["part"] == "worker"
    shown = visible_run_view(view, ["shop"])["nodes"]
    assert {"part", "lib"}.isdisjoint(n["name"] for n in shown)


ROUTES = (
    "spring:\n  cloud:\n    gateway:\n      routes:\n"
    "        - {id: a, uri: 'http://api:80', predicates: [Path=/a/**]}\n"
    "        - {id: b, uri: 'http://TARGET:80', predicates: [Path=/b/**]}\n"
)
ROUTED = {
    "shop/part/Main.java": "",
    "shop/api/main.go": "",
    "shop/lib/main.go": "",
    "shop/compose.yml": (
        "services:\n  part: {build: part, ports: ['80:80']}\n"
        "  api: {build: api}\n  lib: {build: lib}\n"
    ),
}


@pytest.mark.parametrize(("target", "kind"), [("lib", "gateway"), ("api", "service")])
def test_a_gateway_forwards_to_two_programs(tmp_path: Path, target: str, kind: str) -> None:
    config = {"shop/part/src/main/resources/application.yml": ROUTES.replace("TARGET", target)}
    assert _kind(tmp_path, _starts(PROGRAM), files={**ROUTED, **config}) == kind


def test_a_gateway_that_may_be_a_web_app_is_a_service(tmp_path: Path) -> None:
    """Its code does not say that it is no web app."""
    config = {"shop/part/src/main/resources/application.yml": ROUTES.replace("TARGET", "lib")}
    assert _kind(tmp_path, None, files={**ROUTED, **config}) == "service"
    view = build_run_view(_store(tmp_path, {}), SERVICES, {}, ["shop"], {})
    gateway = next(n for n in view["nodes"] if n["name"] == "part")
    assert (gateway["kind"], gateway["part_kind"]) == ("gateway", "service")


@pytest.mark.parametrize(
    ("starts", "contracts", "kind"),
    [
        (_starts(PROGRAM, in_browser=True), (), "frontend"),
        (_starts(UI_PAGE), (), "frontend"),
        (_starts(UI_PAGE), (ROUTE_IN_GO,), "service"),
    ],
)
def test_a_web_app_that_forwards_calls_is_a_web_app(
    tmp_path: Path, starts: ServiceStarts, contracts: Any, kind: str
) -> None:
    config = {"shop/part/src/main/resources/application.yml": ROUTES.replace("TARGET", "lib")}
    store = _store(tmp_path, {**ROUTED, **config}, *contracts)
    kinds = code_kinds(store, SERVICES, {}, {"shop": {"part": starts}})
    view = build_run_view(store, SERVICES, {}, ["shop"], kinds)
    part = next(n for n in view["nodes"] if n["name"] == "part")
    assert (part["kind"], part["part_kind"]) == ("gateway", kind)


def test_a_store_is_what_its_product_holds() -> None:
    assert {n for n, k in IMAGE_KINDS.items() if k != TOOL_IMAGE} - set(HOLDS) == {
        "minio",
        "zookeeper",
    }
    assert set(HOLDS.values()) <= set(PART_KINDS)
    assert store_kind("postgres") == "database"
    assert store_kind("redis") == "cache"
    assert store_kind("redis", carries_jobs=True) == "store"
    assert store_kind("minio") == "store"


def test_the_run_view_says_the_kind_of_each_part(tmp_path: Path) -> None:
    compose = """services:
  part:
    build: part
    ports: ['80:80']
    environment: {CACHE_URL: 'redis://sessions:6379', CELERY_BROKER_URL: 'redis://jobs:6379'}
  mailer: {build: api, command: run mail-worker}
  api: {build: api, ports: ['81:80']}
  lib: {build: lib}
  sessions: {image: redis}
  jobs: {image: redis}
  events: {image: rabbitmq}
  db: {image: postgres}
"""
    files = {f"shop/{n}/main.go": "package main\n" for n in ("api", "lib", "part")}
    calls = _contract("http::GET::/v1", "consumer")
    calls.meta.update(host="api.stripe.com", external=True)
    store = _store(tmp_path, {**files, "shop/compose.yml": compose}, READS, calls)
    kinds = {("shop", "part"): "frontend", ("shop", "api"): "cli"}
    view = build_run_view(store, SERVICES, {}, ["shop"], kinds)
    assert {n["name"]: n["part_kind"] for n in view["nodes"]} == {
        "part": "frontend",
        "mailer": "worker",
        "api": "service",  # one of two programs of its service
        "lib": "service",
        "sessions": "cache",
        "jobs": "store",
        "events": "queue",
        "db": "database",
        "orders": "queue",
        "api.stripe.com": "external",
    }


def test_a_job_with_a_store_s_image_is_no_store(tmp_path: Path) -> None:
    job = """apiVersion: batch/v1
kind: Job
metadata:
  name: fill-db
spec:
  template:
    spec:
      containers:
        - name: fill
          image: postgres:18
          command: [psql]
"""
    store = _store(tmp_path, {"shop/k8s/job.yaml": job, "shop/part/main.go": "package main\n"})
    assert store.service_names["workloads"]
    assert build_run_view(store, SERVICES, {}, ["shop"])["nodes"] == []


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("gunicorn --workers 4 app", "service"),
        ("gunicorn app -w $WORKER_COUNT --worker-connections $WORKER_CONNECTIONS", "service"),
        ("gunicorn app --timeout=${WORKER_TIMEOUT}", "service"),
        ('gunicorn app -w "$WORKER_COUNT"', "service"),
        ("server -workers 4", "service"),
        ("server --max-workers=4", "service"),
        ("gunicorn -w ${GUNICORN_WORKERS:-3} app", "service"),
        ("gunicorn app -k uvicorn.workers.UvicornWorker", "service"),
        ("gunicorn app --worker-class=uvicorn_worker.UvicornWorker", "service"),
        ("python email-workers.py", "worker"),
        ("${WORKER_CMD:-celery -A app worker}", "worker"),
        ("$CELERY_CMD", "worker"),
        ('sh -c "${CMD:-celery -A app worker}"', "worker"),
        ("celery -A $APP worker", "worker"),
        ("celery -A app worker", "worker"),
    ],
)
def test_a_server_that_starts_workers_is_no_worker(tmp_path: Path, command: str, kind: str) -> None:
    files = {"shop/part/main.py": "", "shop/part/Procfile": f"web: {command}\n"}
    [node] = build_run_view(_store(tmp_path, files), SERVICES, {}, ["shop"])["nodes"]
    assert node["part_kind"] == kind


def test_a_reader_is_not_told_that_a_hidden_repo_takes_jobs_from_a_store(tmp_path: Path) -> None:
    compose = "services:\n  part: {build: part}\n  jobs: {image: redis}\n"
    runner = (
        "services:\n  runner:\n    build: .\n"
        "    environment: {CELERY_BROKER_URL: 'redis://jobs:6379'}\n"
    )
    files = {"shop/part/main.go": "", "shop/compose.yml": compose, "ops/compose.yml": runner}
    _write(tmp_path, {**files, "ops/main.go": ""})
    services = {**SERVICES, "ops": RepoServices(())}
    repos = {r: tmp_path / r for r in ("shop", "ops")}
    names = build_service_name_map(repos, tmp_path, services)
    view = build_run_view(ContractStore(service_names=names.to_dict()), services, {}, [*repos])

    def jobs(shown: dict[str, Any]) -> str:
        return next(n["part_kind"] for n in shown["nodes"] if n["name"] == "jobs")

    assert (jobs(view), jobs(visible_run_view(view, ["shop"]))) == ("store", "cache")


def test_a_reader_who_sees_one_target_is_not_told_of_a_gateway() -> None:
    node = {
        "id": "a", "kind": "app", "part_kind": "gateway", "name": "a", "repo": "a", "repos": ["a"],
        "path": "", "basis": "deploy_file", "detail": {}, "root_file": False,
        "evidence": [{"repo": "a", "file": "f", "line": None, "says": "x", "says_own": None}],
    }  # fmt: skip
    view = {"repos": ["a", "b"], "nodes": [node], "edges": [], "notes": []}
    assert visible_run_view(view, ["a"])["nodes"][0]["part_kind"] == "service"


# -- from a stored index -----------------------------------------------------

MONOREPO = {
    "cli/pyproject.toml": '[project]\nname = "cli"\n[project.scripts]\nshop = "shop:main"\n',
    "cli/shop.py": "",
    "embed/package.json": '{"name": "embed", "exports": "./mount.js"}',
    "embed/mount.js": "",
    "ext/package.json": '{"name": "ext", "engines": {"vscode": "^1.90.0"}}',
    "ext/extension.ts": "",
    "hook/pyproject.toml": '[project]\nname = "hook"\n[project.entry-points."host"]\na = "a:b"\n',
    "hook/a.py": "",
    "both/pyproject.toml": '[project]\nname = "both"\n[project.entry-points."host"]\na = "a:b"\n',
    "both/setup.cfg": "[options.entry_points]\nconsole_scripts =\n    both = a:b\n",
    "both/a.py": "",
    "kit/package.json": '{"name": "kit"}',
    "kit/dialog.tsx": "",
    "kit/index.ts": "",
    "package.json": '{"name": "shop", "workspaces": ["*"]}',
    "modal/package.json": '{"name": "modal"}',
    "modal/index.ts": "",
    "page/package.json": '{"name": "page"}',
    "page/src/index.js": "",
    "site/package.json": '{"name": "site", "dependencies": {"kit": "*"}}',
    "site/index.html": "",
    "site/main.ts": "",
    "ssr/package.json": '{"name": "ssr"}',
    "ssr/render.js": "",
}
IMPORTS = [
    ("embed/mount.js", "external:react-dom/client"),
    ("kit/dialog.tsx", "external:react-dom"),
    ("kit/index.ts", "kit/dialog.tsx"),
    ("modal/index.ts", "external:react-dom"),
    ("page/src/index.js", "external:react-dom/client"),
    ("site/index.html", "site/main.ts"),
    ("site/main.ts", "kit/index.ts"),
    ("ssr/render.js", "external:react-dom/server"),
]


def _program(service: str, file: str, source: str = "") -> Entry:
    return Entry(file, PROGRAM, file, source or file, service, file)


ENTRIES = (
    _program("cli", "cli/shop.py", "cli/pyproject.toml"),
    Entry("cli/shop.py", CLI, "shop sync", "cli/shop.py:3", "cli", "cli/shop.py"),
    _program("site", "site/main.ts"),
)


async def _index(repo: Path, entries: tuple[Entry, ...] | None) -> None:
    index = await make_repo_index(repo, {}, graph_edges=[(a, b, "imports") for a, b in IMPORTS])
    await index.close()
    await store_units(repo)
    if entries is None:
        return
    engine, session_factory = await open_repo_db(repo)
    async with session_factory() as session:
        counts = {k: sum(e.kind == k for e in entries) for k in KINDS}
        await save_entries(session, _REPO_ID, EntryList(entries, counts))
        await session.commit()
    await engine.dispose()


async def _graph_kinds(root: Path, contracts: list[Contract]) -> dict[str, str]:
    overlay = CrossRepoOverlay()
    config = WorkspaceConfig(repos=[RepoEntry(path=r, alias=r) for r in ("shop", "other")])
    graph = await run_system_graph_build(config, root, ContractStore(contracts=contracts), overlay)
    return {n.id: n.kind for n in graph.nodes if n.repo == "shop"}


NODES = [
    _contract("data::t", "consumer", f"{service}/x", service)
    for service in ("both", "cli", "embed", "ext", "hook", "kit", "modal", "page", "site", "ssr")
]


def test_the_system_graph_takes_the_kinds_from_the_stored_index(tmp_path: Path) -> None:
    _write(tmp_path / "shop", MONOREPO)
    asyncio.run(_index(tmp_path / "shop", ENTRIES))
    assert asyncio.run(_graph_kinds(tmp_path, NODES)) == {
        "shop::both": "service",
        "shop::cli": "cli",
        "shop::embed": "service",
        "shop::ext": "plugin",
        "shop::hook": "plugin",
        "shop::kit": "library",
        "shop::modal": "service",
        "shop::page": "frontend",
        "shop::site": "frontend",
        "shop::ssr": "service",
    }


def test_an_index_without_an_entry_list_leaves_every_part_a_service(tmp_path: Path) -> None:
    _write(tmp_path / "shop", MONOREPO)
    asyncio.run(_index(tmp_path / "shop", None))

    async def starts() -> dict[str, Any]:
        repos = {"shop": tmp_path / "shop"}
        return await load_starts_by_repo(repos, await load_services_by_repo(repos))

    assert asyncio.run(starts()) == {}
    assert set(asyncio.run(_graph_kinds(tmp_path, NODES)).values()) == {"service"}


def test_kinds_that_cannot_be_read_do_not_stop_the_graph_or_the_run_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise ValueError("no")

    monkeypatch.setattr("repowise.core.workspace.part_kinds.code_kinds", broken)
    monkeypatch.setattr("repowise.core.workspace.run_view.member.code_kinds", broken)
    shop = _store(tmp_path, {"shop/compose.yml": "services:\n  db: {image: postgres}\n"})
    view = asyncio.run(read_run_view(shop, SERVICES, {"shop": tmp_path / "shop"}))
    assert [n["part_kind"] for n in view["nodes"]] == ["database"]
    assert set(asyncio.run(_graph_kinds(tmp_path, NODES)).values()) == {"service"}
