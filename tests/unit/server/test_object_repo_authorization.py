"""A route authorizes the repository it really uses: the owner of an object loaded
by its own id, each repository of a listing, or the one its body names."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from repowise.core.persistence import crud
from repowise.core.persistence.database import init_db
from repowise.core.persistence.models import (
    DeadCodeFinding,
    GenerationJob,
    Repository,
    WikiSymbol,
)
from repowise.core.persistence.vector_store import InMemoryVectorStore
from repowise.core.providers.embedding.base import MockEmbedder
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.server import auth
from repowise.server.auth import Action, Principal
from repowise.server.routers import mcp, platform, providers, workspace

PAGE_A = "file_page:a.py"
PAGE_B = "file_page:b.py"
BOTH = frozenset(Action)


class GrantAuthorizer:
    """Actions granted per repository id; a call that names no repository passes."""

    def __init__(self, grants: dict[str, frozenset[Action]]) -> None:
        self.grants = grants

    def can_access_repo(self, principal, identifiers, action=Action.READ):
        identifiers = tuple(identifiers)
        return not identifiers or any(action in self.grants.get(i, ()) for i in identifiers)

    def can_use_tool(self, principal, tool, action=Action.READ):
        return True


class AnyCaller:
    authorization_servers: tuple[str, ...] = ()

    def configured(self) -> bool:
        return True

    async def verify_token(self, token: str) -> Principal:
        return Principal(id="sso:ana", kind="sso")

    async def authenticate(self, request) -> Principal:
        return Principal(id="sso:ana", kind="sso")


@pytest.fixture
async def repos(session_factory, tmp_path) -> dict[str, str]:
    ids = {}
    async with session_factory() as session:
        for name, page_id in (("alpha", PAGE_A), ("beta", PAGE_B)):
            path = page_id.split(":", 1)[1]
            root = tmp_path / name
            root.mkdir()
            # Both checkouts hold both files, so the pin route gets to the page.
            for file in ("a.py", "b.py"):
                (root / file).write_text("x = 1\n")
            repo = Repository(name=name, url="", local_path=str(root), default_branch="main")
            session.add(repo)
            await session.flush()
            ids[name] = repo.id
            for content in ("v1", "v2"):
                await crud.upsert_page(
                    session,
                    page_id=page_id,
                    repository_id=repo.id,
                    page_type="file_page",
                    title=path,
                    content=content,
                    target_path=path,
                    source_hash=content,
                    model_name="m",
                    provider_name="p",
                )
        await session.commit()
    return ids


@pytest.fixture
def grant():
    """Select an authorizer that grants exactly the given actions per repository."""

    def _grant(grants: dict[str, frozenset[Action]]) -> None:
        auth.set_authenticator(AnyCaller())
        auth.set_authorizer(GrantAuthorizer(grants))

    yield _grant
    auth.set_authorizer(None)
    auth.set_authenticator(None)


async def _call(client, route: str, page_id: str, repo_id: str | None):
    params = {"repo_id": repo_id} if repo_id else {}
    by_query = {"page_id": page_id, **params}
    if route == "path":
        return await client.get(f"/api/pages/{page_id}", params=params)
    if route == "lookup":
        return await client.get("/api/pages/lookup", params=by_query)
    if route == "versions":
        return await client.get("/api/pages/lookup/versions", params=by_query)
    if route == "notes":
        return await client.patch(
            "/api/pages/lookup/notes", params=by_query, json={"human_notes": "note"}
        )
    with patch("repowise.server.routers.repos._launch_job_task"):
        return await client.post("/api/pages/lookup/regenerate", params=by_query)


ROUTES = ("path", "lookup", "versions", "notes", "regenerate")
WRITES = ("notes", "regenerate")


async def _assert_beta_unchanged(session_factory, beta: str) -> None:
    async with session_factory() as session:
        page = await crud.get_page(session, beta, PAGE_B)
        assert page.human_notes is None and not page.pinned
        assert await session.scalar(select(func.count()).select_from(GenerationJob)) == 0


@pytest.mark.parametrize("route", ROUTES)
async def test_page_of_another_repository_without_repo_id_is_404(
    client, session_factory, repos, grant, route
) -> None:
    grant({repos["alpha"]: BOTH})
    assert (await _call(client, route, PAGE_B, None)).status_code == 404
    await _assert_beta_unchanged(session_factory, repos["beta"])


@pytest.mark.parametrize("route", ROUTES)
async def test_page_of_another_repository_with_repo_id_keeps_its_answer(
    client, session_factory, repos, grant, route
) -> None:
    grant({repos["alpha"]: BOTH})
    assert (await _call(client, route, PAGE_B, repos["alpha"])).status_code == 404
    assert (await _call(client, route, PAGE_B, repos["beta"])).status_code == 403
    await _assert_beta_unchanged(session_factory, repos["beta"])


@pytest.mark.parametrize("route", ROUTES)
async def test_page_of_a_granted_repository_is_served(client, repos, grant, route) -> None:
    grant({repos["alpha"]: BOTH})
    for repo_id in (None, repos["alpha"]):
        assert (await _call(client, route, PAGE_A, repo_id)).status_code in (200, 202)
        if route == "regenerate":
            break  # the first job is still active


@pytest.mark.parametrize("route", ROUTES)
async def test_page_route_asks_for_its_own_action(client, repos, grant, route) -> None:
    grant({repos["alpha"]: BOTH, repos["beta"]: frozenset({Action.READ})})
    expected = 404 if route in WRITES else 200
    assert (await _call(client, route, PAGE_B, None)).status_code == expected


@pytest.mark.parametrize("route", ROUTES)
async def test_missing_page_answers_like_an_unreachable_one(client, repos, grant, route) -> None:
    grant({repos["alpha"]: BOTH})
    missing = await _call(client, route, "file_page:none.py", None)
    unreachable = await _call(client, route, PAGE_B, None)
    assert (missing.status_code, missing.json()) == (unreachable.status_code, unreachable.json())


@pytest.mark.parametrize("route", ROUTES)
async def test_unrestricted_caller_is_served_without_repo_id(client, repos, route) -> None:
    assert (await _call(client, route, PAGE_B, None)).status_code in (200, 202)


async def test_unrestricted_caller_gets_no_versions_for_a_missing_page(client, repos) -> None:
    response = await _call(client, "versions", "file_page:none.py", None)
    assert (response.status_code, response.json()) == (200, [])


async def test_pin_keeps_to_the_repository_in_its_path(
    client, session_factory, repos, grant
) -> None:
    grant({repos["alpha"]: BOTH})
    own = await client.post(f"/api/repos/{repos['alpha']}/files/a.py/pin-doc")
    assert own.status_code == 200
    same_id_as_beta = await client.post(f"/api/repos/{repos['alpha']}/files/b.py/pin-doc")
    assert same_id_as_beta.status_code == 200
    in_beta = await client.post(f"/api/repos/{repos['beta']}/files/b.py/pin-doc")
    assert in_beta.status_code == 403
    await _assert_beta_unchanged(session_factory, repos["beta"])


async def _page_in_both(session_factory, repos) -> None:
    """Give beta a page under the id alpha's page has."""
    async with session_factory() as session:
        for content in ("beta v1", "beta v2"):
            await crud.upsert_page(
                session,
                page_id=PAGE_A,
                repository_id=repos["beta"],
                page_type="file_page",
                title="a.py",
                content=content,
                target_path="a.py",
                source_hash=content,
                model_name="m",
                provider_name="p",
            )
        await session.commit()


async def _notes(session_factory, repos) -> dict[str, str | None]:
    async with session_factory() as session:
        return {n: (await crud.get_page(session, r, PAGE_A)).human_notes for n, r in repos.items()}


@pytest.mark.parametrize("route", ROUTES)
async def test_page_id_two_repositories_hold_answers_409_with_both(
    client, session_factory, repos, route
) -> None:
    await _page_in_both(session_factory, repos)
    response = await _call(client, route, PAGE_A, None)
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert (detail["status"], detail["page_id"]) == ("ambiguous", PAGE_A)
    assert {(c["repository_id"], c["name"]) for c in detail["candidates"]} == {
        (repos["alpha"], "alpha"),
        (repos["beta"], "beta"),
    }
    assert await _notes(session_factory, repos) == {"alpha": None, "beta": None}
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(GenerationJob)) == 0


@pytest.mark.parametrize("route", ROUTES)
async def test_shared_page_id_is_not_ambiguous_to_a_caller_of_one_repository(
    client, session_factory, repos, grant, route
) -> None:
    await _page_in_both(session_factory, repos)
    grant({repos["alpha"]: BOTH})
    response = await _call(client, route, PAGE_A, None)
    assert response.status_code in (200, 202)
    assert repos["beta"] not in response.text and "beta" not in response.text


async def test_ambiguous_answer_names_only_repositories_the_caller_reaches(
    client, session_factory, repos, grant, tmp_path
) -> None:
    await _page_in_both(session_factory, repos)
    async with session_factory() as session:
        gamma = Repository(name="gamma", url="", local_path=str(tmp_path / "g"))
        session.add(gamma)
        await session.commit()
        repos = {**repos, "gamma": gamma.id}
    async with session_factory() as session:
        await crud.upsert_page(
            session,
            page_id=PAGE_A,
            repository_id=repos["gamma"],
            page_type="file_page",
            title="a.py",
            content="gamma",
            target_path="a.py",
            source_hash="g",
            model_name="m",
            provider_name="p",
        )
        await session.commit()
    grant({repos["alpha"]: BOTH, repos["beta"]: BOTH})
    response = await _call(client, "lookup", PAGE_A, None)
    assert response.status_code == 409
    assert {c["name"] for c in response.json()["detail"]["candidates"]} == {"alpha", "beta"}
    assert "gamma" not in response.text and repos["gamma"] not in response.text


@pytest.mark.parametrize("by", ("id", "name"))
async def test_repo_id_picks_the_row_for_reads_and_writes(
    client, session_factory, repos, by
) -> None:
    await _page_in_both(session_factory, repos)
    for name, current, earlier in (("alpha", "v2", "v1"), ("beta", "beta v2", "beta v1")):
        repo_id = repos[name] if by == "id" else name
        for route in ("path", "lookup"):
            body = (await _call(client, route, PAGE_A, repo_id)).json()
            assert (body["repository_id"], body["content"]) == (repos[name], current)
        versions = (await _call(client, "versions", PAGE_A, repo_id)).json()
        assert [v["content"] for v in versions] == [earlier]
    beta = repos["beta"] if by == "id" else "beta"
    assert (await _call(client, "notes", PAGE_A, beta)).json()["human_notes"] == "note"
    assert await _notes(session_factory, repos) == {"alpha": None, "beta": "note"}
    assert (await _call(client, "regenerate", PAGE_A, beta)).status_code == 202
    async with session_factory() as session:
        jobs = (await session.scalars(select(GenerationJob.repository_id))).all()
    assert jobs == [repos["beta"]]


async def test_a_name_two_repositories_share_is_ambiguous(
    client, session_factory, repos, tmp_path
) -> None:
    await _page_in_both(session_factory, repos)
    async with session_factory() as session:
        (await session.get(Repository, repos["beta"])).name = "alpha"
        await session.commit()
    response = await _call(client, "lookup", PAGE_A, "alpha")
    assert response.status_code == 409
    assert len(response.json()["detail"]["candidates"]) == 2


# -- a retired page id: its archive, or the overview it leads to ----------------

RETIRED = "module_page:src/old"
LAYER = "layer_page:layer:analysis"


class DenyAuthorizer(GrantAuthorizer):
    """:class:`GrantAuthorizer` less the repositories denied by id, whatever their name."""

    def __init__(self, grants: dict[str, frozenset[Action]], denied: set[str]) -> None:
        super().__init__(grants)
        self.denied = denied

    def can_access_repo(self, principal, identifiers, action=Action.READ):
        identifiers = tuple(identifiers)
        return not self.denied.intersection(identifiers) and super().can_access_repo(
            principal, identifiers, action
        )


async def _add_page(session, repo_id: str, page_id: str) -> None:
    page_type, target = page_id.split(":", 1)
    await crud.upsert_page(
        session,
        page_id=page_id,
        repository_id=repo_id,
        page_type=page_type,
        title=target,
        content=target,
        target_path=target,
        source_hash="h",
        model_name="m",
        provider_name="p",
    )


async def _retire_in(session_factory, *repo_ids: str) -> None:
    async with session_factory() as session:
        for repo_id in repo_ids:
            await _add_page(session, repo_id, RETIRED)
            await crud.retire_pages(session, repo_id, [RETIRED], "superseded")
        await session.commit()


async def _name_beta_alpha(session_factory, repos) -> None:
    async with session_factory() as session:
        (await session.get(Repository, repos["beta"])).name = "alpha"
        await session.commit()


async def _overview_in_each(session_factory, repos) -> None:
    async with session_factory() as session:
        for name, repo_id in repos.items():
            await _add_page(session, repo_id, f"repo_overview:{name}")
        await session.commit()


@pytest.mark.parametrize("restricted", (False, True))
@pytest.mark.parametrize("route", ("path", "lookup"))
async def test_retired_page_is_named_to_a_caller_that_gives_the_repository_name(
    client, session_factory, repos, grant, route, restricted
) -> None:
    await _retire_in(session_factory, repos["alpha"])
    if restricted:
        grant({"alpha": BOTH})
    response = await _call(client, route, RETIRED, "alpha")
    assert response.status_code == 410
    url = response.json()["detail"]["archive_url"]
    assert url.startswith(f"/api/repos/{repos['alpha']}/pages/retired/")
    archive = await client.get(url)
    assert (archive.status_code, archive.json()["page"]["id"]) == (200, RETIRED)


async def test_retired_page_is_not_named_to_a_caller_that_cannot_reach_it(
    client, session_factory, repos, grant
) -> None:
    await _retire_in(session_factory, repos["beta"])
    grant({"alpha": BOTH})
    for repo_id in ("beta", repos["beta"]):
        assert (await _call(client, "lookup", RETIRED, repo_id)).status_code == 403
    for repo_id in ("alpha", None):
        response = await _call(client, "lookup", RETIRED, repo_id)
        assert (response.status_code, response.json()) == (404, {"detail": "Page not found"})


async def test_retired_page_under_a_shared_name_keeps_to_reachable_repositories(
    client, session_factory, repos, grant
) -> None:
    await _name_beta_alpha(session_factory, repos)
    await _retire_in(session_factory, repos["beta"])
    grant({})
    auth.set_authorizer(DenyAuthorizer({"alpha": BOTH}, {repos["beta"]}))
    response = await _call(client, "lookup", RETIRED, "alpha")
    assert (response.status_code, response.json()) == (404, {"detail": "Page not found"})

    await _retire_in(session_factory, repos["alpha"])
    response = await _call(client, "lookup", RETIRED, "alpha")
    assert response.status_code == 410
    assert repos["alpha"] in response.text and repos["beta"] not in response.text

    grant({"alpha": BOTH})
    response = await _call(client, "lookup", RETIRED, "alpha")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert {c["repository_id"] for c in detail["candidates"]} == set(repos.values())


@pytest.mark.parametrize("route", ("path", "lookup"))
async def test_retired_id_that_leads_to_several_overviews_answers_409(
    client, session_factory, repos, route
) -> None:
    await _overview_in_each(session_factory, repos)
    response = await _call(client, route, LAYER, None)
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert (detail["status"], detail["page_id"]) == ("ambiguous", LAYER)
    assert {(c["repository_id"], c["name"]) for c in detail["candidates"]} == {
        (repos["alpha"], "alpha"),
        (repos["beta"], "beta"),
    }
    for name in repos:
        body = (await _call(client, route, LAYER, name)).json()
        assert (body["id"], body["repository_id"]) == (f"repo_overview:{name}", repos[name])


async def test_overviews_a_caller_cannot_reach_do_not_make_an_id_ambiguous(
    client, session_factory, repos, grant, tmp_path
) -> None:
    async with session_factory() as session:
        gamma = Repository(name="gamma", url="", local_path=str(tmp_path / "g"))
        session.add(gamma)
        await session.commit()
        repos = {**repos, "gamma": gamma.id}
    await _overview_in_each(session_factory, repos)
    grant({repos["alpha"]: BOTH, repos["beta"]: BOTH})
    response = await _call(client, "lookup", LAYER, None)
    assert response.status_code == 409
    assert {c["name"] for c in response.json()["detail"]["candidates"]} == {"alpha", "beta"}
    assert "gamma" not in response.text and repos["gamma"] not in response.text
    grant({repos["alpha"]: BOTH})
    response = await _call(client, "lookup", LAYER, None)
    assert (response.status_code, response.json()["id"]) == (200, "repo_overview:alpha")
    grant({"other": BOTH})
    assert (await _call(client, "lookup", LAYER, None)).status_code == 404


async def _add(session_factory, row) -> str:
    async with session_factory() as session:
        session.add(row)
        await session.commit()
        return row.id


async def test_job_routes_authorize_the_jobs_repository(
    client, session_factory, repos, grant
) -> None:
    jobs = {
        name: await _add(session_factory, GenerationJob(repository_id=rid, status="pending"))
        for name, rid in repos.items()
    }
    grant({repos["alpha"]: BOTH})
    assert (await client.get(f"/api/jobs/{jobs['beta']}")).status_code == 404
    assert (await client.post(f"/api/jobs/{jobs['beta']}/cancel")).status_code == 404
    async with session_factory() as session:
        assert (await crud.get_generation_job(session, jobs["beta"])).status == "pending"
    assert (await client.get(f"/api/jobs/{jobs['alpha']}")).status_code == 200
    assert (await client.post(f"/api/jobs/{jobs['alpha']}/cancel")).status_code == 200


async def test_symbol_route_authorizes_the_symbols_repository(
    client, session_factory, repos, grant
) -> None:
    symbols = {
        name: await _add(
            session_factory,
            WikiSymbol(
                repository_id=rid,
                symbol_id="b.py::f",
                name="f",
                qualified_name="f",
                kind="function",
                file_path="b.py",
                signature="def f()",
                start_line=1,
                end_line=2,
                language="python",
            ),
        )
        for name, rid in repos.items()
    }
    grant({repos["alpha"]: BOTH})
    assert (await client.get(f"/api/symbols/{symbols['beta']}")).status_code == 404
    assert (await client.get(f"/api/symbols/{symbols['alpha']}")).status_code == 200


async def test_dead_code_route_authorizes_the_findings_repository(
    client, session_factory, repos, grant
) -> None:
    findings = {
        name: await _add(
            session_factory,
            DeadCodeFinding(repository_id=rid, kind="unused_export", file_path="b.py"),
        )
        for name, rid in repos.items()
    }
    grant({repos["alpha"]: BOTH, repos["beta"]: frozenset({Action.READ})})
    body = {"status": "resolved"}
    refused = await client.patch(f"/api/dead-code/{findings['beta']}", json=body)
    assert refused.status_code == 404
    async with session_factory() as session:
        assert (await session.get(DeadCodeFinding, findings["beta"])).status == "open"
    served = await client.patch(f"/api/dead-code/{findings['alpha']}", json=body)
    assert served.status_code == 200


# -- listings that name no repository ------------------------------------------


async def test_job_list_keeps_to_reachable_repositories(
    client, session_factory, repos, grant
) -> None:
    own = await _add(
        session_factory, GenerationJob(repository_id=repos["alpha"], status="completed")
    )
    for _ in range(3):  # newer than alpha's job, so a limit applied first would hide it
        await _add(session_factory, GenerationJob(repository_id=repos["beta"], status="completed"))

    assert len((await client.get("/api/jobs")).json()) == 4  # an unrestricted caller
    grant({repos["alpha"]: BOTH})
    listed = await client.get("/api/jobs", params={"limit": 1})
    assert [j["id"] for j in listed.json()] == [own]
    grant({})
    assert (await client.get("/api/jobs")).json() == []


async def test_job_list_reads_a_reachable_workspace_member(client, app, repos, grant) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    await init_db(engine)
    member = async_sessionmaker(engine, expire_on_commit=False)
    gamma = await _add(member, Repository(name="gamma", url="", local_path="/g"))
    job = await _add(member, GenerationJob(repository_id=gamma, status="completed"))
    app.state.workspace_sessions = {gamma: member}

    grant({"gamma": BOTH})  # by its stored name, which only its own database holds
    assert [j["id"] for j in (await client.get("/api/jobs")).json()] == [job]
    grant({repos["alpha"]: BOTH})
    assert (await client.get("/api/jobs")).json() == []
    await engine.dispose()


@pytest.mark.parametrize("search_type", ["fulltext", "semantic"])
async def test_search_keeps_to_reachable_repositories(
    client, app, session_factory, repos, grant, search_type
) -> None:
    async with session_factory() as session:
        for name in ("beta1", "beta2"):
            await crud.upsert_page(
                session,
                page_id=f"file_page:{name}.py",
                repository_id=repos["beta"],
                page_type="file_page",
                title="routing",
                content="routing routing",
                target_path=f"{name}.py",
                source_hash=name,
                model_name="m",
                provider_name="p",
            )
        await session.commit()
    fts = {name: app.state.fts.for_repository(rid) for name, rid in repos.items()}
    await fts["alpha"].index(PAGE_A, "a.py", "some long text about the parser and also routing")
    for name in ("beta1", "beta2"):
        await fts["beta"].index(f"file_page:{name}.py", "routing", "routing routing")
    if search_type == "semantic":
        # Each repository answers from its own store, as with ``repo_id``.
        embedder = MockEmbedder()
        app.state.workspace_vector_stores = {}
        for rid, page_ids in (
            (repos["alpha"], [PAGE_A]),
            (repos["beta"], ["file_page:beta1.py", "file_page:beta2.py"]),
        ):
            store = InMemoryVectorStore(embedder)
            for page_id in page_ids:
                meta = {"title": page_id, "page_type": "file_page", "target_path": page_id}
                await store.embed_and_upsert(page_id, "routing", meta)
                await app.state.vector_store.embed_and_upsert(page_id, "routing", meta)
            app.state.workspace_vector_stores[rid] = store

    async def found(limit: int) -> list[str]:
        params = {"query": "routing", "search_type": search_type, "limit": limit}
        response = await client.get("/api/search", params=params)
        assert response.status_code == 200
        return [r["page_id"] for r in response.json()]

    assert len(await found(10)) == 3  # an unrestricted caller
    grant({repos["alpha"]: BOTH})
    assert await found(1) == [PAGE_A]
    grant({repos["alpha"]: BOTH, repos["beta"]: BOTH})
    assert len(await found(10)) == 3
    assert len(await found(2)) == 2
    grant({})
    assert await found(10) == []


@pytest.mark.parametrize(
    ("broken", "error"),
    [
        (["beta"], OperationalError("q", {}, Exception("malformed"))),
        (["alpha", "beta"], OperationalError("q", {}, Exception("malformed"))),
        (["beta"], RuntimeError("not a store error")),
    ],
    ids=["one store broken", "every store broken", "another error"],
)
async def test_search_skips_a_broken_store_but_not_every_error(
    client, app, repos, grant, monkeypatch, broken, error
) -> None:
    alpha_fts = app.state.fts.for_repository(repos["alpha"])
    await alpha_fts.index(PAGE_A, "a.py", "some long text about routing")
    real = app.state.fts.search
    bad = {repos[name] for name in broken}

    async def search(query, limit=10, repository_id=None):
        if repository_id in bad:
            raise error
        return await real(query, limit=limit, repository_id=repository_id)

    monkeypatch.setattr(app.state.fts, "search", search)
    grant({repos["alpha"]: BOTH, repos["beta"]: BOTH})
    request = client.get("/api/search", params={"query": "routing", "search_type": "fulltext"})
    if len(bad) == 1 and isinstance(error, OperationalError):
        assert [r["page_id"] for r in (await request).json()] == [PAGE_A]
    else:
        with pytest.raises(type(error)):
            await request


# -- a repository named only in the request body -------------------------------


@pytest.fixture
def body_routes(app, monkeypatch):
    """Call a route whose body names the repository; yields the writes it made."""
    app.include_router(mcp.router)
    app.include_router(platform.router)
    writes: list[str] = []
    monkeypatch.setattr(mcp, "set_tool_override", lambda path, tools: writes.append(path))
    monkeypatch.setattr(
        platform,
        "_run_publish",
        lambda path: writes.append(path) or {"outcome": "published", "message": ""},
    )
    monkeypatch.setattr(
        providers, "set_active_provider", lambda *a, repo_path, **kw: writes.append(repo_path)
    )
    monkeypatch.setattr(
        providers, "set_api_key", lambda *a, repo_path=None: writes.append(repo_path)
    )
    return writes


BODY_ROUTES = {
    "mcp_tools": ("PATCH", "/api/mcp/tools", {"tools": None}),
    "publish": ("POST", "/api/platform/publish", {}),
    "active": ("PATCH", "/api/providers/active", {"provider": "mock"}),
    "key": ("POST", "/api/providers/openai/key", {"api_key": "k"}),
}


@pytest.mark.parametrize("route", BODY_ROUTES)
async def test_repository_named_in_the_body_is_authorized(
    client, repos, grant, body_routes, route
) -> None:
    method, url, body = BODY_ROUTES[route]

    async def send(repo: str) -> int:
        return (await client.request(method, url, json={**body, "repo_id": repo})).status_code

    grant({repos["alpha"]: BOTH, repos["beta"]: frozenset({Action.READ})})
    assert await send(repos["beta"]) == 403
    assert await send("no-such-repo") == 403
    assert body_routes == []
    assert await send(repos["alpha"]) in (200, 204)
    assert len(body_routes) == 1
    auth.set_authorizer(None)  # AnyCaller is unrestricted under the built-in authorizer
    assert await send(repos["beta"]) in (200, 204)


@pytest.mark.parametrize("route", ["active", "key"])
async def test_server_wide_provider_write_still_asks_about_no_repository(
    client, repos, grant, body_routes, route
) -> None:
    method, url, body = BODY_ROUTES[route]
    grant({repos["alpha"]: BOTH})
    assert (await client.request(method, url, json=body)).status_code in (200, 204)


# -- routes that change what every repository shares ---------------------------


@pytest.fixture
def shared_routes(app, repos, tmp_path, monkeypatch):
    """Each route's request, on a workspace with the member ``gamma`` not indexed yet."""
    config = WorkspaceConfig(repos=[RepoEntry(path="alpha", alias="alpha")])
    config.repos.append(RepoEntry(path="gamma", alias="gamma"))
    app.include_router(workspace.router)
    app.state.workspace_config = config
    app.state.workspace_root = str(tmp_path)
    app.state.workspace_path_to_repo_id = {str((tmp_path / "alpha").resolve()): repos["alpha"]}
    monkeypatch.setattr(providers, "set_api_key", lambda *a, **kw: None)
    (tmp_path / "beta" / ".git").mkdir()
    again = {"name": "renamed", "local_path": str(tmp_path / "beta"), "index": False}
    return {
        "sync": ("POST", "/api/workspace/sync?repo_alias=none", None, 404),
        "remove": ("DELETE", "/api/workspace/repos/none", None, 404),
        "key": ("DELETE", "/api/providers/openai/key", None, 204),
        "register": ("POST", "/api/repos", again, 201),
    }


@pytest.mark.parametrize("route", ["sync", "remove", "key", "register"])
async def test_a_shared_change_needs_write_access_to_every_repository(
    client, session_factory, repos, grant, shared_routes, route
) -> None:
    method, url, body, served = shared_routes[route]

    async def send() -> int:
        return (await client.request(method, url, json=body)).status_code

    alpha, beta = repos["alpha"], repos["beta"]
    for grants in (
        {alpha: BOTH, "gamma": BOTH},
        {alpha: BOTH, beta: frozenset({Action.READ}), "gamma": BOTH},
        {alpha: BOTH, beta: BOTH},  # the member without an index counts too
    ):
        grant(grants)
        assert await send() == 403
    async with session_factory() as session:
        assert (await crud.get_repository(session, beta)).name == "beta"

    grant({alpha: BOTH, beta: BOTH, "gamma": BOTH})
    assert await send() == served
    auth.set_authorizer(None)  # AnyCaller is unrestricted under the built-in authorizer
    assert await send() == served


async def test_a_registered_path_is_recognized_in_another_spelling(
    client, session_factory, repos, grant, tmp_path
) -> None:
    async with session_factory() as session:
        beta = await crud.get_repository(session, repos["beta"])
        beta.local_path = f"{tmp_path.as_posix()}/./beta"
        await session.commit()
    (tmp_path / "beta" / ".git").mkdir()
    grant({repos["alpha"]: BOTH})
    body = {"name": "x", "local_path": str(tmp_path / "beta"), "index": False}
    assert (await client.post("/api/repos", json=body)).status_code == 403


async def test_a_member_without_an_index_counts_as_registered(
    client, session_factory, repos, grant, shared_routes, tmp_path
) -> None:
    grant({repos["alpha"]: BOTH, repos["beta"]: BOTH})
    (tmp_path / "gamma" / ".git").mkdir(parents=True)
    for index in (False, True):
        body = {"name": "mine", "local_path": str(tmp_path / "gamma"), "index": index}
        assert (await client.post("/api/repos", json=body)).status_code == 403
    assert not (tmp_path / "gamma" / ".repowise").exists()


async def test_a_new_path_is_registered_without_access_to_the_others(
    client, session_factory, repos, grant, tmp_path, monkeypatch
) -> None:
    grant({repos["alpha"]: BOTH})
    (tmp_path / "delta" / ".git").mkdir(parents=True)
    # A stored row without a path must not stand for the working directory.
    await _add(session_factory, Repository(name="remote", url="", local_path=""))
    monkeypatch.chdir(tmp_path / "delta")
    body = {"name": "delta", "local_path": str(tmp_path / "delta"), "index": False}
    assert (await client.post("/api/repos", json=body)).status_code == 201
