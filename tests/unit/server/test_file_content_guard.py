"""Tests for GET /api/repos/{id}/file-content — what it will and won't serve.

The endpoint used to serve anything under the repo root, which put
``.repowise/.env`` (the user's provider API keys) and ``.git/config`` one
query string away.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient

from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GraphNode
from tests.unit.server.conftest import create_test_repo


async def _index_file(session_factory, repo_id: str, node_id: str) -> None:
    async with get_session(session_factory) as session:
        session.add(
            GraphNode(
                repository_id=repo_id,
                node_type="file",
                language="python",
                node_id=node_id,
            )
        )


@pytest.mark.asyncio
async def test_serves_indexed_file(client: AsyncClient, app, tmp_path: Path) -> None:
    repo = await create_test_repo(client, tmp_path)
    root = Path(repo["local_path"])
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("print('hi')\n")
    await _index_file(app.state.session_factory, repo["id"], "src/main.py")

    resp = await client.get(
        f"/api/repos/{repo['id']}/file-content", params={"file_path": "src/main.py"}
    )
    assert resp.status_code == 200
    assert resp.text == "print('hi')\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("default_encoding", ["utf-8", "cp1252"])
async def test_serves_utf8_content_independent_of_default_encoding(
    client: AsyncClient, app, tmp_path: Path, monkeypatch, default_encoding: str
) -> None:
    repo = await create_test_repo(client, tmp_path)
    target = Path(repo["local_path"]) / "main.py"
    content = "# café — 日本語\n"
    target.write_bytes(content.encode("utf-8"))
    await _index_file(app.state.session_factory, repo["id"], "main.py")

    original_read_text = Path.read_text

    def read_text_with_default_encoding(
        path: Path, encoding: str | None = None, errors: str | None = None
    ) -> str:
        if path == target and encoding is None:
            encoding = default_encoding
        return original_read_text(path, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", read_text_with_default_encoding)

    resp = await client.get(
        f"/api/repos/{repo['id']}/file-content", params={"file_path": "main.py"}
    )
    assert resp.status_code == 200
    assert resp.text == content


@pytest.mark.asyncio
async def test_serves_indexed_dot_paths(client: AsyncClient, app, tmp_path: Path) -> None:
    """The traverser walks `.github` and friends, so those files stay readable.

    Only `.git/` and `.repowise/` are refused; a blanket dot rule would 400
    indexed, harmless files like workflows and `.eslintrc.json`.
    """
    repo = await create_test_repo(client, tmp_path)
    root = Path(repo["local_path"])
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".github" / "workflows" / "ci.yml").write_text("on: push\n")
    await _index_file(app.state.session_factory, repo["id"], ".github/workflows/ci.yml")

    resp = await client.get(
        f"/api/repos/{repo['id']}/file-content",
        params={"file_path": ".github/workflows/ci.yml"},
    )
    assert resp.status_code == 200
    assert resp.text == "on: push\n"


@pytest.mark.asyncio
async def test_refuses_dotfiles_holding_credentials(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    """The provider keys and the git remote config are both inside the root.

    Indexed here on purpose: the deny must not depend on the traverser
    continuing to skip those two directories.
    """
    repo = await create_test_repo(client, tmp_path)
    root = Path(repo["local_path"])
    (root / ".repowise").mkdir()
    (root / ".repowise" / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-secret\n")
    (root / ".git" / "config").write_text("[remote]\n\turl = https://user:token@host/x\n")

    for path in (".repowise/.env", ".git/config"):
        await _index_file(app.state.session_factory, repo["id"], path)

    for path in (".repowise/.env", ".git/config"):
        resp = await client.get(
            f"/api/repos/{repo['id']}/file-content", params={"file_path": path}
        )
        assert resp.status_code == 400, path
        assert "sk-ant-secret" not in resp.text
        assert "token" not in resp.text


@pytest.mark.asyncio
async def test_refuses_credential_files_in_any_directory(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    """``.env``, ``.env.*`` and key/secrets names are refused wherever they sit.

    Regression test for the report in #7260: the deny used to cover only the
    first path segment, so ``config/.env.local`` or ``deploy/id_rsa`` was
    served verbatim once indexed.
    """
    repo = await create_test_repo(client, tmp_path)
    root = Path(repo["local_path"])
    (root / "config").mkdir()
    (root / "config" / ".env.local").write_text("ANTHROPIC_API_KEY=sk-ant-secret\n")
    (root / "deploy").mkdir()
    (root / "deploy" / "id_rsa").write_text("-----BEGIN PRIVATE KEY-----\n")
    (root / "ops").mkdir()
    (root / "ops" / "secrets.yml").write_text("db_password: hunter2\n")
    (root / ".env").write_text("OPENAI_API_KEY=sk-secret\n")

    for path in ("config/.env.local", "deploy/id_rsa", "ops/secrets.yml", ".env"):
        await _index_file(app.state.session_factory, repo["id"], path)

    for path in ("config/.env.local", "deploy/id_rsa", "ops/secrets.yml", ".env"):
        resp = await client.get(
            f"/api/repos/{repo['id']}/file-content", params={"file_path": path}
        )
        assert resp.status_code == 400, path
        assert "secret" not in resp.text
        assert "PRIVATE KEY" not in resp.text
        assert "hunter2" not in resp.text


@pytest.mark.asyncio
async def test_refuses_credential_names_in_any_case(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    """``.ENV``, ``ID_RSA`` and ``Secrets.yml`` are the same files on a case-insensitive file system."""
    repo = await create_test_repo(client, tmp_path)
    root = Path(repo["local_path"])
    paths = ("upper/.ENV", "deploy/ID_RSA", "ops/Secrets.yml", "config/.Env.Local")
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("db_password: hunter2\n")
        await _index_file(app.state.session_factory, repo["id"], path)

    for path in (*paths, ".GIT/config", ".Repowise/config.yaml"):
        resp = await client.get(
            f"/api/repos/{repo['id']}/file-content", params={"file_path": path}
        )
        assert resp.status_code == 400, path
        assert "hunter2" not in resp.text


@pytest.mark.asyncio
async def test_serves_similar_but_unrelated_names(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    """The deny is name-based, not a blanket dot or ``env`` prefix rule."""
    repo = await create_test_repo(client, tmp_path)
    root = Path(repo["local_path"])
    (root / "src").mkdir()
    (root / "src" / "environment.py").write_text("print('ok')\n")
    (root / "docs").mkdir()
    (root / "docs" / "setup.md").write_text("docs\n")

    for path in ("src/environment.py", "docs/setup.md"):
        await _index_file(app.state.session_factory, repo["id"], path)

    for path in ("src/environment.py", "docs/setup.md"):
        resp = await client.get(
            f"/api/repos/{repo['id']}/file-content", params={"file_path": path}
        )
        assert resp.status_code == 200, path


@pytest.mark.asyncio
async def test_refuses_unindexed_file(client: AsyncClient, app, tmp_path: Path) -> None:
    """Present on disk and inside the root is not enough on its own."""
    repo = await create_test_repo(client, tmp_path)
    (Path(repo["local_path"]) / "secrets.txt").write_text("shh\n")

    resp = await client.get(
        f"/api/repos/{repo['id']}/file-content", params={"file_path": "secrets.txt"}
    )
    assert resp.status_code == 404
    assert "shh" not in resp.text


@pytest.mark.asyncio
async def test_refuses_traversal_outside_the_root(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await create_test_repo(client, tmp_path)
    (tmp_path / "outside.txt").write_text("nope\n")

    resp = await client.get(
        f"/api/repos/{repo['id']}/file-content", params={"file_path": "../outside.txt"}
    )
    assert resp.status_code == 400
    assert "nope" not in resp.text


@pytest.mark.asyncio
async def test_env_templates_are_served_and_links_judged_by_target(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await create_test_repo(client, tmp_path)
    root = Path(repo["local_path"])
    (root / ".env").write_text("MODE_NAME=root-value\n")
    templates = (".env.example", ".env.sample", ".env.template")
    for name in templates:
        (root / name).write_text("MODE_NAME=choose-one\n")
    refused = [".env::$DATA", ".env."]
    try:
        (root / "notes.txt").symlink_to(root / ".env")
        refused.append("notes.txt")
    except OSError:
        pass  # this user cannot create symlinks
    for path in (*templates, *refused):
        await _index_file(app.state.session_factory, repo["id"], path)

    url = f"/api/repos/{repo['id']}/file-content"
    for path in templates:
        resp = await client.get(url, params={"file_path": path})
        assert (resp.status_code, resp.text) == (200, "MODE_NAME=choose-one\n"), path
    for path in refused:
        resp = await client.get(url, params={"file_path": path})
        assert resp.status_code == 400, path
