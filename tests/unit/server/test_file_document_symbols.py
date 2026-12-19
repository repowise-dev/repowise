"""Code references on repository Markdown file pages."""

from pathlib import Path

import pytest
from httpx import AsyncClient

from repowise.core.persistence.crud import save_health_metrics
from tests.unit.persistence.helpers import make_wiki_symbol
from tests.unit.server.conftest import create_test_repo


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
        "Again: `util.parse_config`.\n\n"
        "```py\n`Receipt.render`\n```\n",
        encoding="utf-8",
    )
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
