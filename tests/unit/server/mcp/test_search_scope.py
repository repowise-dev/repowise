"""search_codebase limited to directories: every kind of row stays inside the
scope, a scope no indexed file lives under says so, and a workspace search
reads the scope against each repo."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from repowise.core.persistence.models import GraphNode, Page, WikiSymbol
from repowise.server.mcp_server._line_hits import _in_scope_lines
from repowise.server.mcp_server._search_scope import searching_in
from tests.unit.server.test_mcp_workspace import workspace_mcp  # noqa: F401

_NOW = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)
_UI, _API, _UIKIT = "packages/ui/ledger.py", "packages/api/ledger.py", "packages/uikit/ledger.py"
_FILES = {
    _UI: "def reconcile_ledger():\n    return 'ledger-mode'\n",
    _API: (
        "def reconcile_ledger():\n    return 'ledger-mode'\n\n\n"
        "def settle_account():\n    return reconcile_ledger()\n"
    ),
    # Shares the spelling of ``packages/ui``, not the directory.
    _UIKIT: "def reconcile_ledger():\n    return 'ledger-mode'\n",
}


def _symbol(rid: str, path: str, name: str, line: int) -> list:
    shared = {"name": name, "kind": "function", "language": "python", "file_path": path}
    return [
        WikiSymbol(
            id=f"w:{path}:{name}",
            repository_id=rid,
            symbol_id=f"{path}::{name}",
            qualified_name=name,
            signature=f"def {name}()",
            start_line=line,
            end_line=line + 1,
            **shared,
        ),
        GraphNode(
            id=f"g:{path}:{name}",
            repository_id=rid,
            node_id=f"{path}::{name}",
            node_type="symbol",
            start_line=line,
            end_line=line + 1,
            **shared,
        ),
    ]


@pytest.fixture
async def monorepo(setup_mcp, session, fts, tmp_path):
    """Three packages holding one function each under the same name."""
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    for path, text in _FILES.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
        page = Page(
            id=f"file_page:{path}",
            repository_id=setup_mcp,
            page_type="file_page",
            title=f"File: {path}",
            content="Reconciles the ledger totals against the account book.",
            summary="Reconciles the ledger totals.",
            target_path=path,
            source_hash="h",
            model_name="mock",
            provider_name="mock",
            generation_level=2,
            confidence=1.0,
            freshness_status="fresh",
            metadata_json="{}",
            created_at=_NOW,
            updated_at=_NOW,
        )
        session.add(page)
        session.add(
            GraphNode(
                id=f"f:{path}",
                repository_id=setup_mcp,
                node_id=path,
                node_type="file",
                language="python",
            )
        )
        session.add_all(_symbol(setup_mcp, path, "reconcile_ledger", 1))
        await fts.index(page.id, page.title, page.content, summary=page.summary, target_path=path)
    session.add_all(_symbol(setup_mcp, _API, "settle_account", 5))
    await session.commit()
    subprocess.run([*git, "add", "packages"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "seed"], check=True)


async def _search(query: str, **kwargs) -> dict:
    from repowise.server.mcp_server import search_codebase

    return await search_codebase(query, **kwargs)


@pytest.mark.parametrize(
    ("query", "kwargs"),
    [
        ("reconcile_ledger", {}),
        ("reconcile", {"mode": "symbol"}),
        ("ledger.py", {"mode": "path"}),
        ("reconciles ledger totals against the account book", {"mode": "concept"}),
        ("where does reconcile_ledger compute totals", {"mode": "hybrid"}),
        ("'ledger-mode'", {}),
        ("reconcile_ledger|ledger-mode", {}),
        (r"def reconcile_\w+\(", {}),
    ],
)
async def test_every_search_stays_inside_the_scope(monorepo, query, kwargs):
    everywhere = json.dumps(await _search(query, limit=20, **kwargs))
    scoped = json.dumps(await _search(query, limit=20, scope="packages/ui/", **kwargs))

    assert _API in everywhere and _UIKIT in everywhere
    assert _UI in scoped
    assert _API not in scoped and _UIKIT not in scoped


async def test_complete_lines_are_every_match_in_the_scope(monorepo):
    result = await _search("'ledger-mode'", scope="packages/ui, packages/uikit")

    assert [(r["path"], r["line"]) for r in result["lines"]] == [(_UI, 2), (_UIKIT, 2)]
    assert result["complete"] is True


async def test_uses_in_the_scope_are_listed_for_a_name_defined_outside_it(monorepo, tmp_path):
    (tmp_path / "packages/ui/view.py").write_text("total = settle_account()\n", encoding="utf-8")

    result = await _search("settle_account", scope="packages/ui")

    # An edit the index has not seen may also export the symbol under another name.
    assert [(r["path"], r["line"]) for r in result["lines"]] == [("packages/ui/view.py", 1)]
    assert result["reasons"] == ["unindexed edits name it: packages/ui/view.py"]


async def test_reading_the_scope_settles_no_doubt_of_the_edit_set(monorepo, tmp_path):
    renamed = "renamed on import or export: packages/ui/view.py"
    read = "member: calls through untyped receivers are not scanned"
    served = ([], [renamed, read])

    with searching_in("packages/ui"):
        _rows, reasons = await _in_scope_lines(served, tmp_path, ["settle_account"])

    assert reasons == [renamed, read]


def _commit_files(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", *files], check=True)
    subprocess.run([*git, "commit", "-qm", "more"], check=True)


async def test_a_document_that_names_a_symbol_defined_elsewhere_is_listed(monorepo, tmp_path):
    text = "Use settle_account as the entry.\n\u8c03\u7528settle_account\u7ed3\u7b97\nunsettle_account\nsettle_account\u00e9\n"
    _commit_files(tmp_path, {"docs/guide.md": text})

    result = await _search("settle_account", scope="docs")

    assert [r["line"] for r in result["lines"]] == [1, 2]
    assert result["complete"] is True


async def test_a_file_outside_the_scope_does_not_make_its_lines_incomplete(monorepo, tmp_path):
    _commit_files(tmp_path, {"packages/uikit/jobs.yaml": "run: settle_account\n"})

    everywhere = await _search("settle_account")
    scoped = await _search("settle_account", scope="packages/api")

    assert everywhere["reasons"] == ["an unscanned file names it: packages/uikit/jobs.yaml"]
    assert {r["path"] for r in scoped["lines"]} == {_API}
    assert scoped["complete"] is True


async def test_every_name_of_the_query_is_read_in_the_scope(monorepo, tmp_path):
    _commit_files(tmp_path, {"packages/ui/d.py": "foo_bar = settle_account()\nfoo_bar += 1\n"})

    result = await _search("settle_account foo_bar", scope="packages/ui")

    assert {r["line"] for r in result["lines"]} == {1, 2}


async def test_another_symbol_of_the_name_in_the_scope_is_listed_whole(monorepo, tmp_path):
    text = "def settle_account():\n    pass\nsettle_account()\n"
    _commit_files(tmp_path, {"packages/ui/own.py": text})

    result = await _search("settle_account", scope="packages/ui")

    assert {r["line"] for r in result["lines"]} == {1, 3}


_OWN_JS = "function settle_account() {}\n"


@pytest.mark.parametrize(
    ("path", "text", "renamed"),
    [
        (
            "own.py",
            "from api.ledger import settle_account as g\ndef settle_account():\n    return g()\n",
            True,
        ),
        ("own.js", "const { settle_account: g } = require('../api');\n" + _OWN_JS, True),
        ("own.js", "const {\n  settle_account: g,\n} = require('../api');\n" + _OWN_JS, True),
        ("own.js", "const { settle_account: g } = await import('../api');\n" + _OWN_JS, True),
        ("own.js", "export {\n  settle_account as g,\n} from '../api';\n" + _OWN_JS, True),
        ("own.js", _OWN_JS + "export { settle_account as g };\n", False),
        ("own.js", _OWN_JS + "const all = { settle_account: g };\n", False),
    ],
)
async def test_a_file_with_its_own_symbol_may_import_the_other_under_another_name(
    monorepo, tmp_path, path, text, renamed
):
    _commit_files(tmp_path, {f"packages/ui/{path}": text})

    result = await _search("settle_account", scope="packages/ui")

    assert len(result["lines"]) == 2
    assert result["complete"] is not renamed
    assert result.get("reasons", []) == (
        [f"an unscanned file names it: packages/ui/{path}"] if renamed else []
    )


async def test_a_name_many_symbols_share_may_be_used_under_another(monorepo, session, tmp_path):
    files = {f"packages/api/m{n}.py": "def go_run():\n    pass\n" for n in range(4)}
    for path in files:
        session.add_all(_symbol("repo1", path, "go_run", 1))
    await session.commit()
    _commit_files(tmp_path, {**files, "packages/ui/a.py": "from api.m0 import go_run as g\ng()\n"})

    result = await _search("go_run", scope="packages/ui")

    assert [r["line"] for r in result["lines"]] == [1]
    assert result["complete"] is False
    assert result["reasons"] == [
        "4 symbols share this name: uses under another name are not searched"
    ]


async def test_a_qualified_name_does_not_list_the_scope_s_other_symbols(
    monorepo, session, tmp_path
):
    session.add_all(_symbol("repo1", _API, "Engine.run", 5))
    await session.commit()
    _commit_files(
        tmp_path,
        {
            "packages/ui/job.py": "def run():\n    pass\n",
            "packages/ui/README.md": "See Engine.run.\n",
        },
    )

    result = await _search("Engine.run", scope="packages/ui")

    assert [r["path"] for r in result["lines"]] == ["packages/ui/README.md"]


async def test_a_directory_above_the_scope_is_not_a_hit(monorepo):
    for mode in ("auto", "path"):
        result = await _search("packages", scope="packages/ui", mode=mode)
        assert all(r.get("path") != "packages" for r in result["results"])


async def test_a_name_defined_outside_the_scope_is_said_to_be_indexed(monorepo):
    result = await _search("settle_account", scope="packages/ui")

    assert result["results"] == []
    assert "'settle_account' is indexed but not as scope=packages/ui/" in result["note"]


async def test_nothing_found_in_the_scope_says_where_it_looked(monorepo):
    result = await _search("'no-such-text'", scope="packages/ui")

    assert not result["results"] and not result["lines"]
    assert result["scope_note"].startswith("Searched packages/ui/ only")


async def test_a_scope_the_index_lacks_names_the_nearest_directories(monorepo):
    result = await _search("reconcile_ledger", scope="packages/uii")

    assert result["results"] == []
    assert "packages/uii/ holds no indexed file, so nothing was searched" in result["note"]
    assert result["scope_suggestions"][0] == "packages/ui/"
    assert "lines" not in result


async def test_a_missing_prefix_beside_an_indexed_one_is_named(monorepo):
    result = await _search("reconcile_ledger", scope="packages/ui, packages/gone")

    assert result["scope_note"] == (
        "packages/gone/ holds no indexed file; searched packages/ui/ only."
    )
    assert _UI in json.dumps(result["results"])


@pytest.mark.parametrize("scope", [None, "", " ", ".", "./", ","])
async def test_no_scope_answers_as_before(monorepo, scope):
    plain = await _search("reconcile_ledger")
    result = await _search("reconcile_ledger", scope=scope)

    assert result["results"] == plain["results"] and result["lines"] == plain["lines"]
    assert not {"scope_note", "scope_suggestions"} & set(result)


def _commit(ctx, rel: str, text: str) -> None:
    path = Path(ctx.path) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    for args in (["add", rel], ["commit", "-qm", f"add {rel}"]):
        subprocess.run(["git", *args], cwd=ctx.path, check=True, capture_output=True)


async def test_a_workspace_search_reads_the_scope_in_every_repo(workspace_mcp):  # noqa: F811
    for alias in ("backend", "frontend"):
        ctx = await workspace_mcp.get(alias)
        _commit(ctx, "src/flag.py", "zanzibarflux = 1\n")
        _commit(ctx, "docs/guide.md", "Flip zanzibarflux.\n")

    result = await _search("zanzibarflux", repo="all", scope="src")

    assert [(r["repo"], r["path"]) for r in result["lines"]] == [
        ("backend", "src/flag.py"),
        ("frontend", "src/flag.py"),
    ]
    assert result["complete"] is True


async def test_a_workspace_scope_one_repo_holds_searches_that_repo(workspace_mcp):  # noqa: F811
    _commit(await workspace_mcp.get("frontend"), "docs/guide.md", "Flip zanzibarflux.\n")
    _commit(await workspace_mcp.get("backend"), "src/flag.py", "zanzibarflux = 1\n")

    result = await _search("zanzibarflux", repo="all", scope="docs")

    assert [(r["repo"], r["path"]) for r in result["lines"]] == [("frontend", "docs/guide.md")]
    assert "scope_note" not in result


async def test_a_workspace_scope_no_repo_holds_says_so(workspace_mcp):  # noqa: F811
    result = await _search("probe", repo="all", scope="srcs")

    assert result["results"] == []
    assert "srcs/ holds no indexed file" in result["note"]
    assert result["scope_suggestions"] == ["src/"]
