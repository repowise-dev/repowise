"""Tests for /api/pages endpoints."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from httpx import AsyncClient

from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from tests.unit.server.conftest import create_test_repo


async def _create_page(client: AsyncClient, session_factory) -> tuple[str, str]:
    """Create a repo and a page, return (repo_id, page_id)."""
    repo = await create_test_repo(client)
    repo_id = repo["id"]

    async with get_session(session_factory) as session:
        await crud.upsert_page(
            session,
            page_id="file_page:src/main.py",
            repository_id=repo_id,
            page_type="file_page",
            title="main.py",
            content="# Main module\n\nEntry point.",
            target_path="src/main.py",
            source_hash="abc123",
            model_name="mock",
            provider_name="mock",
        )

    return repo_id, "file_page:src/main.py"


@pytest.mark.asyncio
async def test_list_pages_empty(client: AsyncClient) -> None:
    repo = await create_test_repo(client)
    resp = await client.get("/api/pages", params={"repo_id": repo["id"]})
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_list_pages_with_data(client: AsyncClient, app) -> None:
    repo_id, page_id = await _create_page(client, app.state.session_factory)
    resp = await client.get("/api/pages", params={"repo_id": repo_id})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["id"] == page_id
    assert data[0]["title"] == "main.py"


@pytest.mark.asyncio
async def test_list_pages_defaults_to_full_rows(client: AsyncClient, app) -> None:
    """No `fields` means what it always meant — content and metadata included."""
    repo_id, _ = await _create_page(client, app.state.session_factory)
    resp = await client.get("/api/pages", params={"repo_id": repo_id})
    assert resp.status_code == 200
    row = resp.json()[0]
    assert row["content"] == "# Main module\n\nEntry point."
    assert "metadata" in row


@pytest.mark.asyncio
async def test_list_pages_summary_drops_the_heavy_fields(
    client: AsyncClient, app
) -> None:
    repo_id, page_id = await _create_page(client, app.state.session_factory)
    resp = await client.get(
        "/api/pages", params={"repo_id": repo_id, "fields": "summary"}
    )
    assert resp.status_code == 200
    row = resp.json()[0]
    assert "content" not in row
    assert "metadata" not in row
    # Everything a list actually renders is still there.
    assert row["id"] == page_id
    assert row["title"] == "main.py"
    assert row["target_path"] == "src/main.py"
    assert row["content_chars"] == len("# Main module\n\nEntry point.")


@pytest.mark.asyncio
async def test_list_pages_encodes_rows_as_the_generic_encoder_would(
    client: AsyncClient, app
) -> None:
    """Both listing shapes keep the exact JSON the route returned before it
    encoded rows with the models' own serializer: UTC instants with a ``Z``,
    every field present, nothing renamed."""
    from fastapi.encoders import jsonable_encoder

    from repowise.server.schemas import PageResponse, PageSummaryResponse

    repo_id, _ = await _create_page(client, app.state.session_factory)
    async with get_session(app.state.session_factory) as session:
        page = await crud.get_page(session, repo_id, "file_page:src/main.py")
        rows = await crud.list_page_summaries(session, repo_id, crud.PageListing())
        expected_full = jsonable_encoder([PageResponse.from_orm(page)])
        expected_summary = jsonable_encoder([PageSummaryResponse.from_row(rows[0])])

    full = await client.get("/api/pages", params={"repo_id": repo_id})
    summary = await client.get("/api/pages", params={"repo_id": repo_id, "fields": "summary"})

    assert full.headers["content-type"] == "application/json"
    assert full.json() == expected_full
    assert summary.json() == expected_summary
    assert summary.json()[0]["created_at"].endswith("Z")


@pytest.mark.asyncio
async def test_list_pages_summary_keeps_the_layer_stamp(
    client: AsyncClient, app
) -> None:
    """Which layer a page belongs to survives the summary trim.

    The docs tree groups modules under their layer from this stamp, and it
    draws itself from a summary listing. Leaving the stamp inside the dropped
    metadata blob would collapse every layer group with nothing to show for
    it, so the two keys are promoted to columns of their own.
    """
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_page(
            session,
            page_id="module_page:src/api",
            repository_id=repo_id,
            page_type="module_page",
            title="Module: src/api",
            content="body",
            target_path="src/api",
            source_hash="abc123",
            model_name="mock",
            provider_name="mock",
            metadata={"layer_id": "layer:api", "layer_name": "API Surface"},
        )

    resp = await client.get(
        "/api/pages", params={"repo_id": repo_id, "fields": "summary"}
    )
    assert resp.status_code == 200
    row = resp.json()[0]
    assert "metadata" not in row
    assert row["layer_id"] == "layer:api"
    assert row["layer_name"] == "API Surface"


@pytest.mark.asyncio
async def test_list_pages_summary_has_no_layer_stamp_when_unstamped(
    client: AsyncClient, app
) -> None:
    """A page with no layer says so, rather than borrowing someone else's."""
    repo_id, _ = await _create_page(client, app.state.session_factory)
    resp = await client.get(
        "/api/pages", params={"repo_id": repo_id, "fields": "summary"}
    )
    row = resp.json()[0]
    assert row["layer_id"] is None
    assert row["layer_name"] is None


@pytest.mark.asyncio
async def test_list_pages_summary_keeps_the_chapter_flag(client: AsyncClient, app) -> None:
    """A chapter survives the summary trim, and an ordinary module stays one.

    A chapter's page type is ``module_page``, exactly like the pages nested
    under it, so this flag is the only thing that separates them. Left inside
    the dropped metadata blob, every reader drawing from a listing labels a
    subsystem's landing page "Module".
    """
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_page(
            session,
            page_id="module_page:src/core",
            repository_id=repo_id,
            page_type="module_page",
            title="Core",
            content="body",
            target_path="src/core",
            source_hash="abc123",
            model_name="mock",
            provider_name="mock",
            metadata={"is_chapter": True},
        )
        await crud.upsert_page(
            session,
            page_id="module_page:src/core/health",
            repository_id=repo_id,
            page_type="module_page",
            title="Health",
            content="body",
            target_path="src/core/health",
            source_hash="def456",
            model_name="mock",
            provider_name="mock",
        )

    resp = await client.get(
        "/api/pages", params={"repo_id": repo_id, "fields": "summary"}
    )
    assert resp.status_code == 200
    by_id = {row["id"]: row for row in resp.json()}
    assert "metadata" not in by_id["module_page:src/core"]
    assert by_id["module_page:src/core"]["is_chapter"] is True
    assert by_id["module_page:src/core/health"]["is_chapter"] is False


@pytest.mark.asyncio
async def test_list_pages_summary_carries_a_nav_title_for_outline_pages(
    client: AsyncClient, app
) -> None:
    """A wiki written before the label rule reads "CLI", not "Cli Overview".

    Derived from the stored title when the page is listed, so no page has to
    be regenerated; the title itself, the page's heading, is untouched.
    """
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    async with get_session(app.state.session_factory) as session:
        for page_id, page_type, title, target in (
            ("module_page:packages/cli", "module_page", "Cli Overview", "packages/cli"),
            ("file_page:packages/cli/main.py", "file_page", "File: main.py", "packages/cli/main.py"),
        ):
            await crud.upsert_page(
                session,
                page_id=page_id,
                repository_id=repo_id,
                page_type=page_type,
                title=title,
                content="body",
                target_path=target,
                source_hash="abc123",
                model_name="mock",
                provider_name="mock",
            )

    resp = await client.get("/api/pages", params={"repo_id": repo_id, "fields": "summary"})
    by_id = {row["id"]: row for row in resp.json()}
    assert by_id["module_page:packages/cli"]["nav_title"] == "CLI"
    assert by_id["module_page:packages/cli"]["title"] == "Cli Overview"
    # A reference page is named by its path, so it carries no label.
    assert by_id["file_page:packages/cli/main.py"]["nav_title"] is None


@pytest.mark.asyncio
async def test_a_page_s_own_chosen_name_is_its_nav_title(client: AsyncClient, app) -> None:
    """The name a module page's generation chose wins over the derived label."""
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_page(
            session,
            page_id="module_page:packages/core/ingestion",
            repository_id=repo_id,
            page_type="module_page",
            title="Ingestion",
            content="body",
            target_path="packages/core/ingestion",
            source_hash="abc123",
            model_name="mock",
            provider_name="mock",
            metadata={"nav_title": "Ingestion Pipeline"},
        )

    for fields in ("summary", None):
        params = {"repo_id": repo_id, **({"fields": fields} if fields else {})}
        resp = await client.get("/api/pages", params=params)
        (row,) = resp.json()
        assert row["nav_title"] == "Ingestion Pipeline"
        assert row["title"] == "Ingestion"
async def test_a_row_is_named_in_its_place_whichever_window_lists_it(
    client: AsyncClient, app
) -> None:
    """"UI Zoom" under UI reads "Zoom", even when its parent is in another page."""
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    async with get_session(app.state.session_factory) as session:
        for page_id, title, parent in (
            ("module_page:ui", "Ui Overview", None),
            ("module_page:ui/zoom", "Ui Zoom", "module_page:ui"),
        ):
            await crud.upsert_page(
                session,
                page_id=page_id,
                repository_id=repo_id,
                page_type="module_page",
                title=title,
                content="body",
                target_path=page_id.split(":", 1)[1],
                source_hash="abc123",
                model_name="mock",
                provider_name="mock",
            )
            if parent:
                row = await crud.get_page(session, repo_id, page_id)
                row.parent_page_id = parent

    labels = {}
    for offset in (0, 1):
        resp = await client.get(
            "/api/pages",
            params={"repo_id": repo_id, "fields": "summary", "limit": 1, "offset": offset},
        )
        for row in resp.json():
            labels[row["id"]] = row["nav_title"]
    assert labels == {"module_page:ui": "UI", "module_page:ui/zoom": "Zoom"}


@pytest.mark.asyncio
async def test_full_page_row_also_carries_the_chapter_flag(client: AsyncClient, app) -> None:
    """The two response models share ``_summary_fields``, so this cannot drift."""
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_page(
            session,
            page_id="module_page:src/core",
            repository_id=repo_id,
            page_type="module_page",
            title="Core",
            content="body",
            target_path="src/core",
            source_hash="abc123",
            model_name="mock",
            provider_name="mock",
            metadata={"is_chapter": True},
        )

    resp = await client.get("/api/pages", params={"repo_id": repo_id})
    row = resp.json()[0]
    assert row["is_chapter"] is True
    assert row["metadata"]["is_chapter"] is True


@pytest.mark.asyncio
async def test_list_pages_rejects_unknown_fields(client: AsyncClient, app) -> None:
    repo_id, _ = await _create_page(client, app.state.session_factory)
    resp = await client.get(
        "/api/pages", params={"repo_id": repo_id, "fields": "titles"}
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_lookup_accepts_repo_id(client: AsyncClient, app) -> None:
    """The session is routed by repo_id, so a lookup that knows the repo says
    so — without it a workspace server searches the wrong store."""
    repo_id, page_id = await _create_page(client, app.state.session_factory)
    resp = await client.get(
        "/api/pages/lookup", params={"page_id": page_id, "repo_id": repo_id}
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == page_id


@pytest.mark.asyncio
async def test_lookup_reaches_a_second_workspace_store(client: AsyncClient, app) -> None:
    """In workspace mode each repo has its own database and the primary one
    cannot see the others' rows. A page there is reachable only when the
    request carries the repo_id the session is routed by."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import StaticPool

    from repowise.core.persistence.database import init_db

    other_engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    await init_db(other_engine)
    other_factory = async_sessionmaker(
        other_engine, expire_on_commit=False, class_=AsyncSession
    )
    other_repo_id = "b" * 32
    app.state.workspace_sessions = {other_repo_id: other_factory}

    async with get_session(other_factory) as session:
        await crud.upsert_repository(
            session, name="other", local_path="/tmp/other", repo_id=other_repo_id
        )
        await crud.upsert_page(
            session,
            page_id="file_page:src/only_over_here.py",
            repository_id=other_repo_id,
            page_type="file_page",
            title="only_over_here.py",
            content="Lives in the second store.",
            target_path="src/only_over_here.py",
            source_hash="h",
            model_name="mock",
            provider_name="mock",
        )

    try:
        params = {"page_id": "file_page:src/only_over_here.py"}
        # Without repo_id the request lands on the primary store, which has
        # never heard of this page.
        assert (await client.get("/api/pages/lookup", params=params)).status_code == 404

        scoped = await client.get(
            "/api/pages/lookup", params={**params, "repo_id": other_repo_id}
        )
        assert scoped.status_code == 200
        assert scoped.json()["content"] == "Lives in the second store."
    finally:
        await other_engine.dispose()


@pytest.mark.asyncio
async def test_get_page_by_path(client: AsyncClient, app) -> None:
    _, page_id = await _create_page(client, app.state.session_factory)
    resp = await client.get(f"/api/pages/{page_id}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["id"] == page_id
    assert data["content"] == "# Main module\n\nEntry point."


@pytest.mark.asyncio
async def test_get_page_by_query(client: AsyncClient, app) -> None:
    _, page_id = await _create_page(client, app.state.session_factory)
    resp = await client.get("/api/pages/lookup", params={"page_id": page_id})
    assert resp.status_code == 200
    assert resp.json()["id"] == page_id


@pytest.mark.asyncio
async def test_get_page_not_found(client: AsyncClient) -> None:
    resp = await client.get("/api/pages/file_page:nonexistent.py")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_get_page_versions_empty(client: AsyncClient, app) -> None:
    _, page_id = await _create_page(client, app.state.session_factory)
    resp = await client.get("/api/pages/lookup/versions", params={"page_id": page_id})
    assert resp.status_code == 200
    assert resp.json() == []  # First version has no archived versions


@pytest.mark.asyncio
async def test_update_page_notes_roundtrip(client: AsyncClient, app) -> None:
    _, page_id = await _create_page(client, app.state.session_factory)

    resp = await client.patch(
        "/api/pages/lookup/notes",
        params={"page_id": page_id},
        json={"human_notes": "Reviewed by platform team."},
    )
    assert resp.status_code == 200
    assert resp.json()["human_notes"] == "Reviewed by platform team."

    # Whitespace-only clears the note back to null.
    cleared = await client.patch(
        "/api/pages/lookup/notes",
        params={"page_id": page_id},
        json={"human_notes": "   "},
    )
    assert cleared.status_code == 200
    assert cleared.json()["human_notes"] is None


@pytest.mark.asyncio
async def test_update_page_notes_not_found(client: AsyncClient) -> None:
    resp = await client.patch(
        "/api/pages/lookup/notes",
        params={"page_id": "file_page:missing.py"},
        json={"human_notes": "x"},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_list_pages_has_prose_filter(client: AsyncClient, app) -> None:
    """?has_prose splits written concept pages from stubs, scoped to the
    model-written types. A structural file page (never has prose) is in neither
    filtered view but present when the filter is omitted."""
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    async with get_session(app.state.session_factory) as session:
        # A concept-tree stub: a model-written type still rendered as a template.
        await crud.upsert_page(
            session,
            page_id="module_page:stub",
            repository_id=repo_id,
            page_type="module_page",
            title="stub",
            content="stub page",
            target_path="src/stub",
            source_hash="",
            model_name="template",
            provider_name="template",
        )
        # A written concept page.
        await crud.upsert_page(
            session,
            page_id="module_page:written",
            repository_id=repo_id,
            page_type="module_page",
            title="written",
            content="model page",
            target_path="src/written",
            source_hash="h",
            model_name="gpt",
            provider_name="openai",
        )
        # A structural file page: template forever, outside the has_prose axis.
        await crud.upsert_page(
            session,
            page_id="file_page:f.py",
            repository_id=repo_id,
            page_type="file_page",
            title="f",
            content="file page",
            target_path="f.py",
            source_hash="",
            model_name="template",
            provider_name="template",
        )

    stubs = await client.get("/api/pages", params={"repo_id": repo_id, "has_prose": "false"})
    assert {p["id"] for p in stubs.json()} == {"module_page:stub"}

    written = await client.get("/api/pages", params={"repo_id": repo_id, "has_prose": "true"})
    assert {p["id"] for p in written.json()} == {"module_page:written"}

    both = await client.get("/api/pages", params={"repo_id": repo_id})
    assert len(both.json()) == 3


@pytest.mark.asyncio
async def test_regenerate_page_launches_job(client: AsyncClient, app) -> None:
    """D1: the regenerate click commits the job row and launches it immediately."""
    _, page_id = await _create_page(client, app.state.session_factory)
    with patch("repowise.server.routers.repos._launch_job_task") as launch:
        resp = await client.post("/api/pages/lookup/regenerate", params={"page_id": page_id})
    assert resp.status_code == 202
    launch.assert_called_once()


@pytest.mark.asyncio
async def test_regenerate_page_returns_202(client: AsyncClient, app) -> None:
    _, page_id = await _create_page(client, app.state.session_factory)
    with patch("repowise.server.routers.repos._launch_job_task"):
        resp = await client.post("/api/pages/lookup/regenerate", params={"page_id": page_id})
    assert resp.status_code == 202
    data = resp.json()
    assert "job_id" in data


@pytest.mark.asyncio
async def test_regenerate_page_not_found(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/pages/lookup/regenerate",
        params={"page_id": "file_page:nonexistent.py"},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_regenerate_page_with_known_style_accepted(client: AsyncClient, app) -> None:
    _, page_id = await _create_page(client, app.state.session_factory)
    with patch("repowise.server.routers.repos._launch_job_task"):
        resp = await client.post(
            "/api/pages/lookup/regenerate",
            params={"page_id": page_id, "style": "caveman"},
        )
    assert resp.status_code == 202
    assert "job_id" in resp.json()


@pytest.mark.asyncio
async def test_regenerate_page_rejects_unknown_style(client: AsyncClient, app) -> None:
    _, page_id = await _create_page(client, app.state.session_factory)
    resp = await client.post(
        "/api/pages/lookup/regenerate",
        params={"page_id": page_id, "style": "bogus"},
    )
    assert resp.status_code == 400
    assert "style" in resp.json()["detail"].lower()

# ---------------------------------------------------------------------------
# Retired page ids
#
# Wiki pages are public and linkable.  A page that stops being generated has to
# keep resolving, or every inbound link to it breaks silently on the next index.
# ---------------------------------------------------------------------------


_REDIRECTS = "repowise.server.routers.pages.resolve_superseded"


@pytest.mark.asyncio
async def test_retired_page_id_serves_its_successor(client: AsyncClient, app) -> None:
    _, page_id = await _create_page(client, app.state.session_factory)
    with patch(_REDIRECTS, return_value=page_id):
        resp = await client.get("/api/pages/architecture_diagram:gone")
    assert resp.status_code == 200
    body = resp.json()
    # The reader gets the successor, and can see that they moved: the id in the
    # body is the successor's, not the one they asked for.
    assert body["id"] == page_id
    assert resp.headers["x-repowise-redirected-from"] == "architecture_diagram:gone"


@pytest.mark.asyncio
async def test_retired_page_id_redirects_on_lookup_too(client: AsyncClient, app) -> None:
    """The query-param form is the one the UI uses; it must behave the same."""
    _, page_id = await _create_page(client, app.state.session_factory)
    with patch(_REDIRECTS, return_value=page_id):
        resp = await client.get(
            "/api/pages/lookup", params={"page_id": "architecture_diagram:gone"}
        )
    assert resp.status_code == 200
    assert resp.json()["id"] == page_id
    assert resp.headers["x-repowise-redirected-from"] == "architecture_diagram:gone"


@pytest.mark.asyncio
async def test_live_page_is_not_redirected(client: AsyncClient, app) -> None:
    """A page that exists is served as itself and never consults the table."""
    _, page_id = await _create_page(client, app.state.session_factory)
    resp = await client.get(f"/api/pages/{page_id}")
    assert resp.status_code == 200
    assert resp.json()["id"] == page_id
    assert "x-repowise-redirected-from" not in resp.headers


@pytest.mark.asyncio
async def test_a_retired_file_page_serves_the_page_that_superseded_it(
    client: AsyncClient, app
) -> None:
    """A file page the build replaced with an API contract page leads there;
    a deleted file's page is still served as its own tombstone."""
    from repowise.core.persistence.models import Page
    from repowise.core.pipeline.persist import (
        mark_tombstone_pages,
        tombstone_pages_outside_generation,
    )

    repo_id, page_id = await _create_page(client, app.state.session_factory)
    contract_id = "api_contract:src/main.py"
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_page(
            session,
            page_id=contract_id,
            repository_id=repo_id,
            page_type="api_contract",
            title="API Contract: src/main.py",
            content="# Routes",
            target_path="src/main.py",
            source_hash="def456",
            model_name="mock",
            provider_name="mock",
        )
        await tombstone_pages_outside_generation(session, repo_id, {contract_id})
    resp = await client.get(f"/api/pages/{page_id}")
    assert resp.status_code == 200
    assert resp.json()["id"] == contract_id
    assert resp.headers["x-repowise-redirected-from"] == page_id

    async with get_session(app.state.session_factory) as session:
        await session.delete(await session.get(Page, (repo_id, contract_id)))
        await mark_tombstone_pages(session, repo_id, [("src/main.py", [])])
    resp = await client.get(f"/api/pages/{page_id}")
    assert resp.json()["id"] == page_id
    assert resp.json()["freshness_status"] == "tombstone"
    assert "x-repowise-redirected-from" not in resp.headers


@pytest.mark.asyncio
async def test_unknown_page_id_still_404s(client: AsyncClient, app) -> None:
    """Nothing in the redirect path may turn a genuine miss into a success."""
    await _create_page(client, app.state.session_factory)
    resp = await client.get("/api/pages/file_page:does/not/exist.py")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_successor_that_does_not_exist_404s(client: AsyncClient, app) -> None:
    """A redirect pointing at a missing page is a miss, not a 500."""
    await _create_page(client, app.state.session_factory)
    with patch(_REDIRECTS, return_value="file_page:also/missing.py"):
        resp = await client.get("/api/pages/architecture_diagram:gone")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_broken_redirect_table_does_not_500_the_reader(client: AsyncClient, app) -> None:
    """A cycle is a bug, but it must degrade to a 404 rather than a crash."""
    from repowise.core.generation.page_redirects import SupersededCycleError

    await _create_page(client, app.state.session_factory)
    with patch(_REDIRECTS, side_effect=SupersededCycleError("a -> b -> a")):
        resp = await client.get("/api/pages/architecture_diagram:gone")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Retirements that hand off to "this repository's overview"
#
# A layer page is keyed by its layer slug, so its id carries nothing that names
# the overview. The successor is resolved against the store instead.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retired_layer_page_lands_on_the_overview(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_page(
            session,
            page_id="repo_overview:demo",
            repository_id=repo["id"],
            page_type="repo_overview",
            title="Repository Overview",
            content="# Overview",
            target_path="demo",
            source_hash="h",
            model_name="mock",
            provider_name="mock",
        )
    resp = await client.get("/api/pages/layer_page:layer:analysis")
    assert resp.status_code == 200
    assert resp.json()["id"] == "repo_overview:demo"
    assert resp.headers["x-repowise-redirected-from"] == "layer_page:layer:analysis"


@pytest.mark.asyncio
async def test_retired_layer_page_404s_when_no_overview_exists(
    client: AsyncClient, app
) -> None:
    """No successor is a refusal, not a guess."""
    await _create_page(client, app.state.session_factory)
    resp = await client.get("/api/pages/layer_page:layer:analysis")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_ambiguous_overview_is_refused_not_guessed(client: AsyncClient, app) -> None:
    """Two repositories in one store must not cross-link their wikis."""
    repo_a = await create_test_repo(client)
    repo_b = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        for repo, name in ((repo_a, "a"), (repo_b, "b")):
            await crud.upsert_page(
                session,
                page_id=f"repo_overview:{name}",
                repository_id=repo["id"],
                page_type="repo_overview",
                title=f"Overview {name}",
                content="# Overview",
                target_path=name,
                source_hash="h",
                model_name="mock",
                provider_name="mock",
            )
    resp = await client.get("/api/pages/layer_page:layer:analysis")
    assert resp.status_code == 409
    candidates = resp.json()["detail"]["candidates"]
    assert {c["repository_id"] for c in candidates} == {repo_a["id"], repo_b["id"]}


@pytest.mark.asyncio
async def test_summary_window_matches_the_full_listing(client: AsyncClient, app) -> None:
    """Summary rows are read without the body; every shared field and the window agree."""
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    async with get_session(app.state.session_factory) as session:
        for i in range(5):
            await crud.upsert_page(
                session,
                page_id=f"file_page:src/m{i}.py",
                repository_id=repo_id,
                page_type="file_page",
                title=f"m{i}.py",
                content="é" * (i + 1),
                target_path=f"src/m{i}.py",
                source_hash="abc123",
                model_name="mock",
                provider_name="mock",
                metadata={"layer_id": "layer:core", "layer_name": "Core"} if i % 2 else {},
            )

    seen: list[str] = []
    # Every page has the same confidence: the id has to break the tie.
    for offset in (0, 2, 4):
        params = {"repo_id": repo_id, "limit": 2, "offset": offset, "sort_by": "confidence"}
        full = (await client.get("/api/pages", params=params)).json()
        summary = (await client.get("/api/pages", params={**params, "fields": "summary"})).json()
        assert [r["id"] for r in summary] == [r["id"] for r in full]
        for s_row, f_row in zip(summary, full, strict=True):
            assert s_row == {k: v for k, v in f_row.items() if k in s_row}
            assert s_row["content_chars"] == len(f_row["content"])
        seen += [r["id"] for r in summary]
    assert sorted(seen) == sorted(set(seen)) and len(seen) == 5


async def _regenerate_job_config(session_factory, job_id: str) -> dict:
    import json

    async with get_session(session_factory) as session:
        job = await crud.get_generation_job(session, job_id)
        return json.loads(job.config_json) if job.config_json else {}


@pytest.mark.asyncio
async def test_regenerate_page_carries_steering_into_the_job(client: AsyncClient, app) -> None:
    """The one-shot instruction reaches the job the executor reads (#2289)."""
    _, page_id = await _create_page(client, app.state.session_factory)
    with patch("repowise.server.routers.repos._launch_job_task"):
        resp = await client.post(
            "/api/pages/lookup/regenerate",
            params={"page_id": page_id},
            json={"steering": "  focus on the CLI entry point  "},
        )
    assert resp.status_code == 202

    cfg = await _regenerate_job_config(app.state.session_factory, resp.json()["job_id"])
    assert cfg["steering"] == "focus on the CLI entry point"
    assert cfg["mode"] == "single_page"
    assert cfg["page_id"] == page_id


@pytest.mark.asyncio
async def test_regenerate_page_drops_blank_steering(client: AsyncClient, app) -> None:
    """A whitespace-only instruction is the same request as no instruction."""
    _, page_id = await _create_page(client, app.state.session_factory)
    with patch("repowise.server.routers.repos._launch_job_task"):
        resp = await client.post(
            "/api/pages/lookup/regenerate",
            params={"page_id": page_id},
            json={"steering": "   "},
        )
    assert resp.status_code == 202

    cfg = await _regenerate_job_config(app.state.session_factory, resp.json()["job_id"])
    assert "steering" not in cfg


@pytest.mark.asyncio
async def test_regenerate_page_rejects_overlong_steering(client: AsyncClient, app) -> None:
    from repowise.core.generation.models import MAX_STEERING_CHARS

    _, page_id = await _create_page(client, app.state.session_factory)
    with patch("repowise.server.routers.repos._launch_job_task") as launch:
        resp = await client.post(
            "/api/pages/lookup/regenerate",
            params={"page_id": page_id},
            json={"steering": "x" * (MAX_STEERING_CHARS + 1)},
        )
    assert resp.status_code == 422
    launch.assert_not_called()
