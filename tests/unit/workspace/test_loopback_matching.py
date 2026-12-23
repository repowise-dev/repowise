"""A call to the local machine does not link to each copy of a scaffolded route file."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.contracts import (
    Contract,
    link_contracts,
    run_contract_extraction,
)
from repowise.core.workspace.origins import ORIGIN_CONFIDENCE, ContractOrigin
from repowise.core.workspace.repo_contracts import (
    repo_contracts_path,
    run_repo_contract_extraction,
)
from repowise.core.workspace.service_names import ServiceNameMap

HOOK = "export const GET = serve({ agents: [support] });\n"


def _http(role: str, path: str, service: str | None, file_path: str, **meta) -> Contract:
    origin = (
        ContractOrigin.ROUTE_REGISTRATION if role == "provider" else ContractOrigin.TYPED_CLIENT
    )
    return Contract(
        repo="shop",
        contract_id=f"http::GET::{path}",
        contract_type="http",
        role=role,
        file_path=file_path,
        symbol_name=path,
        confidence=ORIGIN_CONFIDENCE[origin],
        meta={"method": "GET", "path": path, **meta},
        origin=origin,
        service=service,
    )


def _served_by(
    root: Path,
    files: dict[str, tuple[str | None, str]],
    *,
    host: str | None = "127.0.0.1",
    called: str = "/api/hook",
    declared: str = "/api/hook",
    origin: ContractOrigin = ContractOrigin.ROUTE_REGISTRATION,
    others: Sequence[Contract] = (),
    roots: dict[str, Path] | None = None,
) -> list[str]:
    """Which of *files* (``{path: (service, text)}``) a call from ``runner`` links to."""
    for path, (_service, text) in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    contracts = [_http("provider", declared, service, path) for path, (service, _) in files.items()]
    for c in contracts:
        c.origin = origin
    contracts += others
    contracts.append(_http("consumer", called, "runner", "runner/call.ts", host=host))
    matched = link_contracts(
        contracts, {}, ServiceNameMap(), {"shop": root} if roots is None else roots
    )
    return sorted(link.provider_file for link in matched.links)


COPIES = {f"cli/{name}/app/route.ts": ("cli", HOOK) for name in ("agent", "agent-sdk")}


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
def test_equal_files_of_one_service_serve_no_local_call(tmp_path: Path, host: str) -> None:
    assert _served_by(tmp_path, COPIES, host=host) == []


@pytest.mark.parametrize(
    ("called", "declared"), [("/hook", "/api/hook"), ("/api/hook/7", "/api/hook/{param}")]
)
def test_no_later_pass_links_the_copies(tmp_path: Path, called: str, declared: str) -> None:
    assert _served_by(tmp_path, COPIES, called=called, declared=declared) == []


def test_a_file_that_differs_is_judged_by_its_path(tmp_path: Path) -> None:
    files = {**COPIES, "cli/src/server.ts": ("cli", "app.get('/api/hook', run)\n")}
    assert _served_by(tmp_path, files) == ["cli/src/server.ts"]


@pytest.mark.parametrize("services", [("orders", "users"), (None, None)])
@pytest.mark.parametrize("path", ["/api/hook", "/health"])
def test_two_programs_with_equal_small_files_both_keep_their_link(
    tmp_path: Path, services: tuple[str | None, str | None], path: str
) -> None:
    # Two services, or two folders no manifest marks as one: either may be running.
    files = {
        f"{name}/app/route.ts": (s, HOOK)
        for name, s in zip(("orders", "users"), services, strict=True)
    }
    assert _served_by(tmp_path, files, called=path, declared=path) == sorted(files)


def test_equal_copies_of_a_schema_document_keep_their_link(tmp_path: Path) -> None:
    files = {
        p: ("cli", "openapi: 3.0.0\n") for p in ("cli/openapi.yaml", "cli/public/openapi.yaml")
    }
    assert _served_by(tmp_path, files, origin=ContractOrigin.IDL) == sorted(files)


def test_a_call_only_copies_serve_does_not_reach_another_service(tmp_path: Path) -> None:
    # The candidate pass would drop the /v1 and meet the copies' path.
    contracts = [_http("provider", "/v1/hook", "other", "other/app.ts")]
    assert _served_by(tmp_path, COPIES, others=contracts) == []


@pytest.mark.parametrize("workspace", [True, False])
def test_both_runs_read_the_files_they_compare(tmp_path: Path, workspace: bool) -> None:
    repo = tmp_path / "shop"
    route = "const app = require('express')();\napp.get('/api/hook', run);\n"
    files = {
        "cli/package.json": '{"name": "cli"}',
        "cli/agent/server.js": route,
        "cli/agent-sdk/server.js": route,
        "runner/package.json": '{"name": "runner"}',
        "runner/call.js": "fetch('http://127.0.0.1:4000/api/hook');\n",
    }
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")

    def links() -> int:
        if workspace:
            for alias in ("shop", "empty"):  # A workspace run needs two indexed repos.
                (tmp_path / alias / ".repowise").mkdir(parents=True, exist_ok=True)
            config = WorkspaceConfig(repos=[RepoEntry(path=a, alias=a) for a in ("shop", "empty")])
            store = asyncio.run(run_contract_extraction(config, tmp_path, changed_repos=["shop"]))
            return len(store.contract_links)
        asyncio.run(run_repo_contract_extraction(repo))
        return len(
            json.loads(repo_contracts_path(repo).read_text(encoding="utf-8"))["contract_links"]
        )

    assert links() == 0
    (repo / "cli/agent/server.js").write_text(route + "// runs\n", encoding="utf-8")
    assert links() == 2


def test_without_a_checkout_to_read_every_link_stays(tmp_path: Path) -> None:
    assert _served_by(tmp_path, COPIES, roots={}) == sorted(COPIES)
    assert _served_by(tmp_path, COPIES, roots={"shop": tmp_path / "gone"}) == sorted(COPIES)


def test_a_call_with_no_host_is_judged_as_before(tmp_path: Path) -> None:
    assert _served_by(tmp_path, COPIES, host=None) == sorted(COPIES)
