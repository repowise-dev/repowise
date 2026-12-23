from pathlib import Path
from threading import get_ident
from unittest.mock import patch

import pytest
from httpx import AsyncClient

from repowise.core.persistence.crud import save_health_metrics
from repowise.core.persistence.models import GraphNode
from repowise.server.services import document_symbols as service
from tests.unit.persistence.helpers import make_wiki_symbol
from tests.unit.server.conftest import create_test_repo

URL = "/api/symbols/documents"
EMPTY = {"documents": [], "truncated": False, "unavailable": None}


def index(session, repo_id, *paths):
    session.add_all(
        GraphNode(repository_id=repo_id, node_id=path, language="markdown") for path in paths
    )


async def lookup(client, repo_id, symbol_id="src/invoice.py::render"):
    response = await client.get(URL, params={"repo_id": repo_id, "symbol_id": symbol_id})
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize(
    ("path", "visible"),
    [
        ("guide.md", True),
        ("README.MD", True),
        ("guide.markdown", True),
        ("guide.mdx", False),
        ("CHANGELOG.md", False),
        ("guide.py", False),
    ],
)
async def test_file_detail_links_only_unambiguous_document_mentions(
    client: AsyncClient, session, tmp_path: Path, path: str, visible: bool
) -> None:
    repo = await create_test_repo(client, tmp_path)
    repo_id = repo["id"]
    (tmp_path / "test-repo" / path).write_text(
        "# Guide\n\n## Billing\n\n"
        "Use `Invoice.render`, `render()`, `time.sleep` and `parse_config()`.\n"
        "Again: `Invoice.render` and `util.parse_config`.\n\n"
        "```py\n`Receipt.render`\n```\n",
        encoding="utf-8",
    )
    index(session, repo_id, path)
    await save_health_metrics(session, repo_id, [{"file_path": path, "score": 9.0}])
    session.add_all(
        [
            make_wiki_symbol(repo_id, "src/invoice.py", "render", parent_name="Outer::Invoice"),
            make_wiki_symbol(repo_id, "src/receipt.py", "render", parent_name="Receipt"),
            make_wiki_symbol(repo_id, "src/util.py", "parse_config"),
            make_wiki_symbol(repo_id, "src/util.py", "sleep"),
        ]
    )
    await session.commit()

    response = await client.get(f"/api/repos/{repo_id}/files/{path}", params={"fields": "slim"})
    assert response.status_code == 200
    data = response.json()
    symbols = data["document_symbols"]
    assert data["document_symbol_count"] == (2 if visible else 0)
    assert [symbol["symbol_id"] for symbol in symbols] == (
        ["src/invoice.py::render", "src/util.py::parse_config"] if visible else []
    )
    assert [(symbol["line"], symbol["section"]) for symbol in symbols] == (
        [(5, "Guide > Billing"), (5, "Guide > Billing")] if visible else []
    )

    result = await lookup(client, repo_id)
    document = dict(
        file_path=path, line=5, section="Guide > Billing", matched_token="Invoice.render"
    )
    assert result == {**EMPTY, "documents": [document] if visible else []}
    assert await lookup(client, repo_id, "src/receipt.py::render") == EMPTY
    assert all("matched_token" not in symbol for symbol in symbols)


@pytest.fixture
async def repo(client, session, tmp_path):
    repo_id = (await create_test_repo(client, tmp_path))["id"]
    session.add(make_wiki_symbol(repo_id, "src/invoice.py", "render", parent_name="Invoice"))
    return repo_id, tmp_path / "test-repo"


async def test_only_unique_references_in_requested_repository(client, session, repo, tmp_path):
    repo_id, root = repo
    (tmp_path / "other").mkdir()
    other = (await create_test_repo(client, tmp_path / "other"))["id"]
    session.add(make_wiki_symbol(other, "elsewhere.py", "render", parent_name="Invoice"))
    session.add(make_wiki_symbol(repo_id, "receipt.py", "render", parent_name="Receipt"))
    index(session, other, "other.md")
    (root / "other.md").write_text("`Invoice.render`")
    docs = {
        "ambiguous.md": "`render()`",
        "mismatch.md": "`Other.render`",
        "plain.md": "Invoice.render",
        "fenced.md": "```py\n`Invoice.render`\n```",
        "guide.md": "`Receipt.render`\n`Invoice::render()`",
    }
    index(session, repo_id, *docs)
    await session.commit()
    for path, content in docs.items():
        (root / path).write_text(content)
    assert (await lookup(client, repo_id))["documents"] == [
        dict(file_path="guide.md", line=2, section="", matched_token="Invoice::render()")
    ]
    response = await client.get(
        URL, params={"repo_id": other, "symbol_id": "src/invoice.py::render"}
    )
    assert response.status_code == 404


async def test_document_and_target_must_both_be_eligible(client, session, repo):
    repo_id, root = repo
    paths = ["tests/fixture.md", "CHANGELOG.md", "ignored.md", ".git/guide.md", ".env.md"]
    for path in [*paths, "local.md", "import.md", "guide.md"]:
        (root / path).parent.mkdir(exist_ok=True)
        (root / path).write_text("`Invoice.render`")
    session.add(GraphNode(repository_id=repo_id, node_id="import.md", language="unknown"))
    for i, target in enumerate([*paths, "import.md", "local.md", "../outside.md"]):
        alias = f"alias{i}.md"
        (root / alias).symlink_to(target)
        index(session, repo_id, alias)
    (root.parent / "outside.md").write_text("`Invoice.render`")
    (root / "excluded.md").symlink_to("guide.md")
    index(session, repo_id, *paths, "excluded.md", "guide.md")
    await session.commit()
    assert "ignored.md" in [d["file_path"] for d in (await lookup(client, repo_id))["documents"]]
    (root / ".gitignore").write_text("ignored.md\nexcluded.md\n")
    with patch.object(service, "read_source", wraps=service.read_source) as read:
        assert [d["file_path"] for d in (await lookup(client, repo_id))["documents"]] == [
            "guide.md"
        ]
        read.assert_called_once_with(root, "guide.md", allow_extracted=False)


async def test_missing_checkout_differs_from_no_matches(client, session, repo):
    repo_id, root = repo
    await session.commit()
    assert await lookup(client, repo_id) == EMPTY
    root.rename(root.with_name("moved"))
    assert await lookup(client, repo_id) == {**EMPTY, "unavailable": "checkout_missing"}


@pytest.mark.parametrize("count", [50, 60])
async def test_limit_counts_matching_documents(client, session, repo, count):
    repo_id, root = repo
    paths = [f"guide-{i:02}.md" for i in range(count)]
    index(session, repo_id, "a.md", "b.md", *reversed(paths))
    await session.commit()
    (root / "a.md").write_text("Unrelated")
    (root / "b.md").write_text("render")
    for path in paths:
        (root / path).write_text("`render()`")
    main_thread = get_ident()
    extract = service.extract

    def checked_extract(source, path):
        assert get_ident() != main_thread
        return extract(source, path)

    with (
        patch.object(service, "extract", side_effect=checked_extract) as parse,
        patch.object(service, "read_source", wraps=service.read_source) as read,
    ):
        result = await lookup(client, repo_id)
    assert [d["file_path"] for d in result["documents"]] == paths[:50]
    assert result["truncated"] == (count > 50)
    assert [call.args[1] for call in read.call_args_list] == ["a.md", "b.md", *paths[:51]]
    assert [call.args[1] for call in parse.call_args_list] == ["b.md", *paths[:51]]


async def test_reverse_independent_of_forward_cap(client, session, repo):
    repo_id, root = repo
    index(session, repo_id, "guide.md")
    names = [f"parse_{i}" for i in range(50)]
    session.add_all(make_wiki_symbol(repo_id, "util.py", name) for name in names)
    await session.commit()
    (root / "guide.md").write_text("\n".join(f"`{name}()`" for name in [*names, "render"]))
    forward = (await client.get(f"/api/repos/{repo_id}/files/guide.md")).json()
    assert forward["document_symbol_count"] == 51
    assert [s["name"] for s in forward["document_symbols"]] == names
    assert (await lookup(client, repo_id))["documents"][0]["line"] == 51
