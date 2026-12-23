"""A route that loads an object by its own id authorizes the repository that owns it."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from repowise.core.persistence import crud
from repowise.core.persistence.models import (
    DeadCodeFinding,
    GenerationJob,
    Repository,
    WikiSymbol,
)
from repowise.server import auth
from repowise.server.auth import Action, Principal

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
