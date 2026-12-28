"""search_codebase returns the source lines an identifier or literal query names."""

from __future__ import annotations

import inspect
import shutil
import subprocess
import time
from datetime import UTC, datetime

import pytest

from repowise.core.persistence.models import GraphEdge, GraphNode, Page, WikiSymbol
from repowise.core.test_paths import is_test_related_path
from repowise.server.mcp_server import _edit_sites, _line_hits, _meta, _state
from repowise.server.mcp_server._budget import enforce_response_budget
from repowise.server.mcp_server.tool_search import search_codebase
from repowise.server.mcp_server.tool_search.tool import _cut_loose_symbols

_NOW = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)

_FILES = {
    "pkg/catalog.py": "PORT = 47821\nGREETING = 'hello there'\n\ndef backend_of(name):\n    return name\n",
    "app/widget.py": (
        "from pkg.catalog import backend_of\n"
        "\n"
        "def run():\n"
        "    connect(47821)\n"
        "    print('hello there')\n"
        "    return backend_of('m')\n"
        "x = 147821\n"
        'USER_AGENT = "acme-cli/0.1.0"\n'
    ),
}


_REAL_DIRTY = _meta._working_tree_dirty_paths


def _dirty(monkeypatch, paths: frozenset[str]) -> None:
    for module in (_edit_sites, _meta):
        monkeypatch.setattr(module, "_working_tree_dirty_paths", lambda _p: paths)


@pytest.fixture
async def tree(setup_mcp, session, tmp_path, monkeypatch):
    _dirty(monkeypatch, frozenset())
    for rel, text in _FILES.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    # Committed but never indexed: the scan must still read it.
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "config.yaml").write_text("server:\n  port: 47821\n", encoding="utf-8")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "pkg", "app", "deploy"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "seed"], check=True)
    rid = setup_mcp
    session.add_all(
        [
            *(
                GraphNode(
                    id=f"lh_file_{i}",
                    repository_id=rid,
                    node_id=rel,
                    node_type="file",
                    language="python",
                    created_at=_NOW,
                )
                for i, rel in enumerate(_FILES)
            ),
            GraphNode(
                id="lh_sym",
                repository_id=rid,
                node_id="pkg/catalog.py::backend_of",
                node_type="symbol",
                name="backend_of",
                file_path="pkg/catalog.py",
                kind="function",
                language="python",
                start_line=4,
                end_line=5,
                created_at=_NOW,
            ),
            GraphEdge(
                id="lh_e1",
                repository_id=rid,
                source_node_id="app/widget.py",
                target_node_id="pkg/catalog.py",
                edge_type="imports",
                imported_names_json='["backend_of"]',
                confidence=1.0,
                created_at=_NOW,
            ),
            GraphEdge(
                id="lh_e2",
                repository_id=rid,
                source_node_id="app/widget.py::run",
                target_node_id="pkg/catalog.py::backend_of",
                edge_type="calls",
                call_lines_json="[6]",
                confidence=0.95,
                created_at=_NOW,
            ),
        ]
    )
    await session.commit()
    return tmp_path


def _rows(out):
    return [(r["path"], r["line"], r["kind"]) for r in out["lines"]]


@pytest.mark.asyncio
async def test_identifier_query_returns_its_edit_set(tree):
    out = await search_codebase("backend_of", mode="symbol")

    assert _rows(out) == [
        ("pkg/catalog.py", 4, "definition"),
        ("app/widget.py", 1, "import"),
        ("app/widget.py", 6, "call"),
    ]
    assert out["complete"] is True
    assert "reasons" not in out
    assert set(out["lines"][0]) == {"path", "line", "kind", "text"}


@pytest.mark.asyncio
async def test_literal_number_is_scanned_with_definition_first(tree):
    out = await search_codebase("47821")

    # Word-bounded: 147821 is not a match. deploy/config.yaml is committed but
    # never indexed, and is read all the same. A data file's key is no definition.
    assert _rows(out) == [
        ("pkg/catalog.py", 1, "definition"),
        ("app/widget.py", 4, "match"),
        ("deploy/config.yaml", 2, "match"),
    ]
    assert out["lines"][0]["text"] == "PORT = 47821"
    assert out["complete"] is True


@pytest.mark.asyncio
async def test_slash_literal_falls_back_from_path_mode(tree):
    out = await search_codebase("acme-cli/0.1.0")

    assert _rows(out) == [("app/widget.py", 8, "definition")]
    assert out["complete"] is True


@pytest.mark.asyncio
async def test_slash_literal_is_scanned_in_hybrid_mode(tree):
    out = await search_codebase("acme-cli/0.1.0", mode="hybrid")

    assert _rows(out) == [("app/widget.py", 8, "definition")]
    assert out["complete"] is True


@pytest.mark.asyncio
async def test_matching_path_query_does_not_add_line_hits(tree, session, setup_mcp):
    # Path mode matches indexed file pages, so the file needs one to be found.
    session.add(
        Page(
            id="file_page:app/widget.py",
            repository_id=setup_mcp,
            page_type="file_page",
            title="Widget",
            content="# Widget",
            target_path="app/widget.py",
            source_hash="widget",
            model_name="mock",
            provider_name="mock",
            generation_level=2,
            confidence=0.8,
            freshness_status="fresh",
            metadata_json="{}",
            created_at=_NOW,
            updated_at=_NOW,
        )
    )
    await session.commit()
    out = await search_codebase("app/widget.py", mode="path")

    assert any(result["path"] == "app/widget.py" for result in out["results"])
    assert "lines" not in out


@pytest.mark.parametrize("query", ["SomeName", "./", "../"])
@pytest.mark.asyncio
async def test_unmatched_path_query_only_falls_back_for_slash_literals(tree, query):
    out = await search_codebase(query, mode="path")

    assert out["results"] == []
    assert "lines" not in out


@pytest.mark.asyncio
async def test_quoted_string_is_scanned_as_a_substring(tree):
    out = await search_codebase('"hello there"')

    assert _rows(out) == [("pkg/catalog.py", 2, "definition"), ("app/widget.py", 5, "match")]
    assert out["complete"] is True


@pytest.mark.asyncio
async def test_a_name_with_no_symbol_but_live_lines_is_not_reported_missing(tree):
    """The symbol stage's miss advice is written before any line is read.

    Next to the lines it found, "recheck the spelling" and "grep the name" say
    the opposite of what the reply holds; ``exact_match`` still says no symbol.
    """
    out = await search_codebase("connect", mode="symbol")

    assert _rows(out) == [("app/widget.py", 4, "match")]
    assert out["complete"] is True
    assert out["exact_match"] is False
    assert "grep_hint" not in out
    assert "note" not in out


def test_fuzzy_results_beside_literal_lines_keep_a_short_label():
    out = {"results": [{"name": "connect_pool"}], "exact_match": False, "note": "x", "grep_hint": "y"}

    _line_hits._reconcile_symbol_miss(out, literal_scan=True)

    assert "grep_hint" not in out
    assert "other symbols" in out["note"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "symbol_kind", "kept"),
    [
        ("connect", None, 3),  # used, never defined
        (r"connect\(", None, 5),  # a pattern
        ("nowhere", None, 5),  # no line to read instead
        ("run", "class", 5),  # defined, and hidden by the kind filter
    ],
)
async def test_similar_names_are_cut_only_beside_the_lines_of_an_undefined_name(
    tree, setup_mcp, session, query, symbol_kind, kept
):
    stem = "connect" if query.startswith("connect") else query
    symbols = [(f"lib/m{i}.py", f"{stem}_{i}", "class", 1) for i in range(5)]
    session.add_all(
        WikiSymbol(
            repository_id=setup_mcp,
            file_path=path,
            symbol_id=f"{path}::{name}",
            name=name,
            qualified_name=name,
            kind=kind,
            signature=name,
            start_line=line,
            end_line=line + 1,
            language="python",
        )
        for path, name, kind, line in [*symbols, ("app/widget.py", "run", "function", 3)]
    )
    await session.commit()

    out = await search_codebase(query, mode="symbol", symbol_kind=symbol_kind)

    assert len(out["results"]) == kept
    assert out.get("fuzzy_omitted", 0) == 5 - kept
    assert "candidates" not in out


@pytest.mark.parametrize(
    ("names", "kind", "kept"), [(set(), "match", 3), ({"run"}, "match", 5), (set(), "definition", 5)]
)
def test_an_indexed_or_defined_name_keeps_its_similar_names(names, kind, kept):
    out = {
        "results": [{"path": f"{i}.py"} for i in range(5)],
        "lines": [{"kind": kind}],
        "exact_match": False,
    }

    _cut_loose_symbols(out, "Run", names)

    assert len(out["results"]) == kept


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("lib.Open", "open"),
        ("open(", "open"),
        ('"open"', "open"),
        ("lib.$open", "$open"),
        ("file.open!", "open!"),
    ],
)
def test_a_symbol_with_the_last_name_of_the_query_is_never_cut(query, name):
    names = ["open_a", "open_b", "open_c", "open_d", name]
    out = {
        "results": [{"name": n, "path": f"{n}.py"} for n in names],
        "lines": [{"kind": "match"}],
        "exact_match": False,
    }

    _cut_loose_symbols(out, query, {name})

    assert [r["name"] for r in out["results"]] == ["open_a", "open_b", "open_c", name]
    assert out["fuzzy_omitted"] == 1


@pytest.mark.asyncio
async def test_a_name_with_no_symbol_and_no_lines_keeps_its_miss_advice(tree):
    out = await search_codebase("disconnect", mode="symbol")

    assert out["lines"] == [] and out["complete"] is True
    # The miss is still named; the scan listed every literal match (none), so
    # there is nothing left to sweep with Grep.
    assert "'disconnect'" in out["note"]
    assert "grep_hint" not in out
    assert "Grep" not in out["note"]


@pytest.mark.asyncio
async def test_cap_hit_marks_lines_incomplete(tree, monkeypatch):
    monkeypatch.setattr(_line_hits, "MAX_LINES_PER_FILE", 0)
    monkeypatch.setattr(_line_hits, "SMALL_SET_LINES", 0)

    out = await search_codebase("47821")

    assert out["lines"] == []
    assert out["complete"] is False
    assert any("over 0 lines" in r for r in out["reasons"])


@pytest.mark.asyncio
async def test_prose_query_gets_no_lines(tree):
    out = await search_codebase("how is the connection port chosen")

    assert "lines" not in out
    assert "complete" not in out


@pytest.mark.asyncio
async def test_uncommitted_unindexed_file_is_scanned(tree):
    (tree / "app" / "new.py").write_text("retry(47821)\n", encoding="utf-8")

    out = await search_codebase("47821")

    assert ("app/new.py", 1, "match") in _rows(out)
    assert out["complete"] is True


@pytest.mark.asyncio
async def test_unindexed_file_is_read_from_the_served_checkout(
    tree, setup_mcp, tmp_path_factory, monkeypatch
):
    # The stored local_path (tree) is an older copy; the server serves another.
    tree_repo_id = setup_mcp
    for module in (_edit_sites, _meta):
        monkeypatch.setattr(module, "_working_tree_dirty_paths", _REAL_DIRTY)
    served = tmp_path_factory.mktemp("served") / "repo"
    shutil.copytree(tree, served)
    (served / ".repowise").mkdir()
    (served / "app" / "later.py").write_text(
        "from pkg.catalog import backend_of\n\nbackend_of('x')\n", encoding="utf-8"
    )
    monkeypatch.setattr(_state, "_repo_path", str(served))
    monkeypatch.setattr(_state, "_served_repo_id", tree_repo_id)
    _meta._dirty_paths_cache.clear()

    out = await search_codebase("backend_of", mode="symbol")

    assert {"app/later.py", "app/widget.py"} <= {r["path"] for r in out["lines"]}


@pytest.mark.asyncio
async def test_binary_holding_the_token_and_undecodable_text_are_reported(tree):
    (tree / "logo.png").write_bytes(b"\x89PNG\x00\x00none")
    out = await search_codebase("47821")
    assert out["complete"] is True

    (tree / "logo.png").write_bytes(b"\x89PNG\x00\x0047821")
    out = await search_codebase("47821")
    assert out["complete"] is False
    assert "1 binary files contain the token" in out["reasons"]

    (tree / "logo.png").unlink()
    (tree / "notes.txt").write_bytes("café 47821".encode("latin-1"))
    out = await search_codebase("café")
    assert out["complete"] is False
    assert "1 non-UTF-8 text files not scanned" in out["reasons"]


@pytest.mark.asyncio
async def test_tracked_latin1_match_is_incomplete_even_if_argv_loses_surrogates(tree, monkeypatch):
    (tree / "deploy/config.yaml").write_bytes(b"name: caf\xe9\n")
    real_run = subprocess.run

    def lossy_argv(cmd, *args, **kwargs):
        if "grep" in cmd:
            cmd = [
                arg.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
                for arg in cmd
            ]
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", lossy_argv)
    out = await search_codebase("café")

    assert out["lines"] == []
    assert out["complete"] is False
    assert "1 non-UTF-8 text files not scanned" in out["reasons"]


@pytest.mark.asyncio
async def test_explicit_excludes_make_the_scan_incomplete(tree):
    (tree / ".repowise").mkdir(exist_ok=True)
    (tree / ".repowise" / "config.yaml").write_text(
        "exclude_patterns:\n  - deploy/\n", encoding="utf-8"
    )

    out = await search_codebase("47821")

    assert "deploy/config.yaml" not in {r["path"] for r in out["lines"]}
    assert out["complete"] is False
    assert "excluded paths not scanned" in out["reasons"]


@pytest.mark.asyncio
async def test_too_many_exact_symbols_list_the_definitions(tree, session):
    rid = (await session.get(GraphNode, "lh_sym")).repository_id
    session.add_all(
        GraphNode(
            id=f"lh_dup_{i}",
            repository_id=rid,
            node_id=f"pkg/m{i}.py::backend_of",
            node_type="symbol",
            name="backend_of",
            file_path=f"pkg/m{i}.py",
            kind="function",
            language="python",
            start_line=1,
            end_line=2,
            created_at=_NOW,
        )
        for i in range(3)
    )
    await session.commit()

    for i in range(3):
        (tree / "pkg" / f"m{i}.py").write_text("def backend_of(name):\n    return name\n")

    out = await search_codebase("backend_of", mode="symbol", limit=2)

    # Between them results and lines name each of the 4 definitions once.
    in_results = {(r["path"], r["start_line"]) for r in out["results"] if r.get("type") == "symbol"}
    in_lines = {(r["path"], r["line"]) for r in out["lines"]}
    assert {r["kind"] for r in out["lines"]} == {"definition"}
    assert not in_results & in_lines
    assert in_results | in_lines == {
        ("pkg/catalog.py", 4), ("pkg/m0.py", 1), ("pkg/m1.py", 1), ("pkg/m2.py", 1)
    }
    assert out["complete"] is False
    assert out["reasons"][0].startswith("4 symbols share this name: definitions only")


def test_budget_dropping_lines_is_never_complete():
    row = {"path": "src/a.py", "line": 1, "kind": "match", "text": "x" * 160}
    result = {
        "results": [],
        "mode": "symbol",
        "lines": [dict(row, line=i) for i in range(400)],
        "complete": True,
        "_meta": {},
    }

    out = enforce_response_budget(
        "search_codebase",
        result,
        signature=inspect.signature(search_codebase),
        args=(),
        kwargs={"query": "x"},
    )

    assert "lines" not in out
    assert out["complete"] is False
    assert "lines cut to fit the response budget" in out["reasons"]


def test_lines_gone_without_a_total_stamp_still_flip_complete():
    result = {"results": [], "complete": True, "_meta": {}}

    _line_hits._lines_after_budget(result)

    assert result["complete"] is False
    assert result["reasons"] == ["lines cut to fit the response budget"]


def test_oversized_binary_is_streamed_for_the_token(tmp_path, monkeypatch):
    monkeypatch.setattr(_line_hits, "_MAX_FILE_BYTES", 100)
    (tmp_path / "blob.bin").write_bytes(b"\x00" * 300)
    assert _line_hits.scan_literal(tmp_path, ["blob.bin"], "47821", True) == ([], [])

    (tmp_path / "blob.bin").write_bytes(b"\x00" * 300 + b"47821")
    _, reasons = _line_hits.scan_literal(tmp_path, ["blob.bin"], "47821", True)
    assert reasons == ["1 binary files contain the token"]


def test_stream_finds_a_needle_split_across_chunks(tmp_path):
    path = tmp_path / "blob.bin"
    path.write_bytes(b"\x00" * 6 + b"47821" + b"\x00" * 6)
    with open(path, "rb") as fh:
        assert _line_hits._stream_contains(fh, b"47821", chunk=8)
        assert not _line_hits._stream_contains(fh, b"99999", chunk=8)


def test_paths_that_leave_the_root_are_refused(tmp_path):
    assert not _line_hits._inside("../secret")
    assert not _line_hits._inside(str(tmp_path / "a.py"))
    assert not _line_hits._inside("/etc/passwd")
    assert _line_hits._inside("src/a.py")
    _, reasons = _line_hits.scan_literal(tmp_path, ["../x.py"], "x", True)
    assert reasons == ["unreadable: ../x.py"]


def test_definition_patterns():
    rows, reasons = _line_hits.scan_literal(
        _line_hits.Path(__file__).parent, [], "x", True
    )
    assert rows == [] and reasons == []
    word = _line_hits._definition_re("MAX_SIZE", True)
    assert word.search("MAX_SIZE = 3")
    assert word.search("  max_size: 3") is None
    assert word.search("export const MAX_SIZE = 3")
    assert word.search("if MAX_SIZE == 3:") is None
    value = _line_hits._definition_re("47821", True)
    assert value.search('  "port": 47821,')
    assert value.search("const PORT: number = 47821;")
    assert value.search("connect(port=47821)") is None


def _importer(session, rid: str, rel: str, target: str, names: str, language: str) -> None:
    session.add_all(
        [
            GraphNode(
                id=f"lh_file_{rel}",
                repository_id=rid,
                node_id=rel,
                node_type="file",
                language=language,
                is_test=is_test_related_path(rel, language),
                created_at=_NOW,
            ),
            GraphEdge(
                id=f"lh_imp_{rel}",
                repository_id=rid,
                source_node_id=rel,
                target_node_id=target,
                edge_type="imports",
                imported_names_json=names,
                confidence=1.0,
                created_at=_NOW,
            ),
        ]
    )


@pytest.mark.asyncio
async def test_mock_heavy_python_test_collapses_into_recoverable_counts(tree, session, setup_mcp):
    (tree / "tests").mkdir()
    (tree / "tests" / "test_widget.py").write_text(
        "from pkg.catalog import backend_of\n"
        + "".join(f"mock.patch('pkg.catalog.backend_of', side_effect={i})\n" for i in range(20)),
        encoding="utf-8",
    )
    _importer(session, setup_mcp, "tests/test_widget.py", "pkg/catalog.py", '["backend_of"]', "python")
    await session.commit()

    out = await search_codebase("backend_of", mode="symbol")

    cap = _edit_sites.MAX_REFERENCES_PER_FILE
    assert _rows(out) == [
        ("pkg/catalog.py", 4, "definition"),
        ("app/widget.py", 1, "import"),
        ("app/widget.py", 6, "call"),
        ("tests/test_widget.py", 1, "import"),
        *(("tests/test_widget.py", n, "string") for n in range(2, 2 + cap)),
    ]
    assert out["lines_omitted"] == 20 - cap
    assert "lines_omitted_by_file" not in out
    assert out["complete"] is False
    assert any("lines_omitted counts them" in r for r in out["reasons"])
    assert out["_meta"]["omitted"]["refs"]


@pytest.mark.asyncio
async def test_a_small_reference_set_is_served_whole(tree, session, setup_mcp):
    (tree / "tests").mkdir()
    (tree / "tests" / "test_widget.py").write_text(
        "from pkg.catalog import backend_of\n" + "mock(backend_of)\n" * 6, encoding="utf-8"
    )
    _importer(session, setup_mcp, "tests/test_widget.py", "pkg/catalog.py", '["backend_of"]', "python")
    await session.commit()

    out = await search_codebase("backend_of", mode="symbol")

    refs = [r for r in _rows(out) if r[0] == "tests/test_widget.py" and r[2] == "reference"]
    assert len(refs) == 6
    assert out["complete"] is True
    assert "lines_omitted_by_file" not in out


@pytest.mark.asyncio
async def test_mock_heavy_typescript_test_sorts_after_the_real_user(tree, session, setup_mcp):
    files = {
        "web/a.ts": "export function pick(x: number): number { return x }\n",
        "web/a.test.ts": "import { pick } from './a'\n" + "vi.mocked(pick).mockReturnValue(1)\n" * 30,
        "web/b.ts": "import { pick } from './a'\nexport const run = () => [pick]\n",
    }
    for rel, text in files.items():
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text(text, encoding="utf-8")
    session.add(
        GraphNode(
            id="lh_ts_sym",
            repository_id=setup_mcp,
            node_id="web/a.ts::pick",
            node_type="symbol",
            name="pick",
            file_path="web/a.ts",
            kind="function",
            language="typescript",
            start_line=1,
            end_line=1,
            created_at=_NOW,
        )
    )
    for rel in ("web/a.test.ts", "web/b.ts"):
        _importer(session, setup_mcp, rel, "web/a.ts", '["pick"]', "typescript")
    await session.commit()

    out = await search_codebase("pick", mode="symbol")

    paths = [p for p, _n, _k in _rows(out)]
    assert ("web/b.ts", 2, "reference") in _rows(out)
    assert paths.index("web/b.ts") < paths.index("web/a.test.ts")
    assert paths.count("web/a.test.ts") == 1 + _edit_sites.MAX_REFERENCES_PER_FILE
    assert out["lines_omitted"] == 30 - _edit_sites.MAX_REFERENCES_PER_FILE
    assert out["complete"] is False


@pytest.mark.asyncio
async def test_call_sites_are_never_collapsed(tree, session, setup_mcp):
    for i in range(4):
        rel = f"svc/user{i}.py"
        (tree / "svc").mkdir(exist_ok=True)
        (tree / rel).write_text(
            "from pkg.catalog import backend_of\n" + "backend_of(1)\n" * 6, encoding="utf-8"
        )
        _importer(session, setup_mcp, rel, "pkg/catalog.py", '["backend_of"]', "python")
        session.add(
            GraphEdge(
                id=f"lh_call_{i}",
                repository_id=setup_mcp,
                source_node_id=f"{rel}::run",
                target_node_id="pkg/catalog.py::backend_of",
                edge_type="calls",
                call_lines_json="[2, 3, 4, 5, 6, 7]",
                confidence=0.95,
                created_at=_NOW,
            )
        )
    await session.commit()

    out = await search_codebase("backend_of", mode="symbol")

    calls = [r for r in _rows(out) if r[2] == "call" and r[0].startswith("svc/")]
    assert len(calls) == 4 * 6
    assert out["complete"] is True
    assert "lines_omitted_by_file" not in out
    assert "omitted" not in out["_meta"]


def test_literal_rows_are_not_collapsed():
    rows = [{"path": "a.py", "line": n, "kind": "match", "text": "x"} for n in range(5)]
    assert _edit_sites._cap_references_per_file(rows) == rows


async def _mocking_tests(tree, session, rid, target, name, ext, language, n=8):
    """*n* test files that each import *name* and mock it six times."""
    head = f"from pkg.catalog import {name}\n" if ext == "py" else f"import {{ {name} }} from '../web/a'\n"
    for i in range(n):
        rel = f"tests/test_user{i}.{ext}" if ext == "py" else f"tests/user{i}.test.{ext}"
        (tree / "tests").mkdir(exist_ok=True)
        (tree / rel).write_text(head + f"mock({name})\n" * 6, encoding="utf-8")
        _importer(session, rid, rel, target, f'["{name}"]', language)
    await session.commit()


def _recording_collector(monkeypatch):
    added: list = []

    class Recording(_line_hits.OmissionCollector):
        def add(self, label, rows, *a, **kw):
            added.extend(rows)
            return super().add(label, rows, *a, **kw)

    monkeypatch.setattr(_line_hits, "OmissionCollector", Recording)
    return added


def _assert_mixed_bound(out, hidden, n_files):
    assert len(out["lines"]) == _line_hits.MAX_LINES_MIXED
    assert out["complete"] is False
    assert _line_hits.OVER_LINES_MIXED in out["reasons"]
    assert out["_meta"]["omitted"]["refs"]
    ranks = [_line_hits._MIXED_KIND_ORDER[r["kind"]] for r in out["lines"]]
    assert ranks == sorted(ranks)
    # A count, not a per-file map; the rows themselves are in the omission chunk.
    assert out["lines_omitted"] == len(hidden)
    assert "lines_omitted_by_file" not in out
    assert len({r["path"] for r in hidden}) == n_files
    # Everything not shown is in the omission chunk, nothing twice.
    shown = {(r["path"], r["line"]) for r in out["lines"]}
    assert not shown & {(r["path"], r["line"]) for r in hidden}


@pytest.mark.asyncio
async def test_mixed_python_query_bounds_lines_and_omitted_files(tree, session, setup_mcp, monkeypatch):
    await _mocking_tests(tree, session, setup_mcp, "pkg/catalog.py", "backend_of", "py", "python")
    hidden = _recording_collector(monkeypatch)

    out = await search_codebase("where backend_of is mocked", mode="hybrid")

    # Calls before imports, production before test within each kind.
    assert _rows(out)[:4] == [
        ("pkg/catalog.py", 4, "definition"),
        ("app/widget.py", 6, "call"),
        ("app/widget.py", 1, "import"),
        ("tests/test_user0.py", 1, "import"),
    ]
    _assert_mixed_bound(out, hidden, n_files=8)
    assert len(out["lines"]) + len(hidden) == 3 + 8 * 7


@pytest.mark.asyncio
async def test_mixed_typescript_query_bounds_lines_and_omitted_files(
    tree, session, setup_mcp, monkeypatch
):
    (tree / "web").mkdir()
    (tree / "web" / "a.ts").write_text(
        "export function pickModel(x: number): number { return x }\n", encoding="utf-8"
    )
    session.add(
        GraphNode(
            id="lh_ts_mixed",
            repository_id=setup_mcp,
            node_id="web/a.ts::pickModel",
            node_type="symbol",
            name="pickModel",
            file_path="web/a.ts",
            kind="function",
            language="typescript",
            start_line=1,
            end_line=1,
            created_at=_NOW,
        )
    )
    await _mocking_tests(tree, session, setup_mcp, "web/a.ts", "pickModel", "ts", "typescript", n=7)
    hidden = _recording_collector(monkeypatch)

    out = await search_codebase("pickModel mock setup", mode="hybrid")

    assert out["lines"][0]["path"] == "web/a.ts"
    _assert_mixed_bound(out, hidden, n_files=7)


@pytest.mark.asyncio
async def test_single_name_keeps_the_full_cap_and_counts_the_omitted(tree, session, setup_mcp):
    await _mocking_tests(tree, session, setup_mcp, "pkg/catalog.py", "backend_of", "py", "python")

    out = await search_codebase("backend_of", mode="symbol")

    cap = _edit_sites.MAX_REFERENCES_PER_FILE
    assert len(out["lines"]) == 3 + 8 * (1 + cap)
    assert out["lines_omitted"] == 8 * (6 - cap)
    assert not any(r == _line_hits.OVER_LINES_MIXED for r in out["reasons"])


_SCAN_TREE = {
    "docs/guide.md": "Set `retryLimit` in the config.\n",
    "docs/api/retry.md": "retryLimit: the number of retries\n",
    "src/core/retry.ts": "export const retryLimit = 3;\nuse(retryLimit);\nuse($retryLimit);\n",
    "src/net/client.py": "retryLimit = 5\nself.retryLimit_old = 1\nprint(retryLimit)\n",
    "src/my dir/sub/limits.go": "var retryLimit = 4\nfunc f() { g(retryLimit) }\n",
    "tests/test_retry.py": "assert retryLimit == 3\n",
    "README.md": "retryLimit.\n",
}


@pytest.fixture
def scan_repo(tmp_path):
    for rel, text in _SCAN_TREE.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "docs", "src"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "seed"], check=True)
    # tests/ and README.md stay untracked: git grep must still read them.
    return tmp_path


def _python_only(monkeypatch):
    monkeypatch.setattr(_line_hits, "_files_holding", lambda _root, _needle: None)


def test_git_grep_and_python_scan_serve_the_same_rows(scan_repo, monkeypatch):
    held = _line_hits._files_holding(scan_repo, "retryLimit")
    assert held is not None and "src/my dir/sub/limits.go" in held
    assert "tests/test_retry.py" in held
    via_git = _line_hits._scan_listed(scan_repo, "retryLimit", True)
    _python_only(monkeypatch)
    via_python = _line_hits._scan_listed(scan_repo, "retryLimit", True)

    assert via_git == via_python
    rows, reasons = via_git
    assert reasons == []
    found = {(r["path"], r["line"], r["kind"]) for r in rows}
    # Word-bounded on both paths: $retryLimit and retryLimit_old are other names.
    assert ("src/core/retry.ts", 3, "match") not in found
    assert ("src/net/client.py", 2, "match") not in found
    assert {
        ("src/core/retry.ts", 1, "definition"),
        ("src/core/retry.ts", 2, "match"),
        ("src/net/client.py", 1, "definition"),
        ("src/my dir/sub/limits.go", 1, "definition"),
        ("tests/test_retry.py", 1, "match"),
        ("docs/guide.md", 1, "match"),
    } <= found


def test_git_grep_paths_are_relative_to_a_nested_root(scan_repo, monkeypatch):
    root = scan_repo / "src"
    via_git = _line_hits._scan_listed(root, "retryLimit", True)
    _python_only(monkeypatch)
    assert via_git == _line_hits._scan_listed(root, "retryLimit", True)
    assert {r["path"] for r in via_git[0]} == {
        "core/retry.ts",
        "net/client.py",
        "my dir/sub/limits.go",
    }


def test_byte_budget_reads_source_before_tests_and_docs(scan_repo, monkeypatch):
    _python_only(monkeypatch)
    sizes = sorted((scan_repo / rel).stat().st_size for rel in _SCAN_TREE if rel.startswith("src/"))
    monkeypatch.setattr(_line_hits, "MAX_SCAN_BYTES", sum(sizes))

    rows, reasons = _line_hits._scan_listed(scan_repo, "retryLimit", True)

    assert {r["path"].split("/")[0] for r in rows} == {"src"}
    assert reasons == [
        f"over 0 MB: scanned 3 of {len(_SCAN_TREE)} files, source first;"
        " not scanned: docs/ 2, tests/ 1, README.md 1"
    ]


@pytest.mark.parametrize(
    "failure",
    [FileNotFoundError("git"), subprocess.TimeoutExpired("git", 5)],
    ids=["git-missing", "timeout"],
)
def test_git_failure_falls_back_to_the_python_scan(scan_repo, monkeypatch, failure):
    expected = _line_hits._scan_listed(scan_repo, "retryLimit", True)
    real_run = subprocess.run

    def broken(cmd, *args, **kwargs):
        if "grep" in cmd or isinstance(failure, FileNotFoundError):
            raise failure
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(_line_hits.subprocess, "run", broken)

    assert _line_hits._files_holding(scan_repo, "retryLimit") is None
    assert _line_hits._scan_listed(scan_repo, "retryLimit", True) == expected


def test_token_nowhere_in_the_repo_is_complete_and_empty(scan_repo):
    assert _line_hits._files_holding(scan_repo, "noSuchTokenAnywhere") == []
    assert _line_hits._scan_listed(scan_repo, "noSuchTokenAnywhere", True) == ([], [])


def test_untracked_files_match_by_word_and_glob_as_git_grep_would(scan_repo):
    (scan_repo / "notes.txt").write_text("retryLimitOld\n", encoding="utf-8")

    assert "README.md" in _line_hits._files_holding(scan_repo, "retryLimit", word=True)
    # Untracked, and holding the needle only inside a longer name.
    assert "notes.txt" in _line_hits._files_holding(scan_repo, "retryLimit")
    assert "notes.txt" not in _line_hits._files_holding(scan_repo, "retryLimit", word=True)
    docs = _line_hits._files_holding(scan_repo, "retryLimit", word=True, globs=("*.md",))
    assert sorted(docs) == ["README.md", "docs/api/retry.md", "docs/guide.md"]


def test_untracked_pruned_dirs_are_never_read(scan_repo):
    # An unignored index directory: gigabytes on a real checkout.
    (scan_repo / ".repowise").mkdir()
    (scan_repo / ".repowise" / "wiki.db").write_text("retryLimit\n", encoding="utf-8")

    held = _line_hits._files_holding(scan_repo, "retryLimit")
    assert held and not any(f.startswith(".repowise/") for f in held)


def test_one_call_lists_the_untracked_files_once(scan_repo, monkeypatch):
    real_run = subprocess.run
    listings: list[list[str]] = []

    def counting(cmd, *args, **kwargs):
        if "ls-files" in cmd:
            listings.append(cmd)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(_line_hits.subprocess, "run", counting)
    with _line_hits.line_read_memo():
        first = _line_hits._files_holding(scan_repo, "retryLimit")
        _line_hits._files_holding(scan_repo, "retryLimit", word=True)
        assert _line_hits._files_holding(scan_repo, "retryLimit") is first
    assert len(listings) == 1
    _line_hits._files_holding(scan_repo, "retryLimit")
    assert len(listings) == 2


@pytest.mark.parametrize("needle", ["a\nb", "a\0b", "café\r"])
def test_needles_git_cannot_match_literally_use_the_python_scan(scan_repo, needle):
    assert _line_hits._files_holding(scan_repo, needle) is None


def test_empty_needle_still_lists_every_nonempty_file(scan_repo):
    assert sorted(_line_hits._files_holding(scan_repo, "")) == sorted(_SCAN_TREE)


@pytest.mark.parametrize("needle", ["--café", "日本語", "café\rfoo"])
def test_non_ascii_patterns_match_literal_bytes_in_tracked_files(scan_repo, needle):
    (scan_repo / "docs/guide.md").write_bytes(needle.encode() + b"\n")
    (scan_repo / "docs/api/retry.md").write_bytes("café\n".encode())

    assert _line_hits._files_holding(scan_repo, needle) == ["docs/guide.md"]


def test_non_ascii_word_and_glob_apply_to_both_encodings(scan_repo):
    (scan_repo / "docs/guide.md").write_text("café\n", encoding="utf-8")
    (scan_repo / "docs/api/retry.md").write_bytes(b"caf\xe9\n")
    (scan_repo / "README.md").write_bytes(b"caf\xe9\n")
    (scan_repo / "src/net/client.py").write_bytes(b"caf\xe9\n")
    (scan_repo / "src/core/retry.ts").write_text("cafés\n", encoding="utf-8")
    (scan_repo / "long.md").write_bytes(b"caf\xe9s\n")

    globs = ("*.md", "*.ts")
    held = _line_hits._files_holding(scan_repo, "café", globs=globs)
    words = _line_hits._files_holding(scan_repo, "café", word=True, globs=globs)

    assert sorted(words) == ["README.md", "docs/api/retry.md", "docs/guide.md"]
    assert sorted(held) == sorted([*words, "long.md", "src/core/retry.ts"])


def test_non_ascii_needle_narrows_like_an_ascii_one(scan_repo, monkeypatch):
    (scan_repo / "src" / "net" / "client.py").write_text(
        "retryLimit = 5\n# Dernière mise à jour\n", encoding="utf-8"
    )
    needle = "Dernière mise à jour"

    held = _line_hits._files_holding(scan_repo, needle)
    assert held == ["src/net/client.py"]
    # The narrowed scan reads only the holding file and stays complete.
    rows, reasons = _line_hits._scan_listed(scan_repo, needle, True)
    assert reasons == []
    assert [(r["path"], r["line"]) for r in rows] == [("src/net/client.py", 2)]
    _python_only(monkeypatch)
    assert _line_hits._scan_listed(scan_repo, needle, True) == (rows, reasons)


def test_a_non_ascii_needle_in_a_longer_word_is_not_a_word_match(scan_repo):
    (scan_repo / "notes.txt").write_bytes("a\u00e9 b\n".encode("latin-1"))

    # The joined alternatives act as one unit, so the lookarounds bind the
    # whole body: a latin-1 file holding the needle inside a longer word is
    # not returned as holding the word.
    assert _line_hits._files_holding(scan_repo, "\u00e9") == ["notes.txt"]
    assert _line_hits._files_holding(scan_repo, "\u00e9", word=True) == []


def test_non_ascii_needle_in_a_non_utf8_file_needs_the_python_scan(scan_repo):
    (scan_repo / "docs" / "guide.md").write_bytes(
        "Dernière mise à jour\n".encode("latin-1")
    )
    needle = "Dernière mise à jour"

    # The latin-1 bytes are grepped too, so the file is narrowed onto, and the
    # reader alone can say the needle is not there in its UTF-8 spelling.
    assert _line_hits._files_holding(scan_repo, needle) == ["docs/guide.md"]
    rows, reasons = _line_hits._scan_listed(scan_repo, needle, True)
    assert rows == []
    assert "1 non-UTF-8 text files not scanned" in reasons


@pytest.mark.parametrize(
    "query, expected",
    [
        ("@pytest.mark.anyio", ("@pytest.mark.anyio", False)),
        ("def send(", ("def send(", False)),
        ('copy_with(path="/echo_headers")', ('copy_with(path="/echo_headers")', False)),
        ('@GetMapping("/owners/{ownerId}")', ('@GetMapping("/owners/{ownerId}")', False)),
        ("copy_with", ("copy_with", True)),
        ('"x y"', ('"x y"', False)),
        ("--max-file-pages", ("--max-file-pages", True)),
        ("no-distill-hook", ("no-distill-hook", True)),
        (".pyi", (".pyi", True)),
        ("response_model=", ("response_model=", True)),
        ("-1", None),
        ("Add (optional) support", None),
        ("how does foo(x) work", None),
        ("what is x=1?", None),
        ("two words", None),
    ],
)
def test_literal_reads_code_punctuation_as_a_substring(query, expected):
    assert _line_hits._literal(query) == expected


@pytest.mark.asyncio
async def test_punctuated_literals_return_their_lines(tree):
    (tree / "app" / "svc.py").write_text(
        "@pytest.mark.anyio\nasync def test_x():\n    pass\n\nclass C:\n    def send(self):\n        pass\n",
        encoding="utf-8",
    )
    git = ["git", "-C", str(tree), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", "app/svc.py"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "svc"], check=True)

    deco = await search_codebase("@pytest.mark.anyio")
    assert [(r["path"], r["line"]) for r in deco["lines"]] == [("app/svc.py", 1)]

    head = await search_codebase("def send(")
    assert [(r["path"], r["line"]) for r in head["lines"]] == [("app/svc.py", 6)]

    # An identifier inside the literal (``backend_of``) does not turn it into a symbol query.
    call = await search_codebase("backend_of('m')")
    assert [(r["path"], r["line"]) for r in call["lines"]] == [("app/widget.py", 6)]


def test_a_needle_opening_with_a_dash_is_still_narrowed_by_git_grep(scan_repo):
    (scan_repo / "src" / "cli.py").write_text('flags = ["--retry-limit"]\n', encoding="utf-8")

    assert _line_hits._files_holding(scan_repo, "--retry-limit") == ["src/cli.py"]


@pytest.mark.asyncio
async def test_flag_suffix_and_keyword_literals_return_their_lines(tree):
    (tree / "app" / "flags.py").write_text(
        'ARGS = ["--max-file-pages", "--no-distill-hook"]\n'
        'GRAMMAR = "tree-sitter-c-sharp"\n'
        'OTHER = "tree-sitter-c"\n'
        'STUBS = ("foo.pyi", ".py")\n'
        "route(response_model=Out)\n",
        encoding="utf-8",
    )

    def lines(out):
        return [(r["path"], r["line"]) for r in out["lines"]]

    assert lines(await search_codebase("--max-file-pages")) == [("app/flags.py", 1)]
    assert lines(await search_codebase("no-distill-hook")) == [("app/flags.py", 1)]
    # A hyphen after a hyphenated name continues it: tree-sitter-c-sharp is another name.
    assert lines(await search_codebase("tree-sitter-c")) == [("app/flags.py", 3)]
    assert lines(await search_codebase(".pyi")) == [("app/flags.py", 4)]
    assert lines(await search_codebase("response_model=")) == [("app/flags.py", 5)]


@pytest.mark.asyncio
async def test_a_quoted_token_is_the_string_in_any_quote_style(tree):
    (tree / "app" / "kinds.py").write_text(
        'RECEIVERS = {"cls", \'self\'}\n'
        "def make(cls):\n"
        "    return cls\n"
        "LABEL = 'cls'\n"
        "STYLE = 'clsx'\n",
        encoding="utf-8",
    )

    out = await search_codebase('"cls"')

    assert [(r["path"], r["line"]) for r in out["lines"]] == [
        ("app/kinds.py", 4),
        ("app/kinds.py", 1),
    ]
    assert out["complete"] is True


@pytest.mark.asyncio
async def test_a_quoted_token_no_string_holds_falls_back_to_the_word(tree):
    (tree / "app" / "net.py").write_text("def close():\n    disconnect()\n", encoding="utf-8")

    out = await search_codebase('"connect"')

    assert [(r["path"], r["line"]) for r in out["lines"]] == [("app/widget.py", 4)]


@pytest.mark.asyncio
async def test_a_quoted_fragment_ending_mid_name_is_the_text_as_typed(tree):
    out = await search_codebase('"backend_o"')

    assert ("pkg/catalog.py", 4) in [(r["path"], r["line"]) for r in out["lines"]]


@pytest.mark.asyncio
async def test_quotes_and_a_glued_equals_name_the_text_not_the_symbol(tree):
    (tree / "app" / "route.py").write_text(
        "LABEL = 'backend_of'\nroute(backend_of=1)\n", encoding="utf-8"
    )

    quoted = await search_codebase('"backend_of"')
    assert [(r["path"], r["line"]) for r in quoted["lines"]] == [("app/route.py", 1)]

    keyword = await search_codebase("backend_of=")
    assert [(r["path"], r["line"]) for r in keyword["lines"]] == [("app/route.py", 2)]


@pytest.mark.asyncio
async def test_a_quoted_token_falls_back_past_a_scan_reason(tree, monkeypatch):
    # One file past every read cap holds the token: the quoted scan has a reason, no line.
    monkeypatch.setattr(_line_hits, "_MAX_STREAM_BYTES", 1_000)
    monkeypatch.setattr(_line_hits, "_MAX_FILE_BYTES", 1_000)
    (tree / "app" / "big.txt").write_text("connect\n" * 200, encoding="utf-8")

    out = await search_codebase('"connect"')

    assert ("app/widget.py", 4) in [(r["path"], r["line"]) for r in out["lines"]]
    assert out["complete"] is False


def test_a_flag_is_not_the_tail_of_a_longer_flag(tmp_path):
    (tmp_path / "a.sh").write_text("run --x\nrun -x\nrun foo-x\n", encoding="utf-8")

    rows, _ = _line_hits.scan_literal(tmp_path, ["a.sh"], "-x", True)

    assert [r["line"] for r in rows] == [2]


def _scan(tmp_path, counts: dict[str, int]):
    for rel, n in counts.items():
        (tmp_path / rel).write_text("".join(f"limit_{i} = max_hops\n" for i in range(n)), "utf-8")
    return _line_hits.scan_literal(tmp_path, list(counts), "max_hops", True)


def test_a_small_set_comes_back_whole_in_file_order(tmp_path):
    rows, reasons = _scan(tmp_path, {"a.py": 10, "b.py": 2})

    assert reasons == []
    assert [(r["path"], r["line"]) for r in rows] == [
        *(("a.py", n) for n in range(1, 11)),
        ("b.py", 1),
        ("b.py", 2),
    ]


def test_a_large_set_keeps_the_per_file_cut(tmp_path):
    rows, reasons = _scan(tmp_path, {"a.py": 10, "b.py": 15})

    cap = _line_hits.MAX_LINES_PER_FILE
    assert len(rows) == 2 * cap
    assert reasons == [f"over {cap} lines in 2 files"]


def test_the_small_set_bound_is_inclusive(tmp_path):
    size = _line_hits.SMALL_SET_LINES
    rows, reasons = _scan(tmp_path, {"a.py": size})
    assert (len(rows), reasons) == (size, [])
    rows, reasons = _scan(tmp_path, {"a.py": size + 1})
    assert len(rows) == _line_hits.MAX_LINES_PER_FILE and reasons


def test_oversized_text_is_streamed_for_its_lines(tmp_path, monkeypatch):
    lines = [f"let row{i} = {i}" for i in range(200_000)]
    lines[150_000] = 'let banner = "section1234"'
    (tmp_path / "Big.swift").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert (tmp_path / "Big.swift").stat().st_size > _edit_sites._MAX_FILE_BYTES
    rows, reasons = _line_hits.scan_literal(tmp_path, ["Big.swift"], "section1234", True)
    assert rows == [
        {"path": "Big.swift", "line": 150_001, "kind": "definition", "text": 'let banner = "section1234"'}
    ]
    assert reasons == []


def test_text_past_the_stream_cap_is_reported_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(_line_hits, "_MAX_FILE_BYTES", 100)
    monkeypatch.setattr(_line_hits, "_MAX_STREAM_BYTES", 200)
    (tmp_path / "big.txt").write_text("x\n" * 150 + "token47\n", encoding="utf-8")
    rows, reasons = _line_hits.scan_literal(tmp_path, ["big.txt"], "token47", True)
    assert rows == [] and reasons == ["skipped as too large: big.txt"]
    _, complete, unread = _line_hits.word_scan(tmp_path, "token47")
    assert not complete and unread == ["skipped as too large: big.txt"]


def test_a_stream_past_the_deadline_stops(tmp_path):
    import re

    path = tmp_path / "big.txt"
    path.write_bytes(b"x\n" * 20_000 + b"token47\n")
    pattern = re.compile("token47")
    with open(path, "rb") as fh:
        assert _line_hits._stream_matching_lines(fh, b"token47", pattern, 0.0) is None
        assert _line_hits._stream_matching_lines(fh, b"token47", pattern, float("inf")) == [
            (20_001, "token47")
        ]


@pytest.mark.asyncio
async def test_an_alternation_serves_each_part_as_its_own_group(tree):
    out = await search_codebase("backend_of|GREETING")

    assert out["matched_as"] == "alternation"
    # Query order, each group definitions first: the edit set, then the scan.
    assert _rows(out) == [
        ("pkg/catalog.py", 4, "definition"),
        ("app/widget.py", 1, "import"),
        ("app/widget.py", 6, "call"),
        ("pkg/catalog.py", 2, "definition"),
    ]
    assert out["complete"] is True
    assert "unmatched" not in out


@pytest.mark.asyncio
async def test_an_alternation_names_the_parts_that_match_nowhere(tree):
    out = await search_codebase(r"\b(backend_of|nowhere_at_all)\b")

    assert [r[0] for r in _rows(out)] == ["pkg/catalog.py", "app/widget.py", "app/widget.py"]
    assert out["unmatched"] == ["nowhere_at_all"]
    assert out["complete"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["authSERVICE", "authSERVICE|GREETING"])
async def test_a_name_spelled_in_another_case_is_not_complete(tree, query):
    """The symbol stage finds it case-blind while no line spells it so."""
    out = await search_codebase(query)

    assert "AuthService" in {r.get("name") for r in out["results"]}
    assert out["complete"] is False
    assert out["reasons"] == [
        "authSERVICE is spelled AuthService in the index, and lines match case: search that"
    ]


@pytest.mark.asyncio
async def test_an_alternation_of_indexed_names_is_not_reported_missing(tree):
    out = await search_codebase("AuthService|User", mode="hybrid")

    assert out["exact_match"] is True
    assert "No indexed symbol" not in out.get("note", "")
    assert {r.get("name") for r in out["results"] if r.get("type") == "symbol"} >= {
        "AuthService",
        "User",
    }


def test_the_line_cap_is_shared_evenly_and_unused_share_passes_on():
    assert _line_hits._fair_caps([3, 100], 50) == [3, 47]
    assert _line_hits._fair_caps([100, 100], 50) == [25, 25]
    assert _line_hits._fair_caps([0, 0], 50) == [0, 0]
    assert sum(_line_hits._fair_caps([30, 30, 30], 50)) == 50


@pytest.mark.asyncio
async def test_a_regex_serves_the_lines_it_matches(tree):
    out = await search_codebase(r"connect\(\d+\)")

    assert out["matched_as"] == "regex"
    assert _rows(out) == [("app/widget.py", 4, "match")]
    assert out["complete"] is True


@pytest.mark.asyncio
async def test_a_regex_lists_declarations_first(tree):
    out = await search_codebase(r"^def \w+\(")

    assert _rows(out) == [
        ("app/widget.py", 3, "definition"),
        ("pkg/catalog.py", 4, "definition"),
    ]


def test_a_scan_out_of_time_names_what_it_did_not_read(scan_repo, monkeypatch):
    import re

    _python_only(monkeypatch)
    monkeypatch.setattr(_line_hits, "MAX_SCAN_SECONDS", -1.0)
    rows, reasons = _line_hits._scan_listed_regex(scan_repo, re.compile(r"retry\w+"))

    assert rows == []
    assert reasons == [
        f"time budget: scanned 0 of {len(_SCAN_TREE)} files;"
        " not scanned: src/ 3, docs/ 2, tests/ 1, README.md 1"
    ]


@pytest.mark.asyncio
async def test_alternatives_past_the_cap_are_named_and_leave_lines_incomplete(tree):
    parts = ["backend_of"] + [f"absent_{i}" for i in range(_line_hits._MAX_ALTERNATIVES)]
    out = await search_codebase("|".join(parts))

    cap = _line_hits._MAX_ALTERNATIVES
    assert out["complete"] is False
    assert f"only the first {cap} of {len(parts)} alternatives searched" in out["reasons"]


def test_a_regex_scan_counts_lines_at_newlines_only(tmp_path):
    import re

    # A form feed and a line separator are not line breaks to grep.
    (tmp_path / "a.py").write_text("x = 1\f y = 2 z\ndef target():\n", encoding="utf-8")
    pattern = re.compile(r"def \w+\(")
    rows, reasons = _line_hits._scan(
        tmp_path, ["a.py"], pattern, _line_hits._declares(pattern), None, per_line=True
    )

    assert [(r["line"], r["kind"]) for r in rows] == [(2, "definition")]
    assert reasons == []


@pytest.mark.parametrize(
    ("line", "query", "kind"),
    [
        # A call on a declaring line uses the name; the declared name is another.
        ("    let c = open_ro(&p)?;", r"open_ro\(", "match"),
        ("const x = make(1);", r"make\(", "match"),
        ("let mut x = make(1);", r"make\(", "match"),
        ("class Foo(Base):", r"Base\b", "match"),
        ("def run(): return helper()", r"helper\(", "match"),
        # The declaration of the matched name, in any declaring language.
        ("pub fn open_ro(p: &Path) -> Conn {", r"open_ro\(", "definition"),
        ("    let c = open_ro(&p)?;", r"let c\b", "definition"),
        ("let mut x = make(1);", r"\bx =", "definition"),
        ("export async function load(id) {", r"load\(", "definition"),
        ("func (s *Store) Load(id int) error {", r"Load\(", "definition"),
        ("type Store struct {", r"Store struct", "definition"),
        ("class Foo(Base):", r"^class ", "definition"),
        ("pub const fn foo() -> u8 {", r"foo\(", "definition"),
        ("export const enum Color { Red }", r"Color\b", "definition"),
        ("var x, y int", r"\by\b", "definition"),
        ("const { a, b } = load();", r"\bb\b", "definition"),
        ("const { a, b } = load();", r"load\(", "match"),
        ("let Point { x, y } = p;", r"\bx\b", "definition"),
        ("let (a, b) = pair();", r"\bb\b", "definition"),
        ("const { a = load() } = opts;", r"load\(", "match"),
        ("const [a = load()] = opts;", r"load\(", "match"),
        ("def run(x): return helper()", r"\brun\(", "definition"),
        # A Go receiver names a type the method does not declare.
        ("func (s *Store) Save() error {", r"Store\b", "match"),
        ("func (g *Getter) GetX() {", r"Get\w*", "definition"),
        ("function* gen() {", r"gen\(", "definition"),
        # A keyword glued to a parenthesis is a call.
        ("kind = type(self.load(cfg))", r"load\(", "match"),
        ("type(self.load(cfg))", r"load\(", "match"),
        # C, Java and Kotlin heads: the declared name, never the type or a call.
        ("static int parse_args(int argc, char **argv) {", r"parse_args\(", "definition"),
        ("char *strdup_safe(const char *s);", r"strdup_safe", "definition"),
        ("    public static List<String> loadAll(Path p) throws IOException {", r"loadAll\(", "definition"),
        ("    public static List<String> loadAll(Path p) {", r"List<", "match"),
        ("    private final Map<String, Foo> cache = new HashMap<>();", r"\bcache\b", "definition"),
        ("    private final Map<String, Foo> cache = new HashMap<>();", r"HashMap", "match"),
        ("public class Store {", r"Store\b", "definition"),
        ("    @Override public void run() {", r"run\(", "definition"),
        ("    return parse_args(argc, argv);", r"parse_args\(", "match"),
        ("    int rc = parse_args(argc, argv);", r"parse_args\(", "match"),
        ("fun loadAll(path: Path): List<String> {", r"loadAll\(", "definition"),
        ("    private suspend fun fetch(id: Int) = api.get(id)", r"fetch\(", "definition"),
        ("    private suspend fun fetch(id: Int) = api.get(id)", r"get\(", "match"),
        ("fun <T> List<T>.second(): T = this[1]", r"second\(", "definition"),
        ("fun <T> List<T>.second(): T = this[1]", r"List<", "match"),
        ("    val cache = mutableMapOf<String, Int>()", r"\bcache\b", "definition"),
        ("object Registry {", r"Registry\b", "definition"),
        ("data class Point(val x: Int)", r"Point\(", "definition"),
        # Lines that declare nothing.
        ("x = make(1)", r"make\(", "match"),
        ("    go run(ctx)", r"run\(", "match"),
        ("    assert check(x)", r"check\(", "match"),
        ("if foo(x):", r"foo", "match"),
        ("    if foo(x): return 1", r"foo", "match"),
        ("elif foo(x):", r"foo", "match"),
        ("while foo(x):", r"foo", "match"),
        ("with foo(x) as f:", r"foo", "match"),
        ("using foo;", r"foo", "match"),
        ("namespace foo;", r"foo", "match"),
        ("cd foo;", r"foo", "match"),
        ("my foo(", r"foo", "match"),
        ("x.bar foo(1)", r"foo", "match"),
        ("SELECT foo(x)", r"foo", "match"),
        ("rescue foo(x)", r"foo", "match"),
        ("unless foo(x)", r"foo", "match"),
        ("size_t foo = 0;", r"foo", "definition"),
        ("Store foo(int x) {", r"foo", "definition"),
        ("fun <T : Comparable<T>> sortAll(items: List<T>) {", r"sortAll", "definition"),
        ("    Returns foo(x) when the cache is warm.", r"foo", "match"),
        ("obj. foo(1);", r"foo", "match"),
        ("    width*scale(x),", r"scale", "match"),
        ("const char *get_name(void) {", r"get_name", "definition"),
        ("lo < hi and hi > check(x)", r"check", "match"),
        ("data frame load(path) reads it", r"load", "match"),
        ("    public <T extends Comparable<T>> void sort(List<T> xs) {", r"sort", "definition"),
        ("    width * compute(x) +", r"compute", "match"),
        ("ready && validate(input);", r"validate", "match"),
        ("int& ref_to(int x);", r"ref_to", "definition"),
        ("char* dup(const char *s);", r"dup", "definition"),
        ("x := make(1)", r"make\(", "match"),
    ],
)
def test_a_regex_hit_is_a_definition_only_where_its_line_declares_it(line, query, kind):
    import re

    hits = _line_hits._hit_kinds("src/a.rs", [(1, line)], _line_hits._declares(re.compile(query)))

    assert hits == [(1, line, kind)]

def test_pages_beside_definition_lines_are_dropped():
    from repowise.server.mcp_server._query_shape import NOT_THE_NAMED_SYMBOL

    named = {"type": "symbol", "path": "pkg/a.py", "name": "run"}
    response = {
        "results": [named, {"type": "page", "path": "pkg/b.py", "relation": NOT_THE_NAMED_SYMBOL}],
        "lines": [{"path": "pkg/a.py", "line": 3, "kind": "definition", "text": "def run():"}],
        "note": f"No indexed symbol is named 'go'. Any page here is {NOT_THE_NAMED_SYMBOL}.",
    }
    _line_hits._drop_pages_beside_definitions(response, every_page=False)
    assert response["results"] == [named]
    assert response["pages_omitted"] == 1
    assert response["note"] == "No indexed symbol is named 'go'."


def test_an_identifier_query_drops_every_page_beside_definition_lines():
    named = {"type": "symbol", "path": "pkg/a.py", "name": "run"}
    page = {"type": "page", "page_type": "file_page", "path": "pkg/b.py"}
    response = {
        "results": [named, page],
        "lines": [{"path": "pkg/a.py", "line": 3, "kind": "definition", "text": "def run():"}],
    }
    _line_hits._drop_pages_beside_definitions(response, every_page=True)
    assert response["results"] == [named]
    assert response["pages_omitted"] == 1
    # A multi-word question keeps the pages that rank its files.
    response = {"results": [named, page], "lines": response["lines"]}
    _line_hits._drop_pages_beside_definitions(response, every_page=False)
    assert response["results"] == [named, page]


def test_pages_stay_when_lines_hold_no_definition():
    from repowise.server.mcp_server._query_shape import NOT_THE_NAMED_SYMBOL

    page = {"type": "page", "path": "pkg/b.py", "relation": NOT_THE_NAMED_SYMBOL}
    response = {
        "results": [page],
        "lines": [{"path": "pkg/a.py", "line": 9, "kind": "call", "text": "run()"}],
    }
    _line_hits._drop_pages_beside_definitions(response, every_page=True)
    assert response["results"] == [page]
    assert "pages_omitted" not in response


def test_a_group_drops_its_tests_only_beside_shipped_code():
    shipped = {"path": "pkg/a.py", "line": 1, "kind": "definition", "text": "def run():"}
    test_row = {"path": "tests/test_a.py", "line": 4, "kind": "call", "text": "run()"}
    only_tests = [{"path": "tests/test_b.py", "line": 2, "kind": "call", "text": "go()"}]
    reasons: list[str] = []

    groups = _line_hits._without_tests_beside_shipped([[shipped, test_row], only_tests], reasons)

    assert groups == [[shipped], only_tests]
    assert reasons == [
        "every match outside tests is here, 1 test lines left out: lines_omitted counts them"
    ]
    # Something else is missing too, so the shipped matches may not all be here.
    cut = ["over 50 lines"]
    _line_hits._without_tests_beside_shipped([[shipped, test_row]], cut)
    assert cut[1] == "1 test lines left out: lines_omitted counts them"
    # The response budget can cut shipped lines after that.
    response = {"lines": [shipped], "lines_total": 2, "complete": False, "reasons": reasons}
    _line_hits._lines_after_budget(response)
    assert response["reasons"] == [
        "1 test lines left out: lines_omitted counts them",
        "lines cut to fit the response budget",
    ]


@pytest.mark.parametrize("query", ["backend_of", "pkg.catalog.backend_of"])
async def test_an_incomplete_edit_set_says_which_search_lists_every_line(
    tree, session, monkeypatch, query
):
    # An uncommitted file the index never read names the symbol: the edit set
    # cannot vouch for it, and the hint names the scan that reads it. A
    # qualified query's edit set scans the bare name, and the hint names it.
    (await session.get(GraphNode, "lh_sym")).qualified_name = "pkg.catalog.backend_of"
    await session.commit()
    (tree / "app" / "late.py").write_text(
        "import pkg.catalog as c\nc.backend_of('n')\n", encoding="utf-8"
    )
    _dirty(monkeypatch, frozenset({"app/late.py"}))

    out = await search_codebase(query, mode="symbol")

    assert out["complete"] is False
    assert out["hint"] == _edit_sites.incomplete_hint("backend_of")
    follow = await search_codebase(r"\bbackend_of\b")
    assert ("app/late.py", 2) in {(r["path"], r["line"]) for r in follow["lines"]}


async def test_a_cut_naming_where_the_rest_are_gets_no_hint(tree, session, setup_mcp):
    (tree / "tests").mkdir()
    (tree / "tests" / "test_widget.py").write_text(
        "from pkg.catalog import backend_of\n"
        + "".join(f"mock.patch('pkg.catalog.backend_of', side_effect={i})\n" for i in range(20)),
        encoding="utf-8",
    )
    _importer(session, setup_mcp, "tests/test_widget.py", "pkg/catalog.py", '["backend_of"]', "python")
    await session.commit()

    out = await search_codebase("backend_of", mode="symbol")

    assert out["complete"] is False
    assert "hint" not in out


async def test_a_cut_to_the_line_cap_gets_no_hint(tree, monkeypatch):
    # The edit set is whole; the lines past the cap are under _meta.omitted,
    # and the text search would stop at the same cap.
    monkeypatch.setattr(_line_hits, "MAX_LINES", 1)

    out = await search_codebase("backend_of", mode="symbol")

    assert out["reasons"] == [_line_hits.OVER_LINES]
    assert "hint" not in out


@pytest.mark.parametrize(
    ("name", "ok"),
    [("backend_of", True), ("$el", True), ("été", True), ("_x1", True), ("1x", False), ("a b", False)],
)
def test_the_hint_takes_a_name_any_letter_opens(name, ok):
    assert bool(_line_hits._IDENTIFIER.fullmatch(name)) is ok


@pytest.mark.asyncio
async def test_prefetched_greps_serve_the_scans_of_one_call(scan_repo, monkeypatch):
    real = _line_hits._git_files_holding
    greps: list[str] = []

    def counting(root, needle, **kwargs):
        greps.append(needle)
        return real(root, needle, **kwargs)

    monkeypatch.setattr(_line_hits, "_git_files_holding", counting)
    await _line_hits.prefetch_word_scans(scan_repo, ["retryLimit"])
    assert greps == []  # nothing would keep the answer
    with _line_hits.line_read_memo():
        await _line_hits.prefetch_word_scans(scan_repo, ["retryLimit", "noSuchToken"])
        rows, complete, _unread = _line_hits.word_scan(scan_repo, "retryLimit")
    assert sorted(greps) == ["noSuchToken", "retryLimit"]
    assert complete and rows


def test_an_untracked_symlink_is_not_followed(scan_repo, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "secret.txt"
    outside.write_text("retryLimit\n", encoding="utf-8")
    try:
        (scan_repo / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks need privileges here")

    assert "link.txt" not in _line_hits._files_holding(scan_repo, "retryLimit")


def test_a_slow_untracked_read_falls_back_as_a_slow_grep(scan_repo, monkeypatch):
    real = _line_hits._holds
    reads: list[str] = []

    def slow(path, needle):
        reads.append(path.name)
        time.sleep(1.2)
        return real(path, needle)

    for name in ("a.txt", "b.txt"):
        (scan_repo / name).write_text("x\n", encoding="utf-8")
    # The tracked grep of this tiny repo finishes well inside the budget.
    monkeypatch.setattr(_line_hits, "_GIT_GREP_SECONDS", 2.0)
    monkeypatch.setattr(_line_hits, "_holds", slow)

    assert _line_hits._files_holding(scan_repo, "retryLimit") is None
    assert 0 < len(reads) < 4  # four untracked files; the budget stops the pass


def test_an_untracked_file_the_pass_cannot_read_whole_falls_back(scan_repo, monkeypatch):
    monkeypatch.setattr(_line_hits, "_MAX_STREAM_BYTES", 4)

    # README.md is untracked and past the cap: the fallback scan reports it.
    assert _line_hits._files_holding(scan_repo, "retryLimit") is None


def test_untracked_passes_lock_per_repo(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    assert _line_hits._untracked_lock(a) is _line_hits._untracked_lock(a)
    # Another repo's listing never waits on this one's.
    assert _line_hits._untracked_lock(a) is not _line_hits._untracked_lock(b)


def test_regex_alternation_narrows_per_branch_and_finishes_complete(tmp_path, monkeypatch):
    import re

    # Many decoy files plus three scattered holders — one per branch, including a
    # wildcard branch and a declaration to verify declared-first ordering.
    for i in range(120):
        p = tmp_path / "pkg" / f"decoy_{i:03d}.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"value_{i} = {i}\n", encoding="utf-8")
    (tmp_path / "pkg" / "launcher.py").write_text('msg = "nothing to launch"\n', encoding="utf-8")
    (tmp_path / "pkg" / "version.py").write_text(
        'err = "server is at 0.63 but this CLI is 0.64"\n', encoding="utf-8"
    )
    (tmp_path / "pkg" / "cleanup.py").write_text("def orphaned_rows():\n    return []\n", encoding="utf-8")

    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "pkg"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "seed"], check=True)

    # Full repo listing must not be touched when every branch narrows through git grep.
    monkeypatch.setattr(
        _line_hits,
        "_listed_files",
        lambda _root: (_ for _ in ()).throw(AssertionError("should not fall back to full listing")),
    )
    pattern = re.compile(r"nothing to launch|is at .* but this CLI is|orphaned")
    rows, reasons = _line_hits._scan_listed_regex(tmp_path, pattern)
    rows.sort(key=_line_hits._row_order(False))

    assert reasons == []
    assert [(r["path"], r["line"], r["kind"]) for r in rows] == [
        ("pkg/cleanup.py", 1, "definition"),
        ("pkg/launcher.py", 1, "match"),
        ("pkg/version.py", 1, "match"),
    ]


def test_regex_alternation_with_unindexed_branch_names_it_on_budget_stop(scan_repo, monkeypatch):
    import re

    pattern = re.compile(r"retryLimit|.*|nonexistent_token")
    # Completing within budget stays complete with no spurious reason.
    rows, reasons = _line_hits._scan_listed_regex(scan_repo, pattern)
    assert rows and reasons == []

    # Stopping on the time budget names the branch that forced the full scan.
    monkeypatch.setattr(_line_hits, "MAX_SCAN_SECONDS", -1.0)
    rows, reasons = _line_hits._scan_listed_regex(scan_repo, pattern)
    assert rows == []
    assert any(r.startswith("time budget:") for r in reasons)
    assert "full scan: alternative '.*' has no required literal" in reasons


def test_regex_alternation_falls_back_when_any_branch_cannot_narrow(scan_repo, monkeypatch):
    import re

    real_holding = _line_hits._files_holding

    def partial_holding(root, needle, **kwargs):
        return None if needle == "café_token" else real_holding(root, needle, **kwargs)

    (scan_repo / "src" / "intl.py").write_text("x = 'café_token'\n", encoding="utf-8")
    monkeypatch.setattr(_line_hits, "_files_holding", partial_holding)

    pattern = re.compile(r"retry\w+|café_token")
    rows, reasons = _line_hits._scan_listed_regex(scan_repo, pattern)
    assert reasons == []
    assert "src/intl.py" in {r["path"] for r in rows}
    assert "src/core/retry.ts" in {r["path"] for r in rows}


def test_a_scan_reads_slow_files_side_by_side_and_keeps_their_order(tmp_path, monkeypatch) -> None:
    import threading

    names = [f"f{i:02}.py" for i in range(12)]
    for name in names:
        (tmp_path / name).write_text("NEEDLE = 1\n", encoding="utf-8")
    real, together = _line_hits._load, threading.Barrier(4)

    def slow(root, rel):
        # Opens only once four files are being read at the same time.
        together.wait(10)
        return real(root, rel)

    monkeypatch.setattr(_line_hits, "_load", slow)
    rows, reasons = _line_hits.scan_literal(tmp_path, names, "NEEDLE", True)
    assert [r["path"] for r in rows] == names
    assert reasons == []


def test_a_scan_never_opens_a_path_outside_the_repo(tmp_path, monkeypatch) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (tmp_path / "secret.py").write_text("NEEDLE = 1\n", encoding="utf-8")
    opened = []
    monkeypatch.setattr("builtins.open", lambda path, *a, **k: opened.append(path))
    rows, reasons = _line_hits.scan_literal(root, ["../secret.py"], "NEEDLE", True)
    assert rows == [] and opened == []
    assert reasons == ["unreadable: ../secret.py"]


def test_a_stopped_scan_does_not_wait_for_files_still_being_read(tmp_path, monkeypatch) -> None:
    import threading

    release, finished = threading.Event(), []

    def stuck(root, rel):
        release.wait(5)
        finished.append(rel)
        return 0, b""

    monkeypatch.setattr(_line_hits, "_load", stuck)
    monkeypatch.setattr(_line_hits, "MAX_SCAN_SECONDS", -1.0)
    _, reasons = _line_hits.scan_literal(tmp_path, ["a.py", "b.py"], "NEEDLE", True)
    still_reading = not finished
    release.set()
    assert still_reading
    assert "scanned 0 of 2 files" in reasons[0]
