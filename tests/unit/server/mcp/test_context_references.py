"""include=["references"]: every live edit site of a symbol, and whether that is all of them."""

from __future__ import annotations

import json
import re
import subprocess
from datetime import UTC, datetime

import pytest

from repowise.core.ingestion.resolution_basis import GUESS_PHRASE
from repowise.core.persistence.models import GraphEdge, GraphNode
from repowise.server.mcp_server import _edit_sites, _meta
from repowise.server.mcp_server._edit_sites import edit_set_block, reference_edit_set

_NOW = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)
_DEF = "pkg/catalog.py"
_SYM = "pkg/catalog.py::backend_of"
_USER = "app/widget.py"

_CATALOG = """def helper():
    return backend_of("x")


def backend_of(name):
    return name
"""
_WIDGET = """from pkg.catalog import (
    MODELS,
    backend_of,
)


class W:
    def __init__(self):
        self.b = backend_of("m")
        self.label = "backend_of"
"""


def _dirty(monkeypatch, paths: frozenset[str]) -> None:
    for module in (_edit_sites, _meta):
        monkeypatch.setattr(module, "_working_tree_dirty_paths", lambda _p: paths)


@pytest.fixture(autouse=True)
def _clean_tree(monkeypatch):
    _dirty(monkeypatch, frozenset())


def _edge(i: int, repo_id: str, src: str, tgt: str, etype: str, **kw) -> GraphEdge:
    return GraphEdge(
        id=f"ref_edge_{i}",
        repository_id=repo_id,
        source_node_id=src,
        target_node_id=tgt,
        edge_type=etype,
        confidence=kw.pop("confidence", 0.95),
        created_at=_NOW,
        **kw,
    )


async def _seed(
    session, repo_id: str, tmp_path, *, widget_call_lines=(9,), extra=(), language="python"
):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "app").mkdir()
    (tmp_path / _DEF).write_text(_CATALOG, encoding="utf-8")
    (tmp_path / _USER).write_text(_WIDGET, encoding="utf-8")
    node = GraphNode(
        id="ref_sym",
        repository_id=repo_id,
        node_id=_SYM,
        node_type="symbol",
        name="backend_of",
        file_path=_DEF,
        kind="function",
        language=language,
        start_line=5,
        end_line=6,
        created_at=_NOW,
    )
    rows = [
        node,
        _edge(1, repo_id, _USER, _DEF, "imports", imported_names_json='["MODELS", "backend_of"]'),
        _edge(
            2,
            repo_id,
            f"{_USER}::W::__init__",
            _SYM,
            "calls",
            call_lines_json=json.dumps(list(widget_call_lines)),
        ),
        _edge(3, repo_id, f"{_DEF}::helper", _SYM, "calls", call_lines_json="[2]"),
        *(_edge(10 + i, repo_id, *e[:3], **e[3]) for i, e in enumerate(extra)),
    ]
    session.add_all(rows)
    await session.flush()
    return node


def _sites(out):
    return [(s["path"], s["line"], s["kind"]) for s in out["sites"]]


@pytest.mark.asyncio
async def test_definition_import_call_and_same_file_call(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path)

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert _sites(out) == [
        (_DEF, 5, "definition"),
        (_USER, 3, "import"),  # continuation line of a multi-line import
        (_USER, 9, "call"),
        (_USER, 10, "string"),  # a string naming it
        (_DEF, 2, "call"),  # same-file call
    ]
    assert out["complete"] is True
    assert "reasons" not in out
    assert "hint" not in out


@pytest.mark.asyncio
async def test_stale_call_line_is_dropped_and_marks_incomplete(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path, widget_call_lines=(7, 9))

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert (_USER, 7) not in {(p, n) for p, n, _k in _sites(out)}
    assert out["complete"] is False
    assert any(r.startswith("stale") for r in out["reasons"])


@pytest.mark.asyncio
async def test_dynamic_use_of_the_file_marks_incomplete(session, repo_id, tmp_path):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/loader.py", _DEF, "dynamic_uses", {"imported_names_json": "[]"})],
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert any("dynamic" in r for r in out["reasons"])


@pytest.mark.asyncio
async def test_dynamic_use_naming_another_symbol_does_not(session, repo_id, tmp_path):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/loader.py", _DEF, "dynamic_uses", {"imported_names_json": '["helper"]'})],
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is True


@pytest.mark.asyncio
async def test_unindexed_edit_naming_the_symbol_is_listed_and_incomplete(
    session, repo_id, tmp_path, monkeypatch
):
    node = await _seed(session, repo_id, tmp_path)
    (tmp_path / "app" / "new.py").write_text("x = backend_of(1)\n", encoding="utf-8")
    _dirty(monkeypatch, frozenset({"app/new.py"}))

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    # Its graph lines are unknown, so a call is read from the text.
    assert ("app/new.py", 1, "call") in _sites(out)
    assert out["complete"] is False


@pytest.mark.asyncio
async def test_swift_module_visibility_is_never_complete(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path, language="swift")

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert (_USER, 9, "call") in _sites(out)
    assert out["complete"] is False
    assert "swift: same-package use is not scanned" in out["reasons"]


@pytest.mark.asyncio
async def test_renamed_barrel_re_export_marks_incomplete(session, repo_id, tmp_path):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("pkg/__init__.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})],
    )
    (tmp_path / "pkg" / "__init__.py").write_text(
        "from .catalog import backend_of as pick_backend\n", encoding="utf-8"
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("pkg/__init__.py", 1, "import") in _sites(out)
    assert out["complete"] is False
    assert any(r.startswith("renamed on import or export") for r in out["reasons"])


@pytest.mark.asyncio
async def test_over_the_site_cap_is_incomplete(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path)
    with (tmp_path / _USER).open("a", encoding="utf-8") as fh:
        fh.write("refs = [\n" + "    backend_of,\n" * 200 + "]\n")

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert len(out["sites"]) == _edit_sites.MAX_SITES
    assert out["sites_omitted"] > 0
    assert out["complete"] is False
    assert f"over {_edit_sites.MAX_SITES} sites" in out["reasons"]


@pytest.mark.asyncio
async def test_module_import_then_attribute_access_is_found(session, repo_id, tmp_path):
    """``from pkg import catalog`` imports the module; ``catalog.backend_of`` is the site."""
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/mod_user.py", _DEF, "imports", {"imported_names_json": '["catalog"]'})],
    )
    (tmp_path / "app" / "mod_user.py").write_text(
        "from pkg import catalog\n\nvalue = catalog.backend_of(1)\n", encoding="utf-8"
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("app/mod_user.py", 3, "reference") in _sites(out)
    assert out["complete"] is True


_MODULE_OBJECT_USER = """from pkg import catalog


def _catalog():
    return catalog


def run():
    c = _catalog()
    return c.backend_of(1)
"""


@pytest.mark.asyncio
async def test_module_object_bound_outside_an_import_is_incomplete(session, repo_id, tmp_path):
    """``c = _catalog()`` hands the module on under a name no import binds:
    ``c.backend_of`` may be the symbol, so the set does not claim to be whole."""
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/lazy.py", _DEF, "imports", {"imported_names_json": '["catalog"]'})],
    )
    (tmp_path / "app" / "lazy.py").write_text(_MODULE_OBJECT_USER, encoding="utf-8")

    out = await edit_set_block(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert out["reasons"] == [
        "may be called through a module object outside an import: app/lazy.py"
    ]
    assert out["hint"] == (
        r'Not every site is listed. Before answering, run search_codebase(query="\bbackend_of\b")'
        " for every line naming it."
    )
    assert "app/lazy.py" not in out["files"]


_ANOTHER_HIDDEN_USE = "\n\ndef later():\n    d = _catalog()\n    return d.backend_of(2)\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tail", "complete"),
    [("", True), (_ANOTHER_HIDDEN_USE, False)],
)
async def test_a_module_object_call_the_graph_resolved_is_listed(
    session, repo_id, tmp_path, tail, complete
):
    """Once the graph resolves ``c.backend_of`` through the returned module, the
    line is a call site; only a use it left unresolved keeps the set incomplete."""
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[
            ("app/lazy.py", _DEF, "imports", {"imported_names_json": '["catalog"]'}),
            ("app/lazy.py::run", _SYM, "calls", {"call_lines_json": "[10]"}),
        ],
    )
    (tmp_path / "app" / "lazy.py").write_text(_MODULE_OBJECT_USER + tail, encoding="utf-8")

    out = await edit_set_block(session, repo_id, tmp_path, node)

    assert out["complete"] is complete
    assert ("app/lazy.py" in out["files"]) is True
    assert ("reasons" in out) is not complete


@pytest.mark.parametrize(
    ("name", "query"),
    [("backend_of", r"\bbackend_of\b"), ("$scope", r"\$scope\b"), ("operator+", r"\boperator\+")],
)
def test_the_hint_query_matches_the_name_as_a_whole_word(name, query):
    assert _edit_sites._word_regex(name) == query


@pytest.mark.asyncio
async def test_a_call_on_a_returned_module_with_no_root_name_is_incomplete(
    session, repo_id, tmp_path
):
    """``_catalog().backend_of`` has no root name, yet the file hands the module on."""
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/lazy.py", _DEF, "imports", {"imported_names_json": '["catalog"]'})],
    )
    body = "from pkg import catalog\n\n\ndef _catalog():\n    return catalog\n\n\n"
    body += "def run():\n    return _catalog().backend_of(1)\n"
    (tmp_path / "app" / "lazy.py").write_text(body, encoding="utf-8")

    out = await edit_set_block(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert out["reasons"] == [
        "may be called through a module object outside an import: app/lazy.py"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "import * as a from './a'\nconst m = a\nexport const f = () => m.pick(1)\n",
        "import * as a from './a'\nfunction load() { return a }\nexport const f = () => load().pick(1)\n",
        "import * as a from './a'\nfunction load() { return a; }\n"
        "export function f() { const m = load(); return m.pick(1) }\n",
        "const a = require('./a')\nconst m = a // the module\nexport const f = () => m.pick(1)\n",
        "import a = require('./a.js')\nconst load = () => a\nexport const f = () => load().pick(1)\n",
        "import * as a from './a'\nexport default a\nexport const f = (m: any) => m.pick(1)\n",
        "import * as a from './a'\nconst m = a as any\nexport const f = () => m.pick(1)\n",
    ],
)
async def test_a_typescript_namespace_handed_on_is_incomplete(session, repo_id, tmp_path, text):
    """A namespace import or ``require`` handed on reaches ``pick`` through a
    local no import binds, which the scan cannot follow."""
    node = await _seed_js(session, repo_id, tmp_path, {"web/a.ts": _PICK, "web/b.ts": text})

    out = await edit_set_block(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert out["reasons"] == ["may be called through a module object outside an import: web/b.ts"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        # Read through the namespace itself: a listed site.
        "import * as a from './a'\nexport const f = () => a.pick(1)\n",
        # Another module's namespace is handed on, not the one holding ``pick``.
        "import * as a from './a'\nimport * as z from './z'\nconst m = z\n"
        "export const f = () => m.pick(1)\n",
        # The object is the class's own instance.
        "import * as a from './a'\nconst m = a\nclass C { g() { return this.pick(1) } }\n",
    ],
)
async def test_a_typescript_namespace_not_handed_on_stays_complete(
    session, repo_id, tmp_path, text
):
    node = await _seed_js(session, repo_id, tmp_path, {"web/a.ts": _PICK, "web/b.ts": text})

    out = await edit_set_block(session, repo_id, tmp_path, node)

    assert out["complete"] is True
    assert "reasons" not in out


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "names"),
    [
        # The module is imported, but the object use is the file's own instance.
        (
            "from pkg import catalog\n\nclass C:\n    def f(self):\n        return self.backend_of()\n",
            '["catalog"]',
        ),
        # The module object is only read through and passed to a patch, never handed on.
        (
            "from pkg import catalog\n\ndef f(ctx, mp):\n"
            "    mp.setattr(catalog, 'x', 1)\n    return ctx.backend_of(catalog.MODELS)\n",
            '["catalog"]',
        ),
        # An object use with no module import of a file holding the name.
        (
            "from pkg.catalog import MODELS\n\ndef f(ctx):\n    return ctx.backend_of()\n",
            '["MODELS"]',
        ),
        # A call's result, in a file that never hands the module on.
        (
            "from pkg import catalog\n\ndef f(make):\n    return make().backend_of()\n",
            '["catalog"]',
        ),
    ],
)
async def test_object_use_without_a_module_object_stays_complete(
    session, repo_id, tmp_path, body, names
):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/other.py", _DEF, "imports", {"imported_names_json": names})],
    )
    (tmp_path / "app" / "other.py").write_text(body, encoding="utf-8")

    out = await edit_set_block(session, repo_id, tmp_path, node)

    assert out["complete"] is True
    assert "reasons" not in out


@pytest.mark.asyncio
async def test_importer_with_unknown_names_is_followed_onward(session, repo_id, tmp_path):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[
            ("app/hub.py", _DEF, "imports", {"imported_names_json": "[]"}),
            ("app/far.py", "app/hub.py", "imports", {"imported_names_json": '["thing"]'}),
            ("app/star.py", "app/hub.py", "imports", {"imported_names_json": '["*"]'}),
        ],
    )
    (tmp_path / "app" / "hub.py").write_text("from pkg.catalog import *\n", encoding="utf-8")
    (tmp_path / "app" / "far.py").write_text(
        "from app.hub import thing\n\nthing(backend_of)\n", encoding="utf-8"
    )
    (tmp_path / "app" / "star.py").write_text(
        "from app.hub import *\n\nthing(backend_of)\n", encoding="utf-8"
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    # The re-export reaches a file that star-imports the hub. A file that
    # imports only ``thing`` has no binding of the name: its use is not this
    # symbol (Python would raise NameError), so it is not listed.
    assert ("app/star.py", 3, "reference") in _sites(out)
    assert ("app/far.py", 3, "reference") not in _sites(out)


async def _seed_js(session, repo_id: str, tmp_path, files: dict[str, str], names='["pick"]'):
    """``web/a.ts`` defines ``pick`` on line 1; every other file imports it."""
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    node = GraphNode(
        id="js_sym",
        repository_id=repo_id,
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
    importers = [
        _edge(40 + i, repo_id, rel, "web/a.ts", "imports", imported_names_json=names)
        for i, rel in enumerate(r for r in files if r != "web/a.ts")
    ]
    session.add_all([node, *importers])
    await session.flush()
    return node


@pytest.mark.asyncio
async def test_plain_named_import_in_typescript_is_complete(session, repo_id, tmp_path):
    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {
            "web/a.ts": "export function pick(x: number): number { return x }\n",
            "web/b.tsx": "import { pick } from './a'\nconst v = cond ? pick : other\n",
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("web/b.tsx", 2, "reference") in _sites(out)
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_default_export_is_incomplete(session, repo_id, tmp_path):
    """``import anything from './a'`` binds a default export under any name."""
    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {
            "web/a.ts": "export default function pick(x: number) { return x }\n",
            "web/b.ts": "import chooser from './a'\nchooser(1)\n",
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "default export: importers may rename it" in out["reasons"]


@pytest.mark.asyncio
async def test_commonjs_destructure_rename_outside_an_import_line_is_incomplete(
    session, repo_id, tmp_path
):
    """A one-line ``{ pick: other } = require(...)`` is an import; a multi-line one is not seen as one."""
    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {
            "web/a.ts": "export function pick(x: number) { return x }\n",
            "web/one.js": "const { pick: choose } = require('./a')\nchoose(1)\n",
            "web/multi.js": "const {\n  pick: choose,\n} = require('./a')\nchoose(2)\n",
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    sites = _sites(out)
    assert ("web/one.js", 2, "reference") in sites  # the alias is scanned for too
    # A rename outside an import marks the file but is not spelled out: an
    # object key reads the same.
    assert ("web/multi.js", 4, "reference") not in sites
    assert out["complete"] is False
    renamed = next(r for r in out["reasons"] if r.startswith("renamed on import or export"))
    assert "web/one.js" not in renamed and "web/multi.js" in renamed


@pytest.mark.asyncio
async def test_rename_in_a_file_outside_the_re_export_chain_is_incomplete(
    session, repo_id, tmp_path
):
    """A file importing only the module is not followed, yet its rename still counts."""
    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {
            "web/a.ts": "export function pick(x: number) { return x }\n",
            "web/c.ts": "import * as a from './a'\nexport const { pick: choose } = a\n",
        },
        names='["a"]',
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert any("web/c.ts" in r for r in out["reasons"])


_PICK = "export function pick(x: number) { return x }\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rel", "text", "alias_line"),
    [
        (
            "web/b.ts",
            "import { pick as choose } from './a'\n\nexport const f = () => choose(1)\n",
            3,
        ),
        (
            "web/b.ts",
            "import {\n  other,\n  pick as choose,\n} from './a'\nfunction f() {\n  return choose(1)\n}\n",
            6,
        ),
        ("web/b.js", "const { pick: choose } = require('./a')\nchoose(1)\n", 2),
        ("web/b.ts", "import { pick as choose } from './a'\nconst k = new choose()\n", 2),
        (
            "web/b.tsx",
            "import { pick as choose } from './a'\nconst e = <choose a={1}></choose>\n",
            2,
        ),
        ("web/b.ts", "import { pick as choose } from './a'\nchoose.mockReset()\n", 2),
        ("web/b.ts", "import { pick as choose } from './a'\nconst n = choose?.length\n", 2),
    ],
)
async def test_import_alias_used_only_locally_is_complete(
    session, repo_id, tmp_path, rel, text, alias_line
):
    node = await _seed_js(session, repo_id, tmp_path, {"web/a.ts": _PICK, rel: text})

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert (rel, alias_line, "reference") in _sites(out)
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "import { pick as choose } from './a'\nexport { choose }\n",
        "import { pick as choose } from './a'\nexport {\n  choose as chooser,\n}\n",
        "import { pick as choose } from './a'\nexport default choose\n",
        "import { pick as choose } from './a'\nexport const chooser = choose;\n",
        "export { pick as choose } from './a'\n",
        "const { pick: choose } = require('./a')\nmodule.exports = {\n  choose,\n}\n",
        "const { pick: choose } = require('./a')\nexports.chooser = choose\n",
        "import { pick as choose } from './a'\nexport = choose;\n",
        "import { pick as choose } from './a'\nexport const api = { choose }\n",
        "import { pick as choose } from './a'\nexport const api = {\n  choose,\n}\n",
        "import { pick as choose } from './a'\nexport const w = wrap(choose)\n",
        "import { pick as choose } from './a'\nexport const a = choose as T\n",
        "import { pick as choose } from './a'\nexport const a = choose, c = 1\n",
        "import { pick as choose } from './a'\nconst c = choose\nexport { c }\n",
        "import { pick as choose } from './a'\nconst c = choose\nexport default c\n",
        "const { pick: choose } = require('./a')\no.x = choose\nmodule.exports = o\n",
        "import { pick as choose } from './a'\nexport class K extends choose {}\n",
        "import { pick as choose } from './a'\nexport function g() { return choose }\n",
    ],
)
async def test_import_alias_handed_on_is_incomplete(session, repo_id, tmp_path, text):
    node = await _seed_js(session, repo_id, tmp_path, {"web/a.ts": _PICK, "web/b.js": text})

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "renamed on import or export: web/b.js" in out["reasons"]


@pytest.mark.asyncio
async def test_aliases_in_two_files_are_both_scanned(session, repo_id, tmp_path):
    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {
            "web/a.ts": _PICK,
            "web/b.ts": "import { pick as choose } from './a'\nchoose(1)\n",
            "web/c.ts": "import { pick as select } from './a'\nconst v = select(2)\n",
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("web/b.ts", 2, "reference") in _sites(out)
    assert ("web/c.ts", 2, "reference") in _sites(out)
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_alias_matches_on_a_word_boundary_only(session, repo_id, tmp_path):
    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {
            "web/a.ts": _PICK,
            "web/b.ts": (
                "import { pick as choose } from './a'\n"
                "const chooser = 1\n"
                "obj.choose_it = $choose\n"
                "choose(chooser)\n"
            ),
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    b_lines = [n for p, n, _k in _sites(out) if p == "web/b.ts"]
    assert b_lines == [1, 4]
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("importer_names", "complete"),
    [(None, True), ('["value"]', True), ('["pick_backend"]', False), ("[]", False)],
)
async def test_python_module_alias_is_local_unless_another_module_imports_it(
    session, repo_id, tmp_path, importer_names, complete
):
    extra = [("app/local.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})]
    if importer_names is not None:
        extra.append(
            ("app/far.py", "app/local.py", "imports", {"imported_names_json": importer_names})
        )
    node = await _seed(session, repo_id, tmp_path, extra=extra)
    (tmp_path / "app" / "local.py").write_text(
        "from pkg.catalog import backend_of as pick_backend\n\nvalue = pick_backend(1)\n",
        encoding="utf-8",
    )

    (tmp_path / "app" / "far.py").write_text(
        "from app.local import pick_backend, value\n", encoding="utf-8"
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("app/local.py", 1, "import") in _sites(out)
    assert ("app/local.py", 3, "reference") in _sites(out)
    assert out["complete"] is complete, out.get("reasons")
    if not complete:
        assert "renamed on import or export: app/local.py" in out["reasons"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "complete"),
    [
        ("__all__ = [\n    'pick_backend',\n]\n", False),
        ("chooser = pick_backend\n", False),
        ("register(pick_backend)\n", False),
        ("value = pick_backend(1)\nname = pick_backend.__name__\n", True),
    ],
)
async def test_python_alias_value_use_leaves_the_file(session, repo_id, tmp_path, body, complete):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/api.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})],
    )
    (tmp_path / "app" / "api.py").write_text(
        "from pkg.catalog import backend_of as pick_backend\n\n" + body, encoding="utf-8"
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is complete, out.get("reasons")
    if not complete:
        assert "renamed on import or export: app/api.py" in out["reasons"]


@pytest.mark.asyncio
async def test_get_context_serves_references_for_a_symbol(setup_mcp, session, tmp_path):
    from repowise.server.mcp_server import get_context

    await _seed(session, setup_mcp, tmp_path)
    await session.commit()

    t = (await get_context([_SYM], include=["references"]))["targets"][_SYM]

    refs = t["references"]
    assert refs["complete"] is True
    assert refs["sites_total"] == 5
    assert refs["files"] == {
        _DEF: {"definition": [5], "call": [2]},
        _USER: {"import": [3], "call": [9], "string": [10]},
    }


def _collector(tmp_path):
    from repowise.server.mcp_server._budget import OmissionCollector

    return OmissionCollector("get_context", store_path=tmp_path / "omissions.db")


@pytest.mark.asyncio
async def test_block_lists_every_line_of_a_mock_heavy_test_after_production(
    session, repo_id, tmp_path
):
    spec = "import { pick } from './a'\n" + "vi.mocked(pick).mockReturnValue(1)\n" * 30
    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {
            "web/a.ts": _PICK,
            "web/a.test.ts": spec,
            "web/b.ts": "import { pick } from './a'\nexport const run = () => [pick]\n",
        },
    )

    out = await edit_set_block(session, repo_id, tmp_path, node, _collector(tmp_path))

    assert list(out["files"]) == ["web/a.ts", "web/b.ts", "web/a.test.ts"]
    assert out["files"]["web/a.test.ts"] == {"import": [1], "reference": list(range(2, 32))}
    assert out["sites_total"] == 1 + 2 + 31
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_block_over_its_budget_serves_leading_files_with_the_exact_total(
    session, repo_id, tmp_path, monkeypatch
):
    files = {"web/a.ts": _PICK}
    files.update({f"web/u{i:02}.ts": "import { pick } from './a'\npick(1)\n" for i in range(40)})
    node = await _seed_js(session, repo_id, tmp_path, files)
    monkeypatch.setattr(_edit_sites, "effective_char_budget", lambda: 1000)
    collector = _collector(tmp_path)

    out = await edit_set_block(session, repo_id, tmp_path, node, collector)

    assert "web/a.ts" in out["files"]
    assert 1 < len(out["files"]) < 41
    assert out["files_total"] == 41
    assert out["sites_total"] == 1 + 40 * 2
    assert out["complete"] is False
    assert f"{len(out['files'])} of 41 files shown" in out["reasons"][-1]
    # The budget cut says where the rest are; no search is needed.
    assert "hint" not in out
    response: dict = {}
    collector.attach(response)
    assert response["_meta"]["omitted"]["refs"]


@pytest.mark.asyncio
async def test_block_counts_enclosing_symbols_inside_its_budget(
    session, repo_id, tmp_path, monkeypatch
):
    from repowise.server.mcp_server._enclosing import _Span

    files = {"web/a.ts": _PICK}
    files.update({f"web/u{i:02}.ts": "import { pick } from './a'\npick(1)\n" for i in range(40)})
    node = await _seed_js(session, repo_id, tmp_path, files)
    span = [_Span(1, 9, "a_long_enclosing_symbol_name_for_the_budget")]

    async def _ranges(_session, _repo_id, paths):
        return {p: span for p in paths}

    monkeypatch.setattr(_edit_sites, "enclosing_ranges", _ranges)
    monkeypatch.setattr(_edit_sites, "effective_char_budget", lambda: 4000)

    out = await edit_set_block(session, repo_id, tmp_path, node, _collector(tmp_path))

    shown = out["files"]
    assert 1 < len(shown) < 41
    assert out["files_total"] == 41
    assert all("in" in kinds for path, kinds in shown.items() if path != "web/a.ts")
    assert len(json.dumps(shown, separators=(",", ":"))) <= int(4000 * _edit_sites._BLOCK_SHARE)
    assert f"{len(shown)} of 41 files shown" in out["reasons"][-1]


@pytest.mark.asyncio
async def test_a_failed_enclosing_read_leaves_the_block_and_session_usable(
    session, repo_id, tmp_path, monkeypatch
):
    from sqlalchemy import text

    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {"web/a.ts": _PICK, "web/b.ts": "import { pick } from './a'\npick(1)\n"},
    )

    async def _broken(s, _repo_id, _paths):
        await s.execute(text("SELECT * FROM no_such_table"))

    monkeypatch.setattr(_edit_sites, "enclosing_ranges", _broken)

    out = await edit_set_block(session, repo_id, tmp_path, node)

    assert out["files"]["web/b.ts"] == {"import": [1], "reference": [2]}
    # The savepoint rolled back only the failed read.
    assert (await session.execute(text("SELECT 1"))).scalar() == 1


@pytest.mark.asyncio
async def test_prose_mentions_are_counted_and_listed_only_when_asked(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path)
    with (tmp_path / _USER).open("a", encoding="utf-8") as fh:
        fh.write(
            "\n\n# backend_of picks the backend\n"
            "def g():\n"
            '    """Calls backend_of once."""\n'
            '    raise ValueError("backend_of failed")\n'
            '__all__ = ["backend_of"]\n'
            'hint: "Optional[backend_of]" = None\n'
            'mock.patch("pkg.catalog.backend_of.cache")\n'
        )

    out = await edit_set_block(session, repo_id, tmp_path, node)
    wide = await edit_set_block(session, repo_id, tmp_path, node, prose=True)

    assert out["prose_lines"] == 3
    # A type written as a string is a reference; a name or dotted target in a
    # string is its own kind.
    assert out["files"][_USER] == {
        "import": [3],
        "call": [9],
        "reference": [18],
        "string": [10, 17, 19],
    }
    assert out["complete"] is True
    assert wide["files"][_USER]["prose"] == [13, 15, 16]
    assert "prose_lines" not in wide


@pytest.mark.asyncio
async def test_typescript_comments_are_prose_and_jsx_tags_are_code(session, repo_id, tmp_path):
    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {
            "web/a.ts": _PICK,
            "web/v.tsx": (
                "import { pick } from './a'\n"
                "// `pick` chooses one\n"
                "/**\n * Wraps `pick`.\n */\n"
                "export const V = () => <p>Don't <pick>x</pick></p>\n"
                "const s = 'pick'\n"
            ),
        },
    )

    out = await edit_set_block(session, repo_id, tmp_path, node)

    assert out["files"]["web/v.tsx"] == {"import": [1], "reference": [6], "string": [7]}
    assert out["prose_lines"] == 2


@pytest.mark.asyncio
async def test_mock_patch_targets_are_strings_not_references(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path)
    with (tmp_path / _USER).open("a", encoding="utf-8") as fh:
        fh.write(
            '@mock.patch("pkg.catalog.backend_of")\n'
            "def t1(m): ...\n"
            "with patch.object(catalog, 'backend_of', return_value=1): ...\n"
            'monkeypatch.setattr("pkg.catalog.backend_of", lambda n: n)\n'
            'mocker.patch("pkg.catalog.backend_of", backend_of)\n'
            'fn = f"{backend_of}"\n'
            'fn = vars(catalog)["backend_of"]\n'
            'names = ["backend_of"]\n'
        )

    out = await edit_set_block(session, repo_id, tmp_path, node)

    files = out["files"][_USER]
    assert files["string"] == [10, 11, 13, 14, 18]
    # A line that also names it in code stays a reference.
    assert files["reference"] == [15, 16, 17]
    assert out["complete"] is True


@pytest.mark.asyncio
async def test_forward_reference_annotations_stay_references(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path)
    with (tmp_path / _USER).open("a", encoding="utf-8") as fh:
        fh.write(
            'def t2(u: "backend_of") -> None: ...\n'
            'def t3() -> "backend_of": ...\n'
            'T = TypeVar("T", bound="backend_of")\n'
            'v = cast("backend_of", w)\n'
            'getattr(catalog, "backend_of")\n'
            'z = {"target": "pkg.catalog.backend_of"}\n'
            'w = lambda: "backend_of"\n'
            'x: Union["backend_of", None] = None\n'
            'y = sorted(xs, key=lambda n: "backend_of")\n'
        )

    out = await edit_set_block(session, repo_id, tmp_path, node)

    # A type written as a string uses it in code; a getattr name, a dict value
    # or a lambda body does not.
    files = out["files"][_USER]
    assert files["reference"] == [11, 12, 13, 14, 18]
    assert files["string"] == [10, 15, 16, 17, 19]


@pytest.mark.asyncio
async def test_spy_targets_in_typescript_are_strings(session, repo_id, tmp_path):
    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {
            "web/a.ts": _PICK,
            "web/a.test.ts": (
                "import * as mod from './a'\n"
                "import { pick } from './a'\n"
                "vi.spyOn(mod, 'pick')\n"
                'jest.spyOn(mod, "pick").mockReturnValue(1)\n'
                "expect(pick).toBe(1)\n"
                "mod['pick'](2)\n"
                "mod?.['pick'](3)\n"
            ),
        },
    )

    out = await edit_set_block(session, repo_id, tmp_path, node)

    # A string subscript is a member access, not a string target.
    assert out["files"]["web/a.test.ts"] == {
        "import": [2],
        "reference": [5, 6, 7],
        "string": [3, 4],
    }


@pytest.mark.asyncio
async def test_import_alias_uses_are_their_own_kind(session, repo_id, tmp_path):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/api.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})],
    )
    (tmp_path / "app" / "api.py").write_text(
        "from pkg.catalog import backend_of as pick_backend\n\nx = pick_backend(1)\n",
        encoding="utf-8",
    )

    out = await edit_set_block(session, repo_id, tmp_path, node)

    assert out["files"]["app/api.py"] == {"import": [1], "alias": [3]}


@pytest.mark.asyncio
async def test_a_module_named_like_the_symbol_is_not_a_site(session, repo_id, tmp_path):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/api.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})],
    )
    (tmp_path / "app" / "api.py").write_text(
        "from pkg.backend_of import other\nfrom pkg.catalog import backend_of\n",
        encoding="utf-8",
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert [s for s in _sites(out) if s[0] == "app/api.py"] == [("app/api.py", 2, "import")]


@pytest.mark.asyncio
async def test_a_file_committed_since_the_index_is_read_live(
    session, repo_id, tmp_path, monkeypatch
):
    from repowise.core.workspace.update import state

    node = await _seed(session, repo_id, tmp_path)
    (tmp_path / "app" / "new.py").write_text(
        "from pkg.catalog import backend_of\nbackend_of(2)\n", encoding="utf-8"
    )
    monkeypatch.setattr(_edit_sites, "read_live_head", lambda _p: "b" * 40)
    monkeypatch.setattr(state, "resolve_indexed_commit", lambda *_a: state.IndexedCommit("a" * 40))
    monkeypatch.setattr(
        _edit_sites, "_changed_files_between", lambda *_a: frozenset({"app/new.py", "gone.py"})
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("app/new.py", 2, "call") in _sites(out)
    assert out["complete"] is False
    assert "unindexed edits name it: app/new.py" in out["reasons"]


@pytest.mark.asyncio
async def test_an_index_behind_head_that_git_cannot_diff_is_incomplete(
    session, repo_id, tmp_path, monkeypatch
):
    from repowise.core.workspace.update import state

    node = await _seed(session, repo_id, tmp_path)
    monkeypatch.setattr(_edit_sites, "read_live_head", lambda _p: "b" * 40)
    monkeypatch.setattr(state, "resolve_indexed_commit", lambda *_a: state.IndexedCommit("a" * 40))
    monkeypatch.setattr(_edit_sites, "_changed_files_between", lambda *_a: None)

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "the index is behind HEAD and git cannot list what changed" in out["reasons"]


@pytest.mark.asyncio
async def test_get_context_lists_a_flood_of_references_whole(setup_mcp, session, tmp_path):
    from repowise.server.mcp_server import get_context

    await _seed(session, setup_mcp, tmp_path)
    await session.commit()
    with (tmp_path / _USER).open("a", encoding="utf-8") as fh:
        fh.write("spies = [\n" + "    backend_of,\n" * 40 + "]\n")

    resp = await get_context([_SYM], include=["references"])
    refs = resp["targets"][_SYM]["references"]

    assert refs["files"][_USER]["reference"] == list(range(12, 52))
    assert refs["complete"] is True


@pytest.mark.asyncio
async def test_get_context_references_plus_lists_prose(setup_mcp, session, tmp_path):
    from repowise.server.mcp_server import get_context

    await _seed(session, setup_mcp, tmp_path)
    await session.commit()
    with (tmp_path / _USER).open("a", encoding="utf-8") as fh:
        fh.write("# backend_of\n")

    plain = (await get_context([_SYM], include=["references"]))["targets"][_SYM]["references"]
    plus = (await get_context([_SYM], include=["references+"]))["targets"][_SYM]["references"]

    assert plain["prose_lines"] == 1
    assert plus["files"][_USER]["prose"] == [11]


@pytest.mark.parametrize(
    "line",
    [
        "export const g = choose.bind(null);",
        "export const f = choose.call;",
        "module.exports.x = choose.y;",
    ],
)
def test_alias_member_access_on_an_export_line_is_incomplete(line: str) -> None:
    lines = ['import { pick as choose } from "./d";', line]
    assert _edit_sites._aliases_leave("u.ts", lines, {"choose"}, {1})


async def _seed_package(
    session, repo_id, tmp_path, files: dict[str, str], language: str, symbol, git: bool = True
):
    """Write *files* and index *symbol* ``(path, name, start, end)``; files are not indexed,
    as only the live tree decides which share its package."""
    if git:
        # JVM package files are found by git grep.
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    path, name, start, end = symbol
    node = GraphNode(
        id="pkg_sym",
        repository_id=repo_id,
        node_id=f"{path}::{name}",
        node_type="symbol",
        name=name,
        file_path=path,
        kind="function" if language in ("go", "rust") else "class",
        language=language,
        start_line=start,
        end_line=end,
        created_at=_NOW,
    )
    session.add(node)
    await session.flush()
    return node


_MODEL = "src/main/java/org/sp/petclinic/model"
_BASE_ENTITY = "package org.sp.petclinic.model;\n\npublic class BaseEntity {\n}\n"


def _model(cls: str, parent: str, package: str = "org.sp.petclinic.model") -> str:
    return f"package {package};\n\npublic class {cls} extends {parent} {{\n}}\n"


@pytest.mark.asyncio
async def test_java_same_package_subclasses_are_listed_and_complete(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {
            f"{_MODEL}/BaseEntity.java": _BASE_ENTITY,
            f"{_MODEL}/NamedEntity.java": _model("NamedEntity", "BaseEntity"),
            f"{_MODEL}/Person.java": _model("Person", "BaseEntity"),
            # Same package under the test root: visible without an import.
            "src/test/java/org/sp/petclinic/model/EntityTests.java": (
                "package org.sp.petclinic.model;\n\nclass EntityTests {\n"
                "    BaseEntity e = new BaseEntity();\n}\n"
            ),
            # Another package naming it fully qualified, with no import.
            "src/main/java/org/sp/petclinic/vet/Vet.java": (
                "package org.sp.petclinic.vet;\n\n"
                "class Vet extends org.sp.petclinic.model.BaseEntity {\n}\n"
            ),
            # A subpackage holding another BaseEntity is not a use.
            f"{_MODEL}/sub/Other.java": _model(
                "BaseEntity", "Object", "org.sp.petclinic.model.sub"
            ),
        },
        "java",
        (f"{_MODEL}/BaseEntity.java", "BaseEntity", 3, 4),
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    sites = _sites(out)
    assert (f"{_MODEL}/BaseEntity.java", 3, "definition") in sites
    assert (f"{_MODEL}/NamedEntity.java", 3, "reference") in sites
    assert (f"{_MODEL}/Person.java", 3, "reference") in sites
    assert ("src/test/java/org/sp/petclinic/model/EntityTests.java", 4, "reference") in sites
    assert ("src/main/java/org/sp/petclinic/vet/Vet.java", 3, "reference") in sites
    assert out["complete"] is True, out.get("reasons")


_CLI = "src/main/java/org/sp/cli"
_TEMPLATE = (
    "package org.sp.cli;\n\npublic class Template {\n    static class TemplateList {\n    }\n}\n"
)


async def _nested_type(session, repo_id, tmp_path, files, name):
    lines = (3, 6) if name == "Template" else (4, 5)
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {f"{_CLI}/Template.java": _TEMPLATE, **files},
        "java",
        (f"{_CLI}/Template.java", name, *lines),
    )
    node.name = name.split("::")[-1]
    return node


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Template", "Template::TemplateList"])
@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("src/native-image/reflect.json", '[{"name": "org.sp.cli.Template$TemplateList"}]\n'),
        ("src/native-image/reflect.json", '["org.sp.cli.Template$TemplateList$Row"]\n'),
        ("app/proguard-rules.pro", "-keep class org.sp.cli.Template$TemplateList { *; }\n"),
        ("pom.xml", "<include>Template$TemplateList.class</include>\n"),
        ("lib/regex.conf", "org\\.sp\\.cli\\.Template\\$TemplateList\n"),
        ("app/loader.js", 'load("org.sp.cli.Template$TemplateList");\n'),
    ],
)
async def test_a_jvm_type_a_config_names_by_its_binary_name_is_incomplete(
    session, repo_id, tmp_path, name, path, text
):
    node = await _nested_type(session, repo_id, tmp_path, {path: text}, name)
    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert out["reasons"] == [f"an unscanned file names it: {path}"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "text"),
    [
        *(
            ("app/rules.pro", f"-keep class org.sp.cli.Template${member} {{ *; }}\n")
            for member in ("*", "**", "1", "$Lambda", "URI")
        ),
        ("app/names.json", '["org.sp.cli.Template$"]\n'),
        ("pom.xml", "<exclude>**/Template$*.class</exclude>\n"),
        ("pom.xml", "<exclude>Template$*.class</exclude>\n"),
        ("build.gradle", "exclude **/Template$TemplateList.class\n"),
    ],
)
async def test_a_jvm_type_before_any_binary_suffix_is_incomplete(
    session, repo_id, tmp_path, path, text
):
    node = await _nested_type(session, repo_id, tmp_path, {path: text}, "Template")
    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert out["reasons"] == [f"an unscanned file names it: {path}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Template", "Template::TemplateList"])
@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("bin/run.sh", 'echo "$TemplateList Template$suffix Template$HOME other$TemplateList"\n'),
        ("bin/run.sh", 'echo "Template$TemplateList Template$Suffix $Template$TemplateList"\n'),
        ("web/app.js", "const Template$TemplateList = 1;\n"),
        ("web/app.js", "this.Template$TemplateList = 1;\n"),
        ("bin/run.sh", 'cp "out/Template$Suffix" "a.Template$HOME"\n'),
        ("web/page.php", '<?php echo "$Template Template$name", $TemplateList;\n'),
        ("src/native-image/reflect.json", '["org.sp.cli.Other$TemplateListing"]\n'),
        ("src/native-image/reflect.json", '["org.sp.cli.Other$TemplateList"]\n'),
    ],
)
async def test_a_dollar_that_is_no_binary_name_leaves_a_jvm_type_complete(
    session, repo_id, tmp_path, name, path, text
):
    node = await _nested_type(session, repo_id, tmp_path, {path: text}, name)
    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "suffix", "text", "edited"),
    [
        ("Template::TemplateList", "java", "org.sp.cli.Template$TemplateList", "org.sp.cli.Template$New"),
        ("Template::TemplateList", "kt", "org.sp.cli.Template\\$TemplateList", "org.sp.cli.Template\\$New"),
        ("Template::TemplateList", "java", "Template$TemplateList$Row", "Template$New$Row"),
        ("Template", "java", "org.sp.cli.Template$TemplateList", "org.sp.cli.New$TemplateList"),
        ("Template", "kt", "org.sp.cli.Template\\$TemplateList", "org.sp.cli.New\\$TemplateList"),
    ],
)
async def test_rename_to_edits_a_binary_name_in_a_jvm_string(
    session, repo_id, tmp_path, name, suffix, text, edited
):
    user = f"{_CLI}/Loader.{suffix}"
    source = 'package org.sp.cli\nclass Loader {\n  n = "%s"\n}\n'

    node = await _nested_type(session, repo_id, tmp_path, {user: source % text}, name)
    out = await edit_set_block(session, repo_id, tmp_path, node, rename_to="New")

    edits = [e for f, row in out["files"].items() if f == user for e in row["edits"]]
    assert [(e["line"], e["new"]) for e in edits] == [(3, f'  n = "{edited}"')]


@pytest.mark.asyncio
async def test_java_package_without_git_to_search_is_incomplete(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {f"{_MODEL}/BaseEntity.java": _BASE_ENTITY},
        "java",
        (f"{_MODEL}/BaseEntity.java", "BaseEntity", 3, 4),
        git=False,
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "java: could not search for package org.sp.petclinic.model" in out["reasons"]


_LEGACY = "package cobra\n\nfunc legacyArgs(args []string) error {\n\treturn nil\n}\n"


@pytest.mark.asyncio
async def test_go_package_is_its_live_directory(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {
            "args.go": _LEGACY,
            "command.go": "package cobra\n\nfunc run(a []string) error {\n\treturn legacyArgs(a)\n}\n",
            # A file the index skipped (generated, build-tagged) still shares the package.
            "zz_generated.go": "package cobra\n\nvar f = legacyArgs\n",
            # The external test package beside it imports it like any other.
            "args_test.go": 'package cobra_test\n\nimport "testing"\n',
            "doc/gen.go": "package doc\n\nfunc legacyArgs() {}\n",
        },
        "go",
        ("args.go", "legacyArgs", 3, 5),
        git=False,
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("command.go", 4, "reference") in _sites(out)
    assert ("zz_generated.go", 3, "reference") in _sites(out)
    assert not any(p == "doc/gen.go" for p, _n, _k in _sites(out))
    assert out["complete"] is True, out.get("reasons")


_TOKEN = "package token\n\nfunc NewServer() *Server {\n\treturn nil\n}\n"
_TOKEN_TEST = """package token_test

import (
	"testing"

	authn "example.com/app/internal/authn"
	"example.com/app/internal/oidc"
	"example.com/app/internal/token"
	tok "example.com/app/internal/token"
)

func TestServers(t *testing.T) {
	_ = token.NewServer()
	_ = tok.NewServer()
	_ = authn.NewServer()
	_ = oidc.NewServer()
}
"""


@pytest.mark.asyncio
async def test_go_use_qualified_by_another_package_is_not_a_site(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {
            "go.mod": "module example.com/app\n\ngo 1.22\n",
            "internal/token/server.go": _TOKEN,
            "internal/token/server_test.go": _TOKEN_TEST,
        },
        "go",
        ("internal/token/server.go", "NewServer", 3, 5),
        git=False,
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    lines = {n for p, n, _k in _sites(out) if p == "internal/token/server_test.go"}
    # token.NewServer and the aliased tok.NewServer; never authn's or oidc's.
    assert lines == {13, 14}
    assert out["complete"] is True, out.get("reasons")


_MAGEFILE = """package main

import (
	"fmt"

	mg "github.com/magefile/mage/mg"
)

type UI mg.Namespace

func Build() error {
	mg.Deps(Clean)
	return nil
}

func (u UI) Deps() error {
	fmt.Println("deps")
	return nil
}

func (u UI) Run() error {
	mg.Deps(u.Deps)
	return nil
}
"""


@pytest.mark.asyncio
async def test_go_method_is_never_named_through_an_import(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {"go.mod": "module example.com/app\n", "magefile.go": _MAGEFILE},
        "go",
        ("magefile.go", "Deps", 16, 19),
        git=False,
    )
    node.node_id, node.kind = "magefile.go::UI::Deps", "method"
    # The graph bound ``mg.Deps(Clean)`` to the method by its name alone.
    session.add(
        _edge(1, repo_id, "magefile.go::Build", node.node_id, "calls", call_lines_json="[12]")
    )
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    lines = {n for p, n, _k in _sites(out) if p == "magefile.go"}
    assert 12 not in lines
    assert {16, 22} <= lines


def test_go_method_named_on_a_local_that_shadows_an_import_is_kept():
    from repowise.server.mcp_server._edit_sites_go import GoForeign, GoTarget

    lines = [
        "package main",
        'import "example.com/app/config"',
        "func run() {",
        "	config := load()",
        "	config.Reload()",
        "}",
    ]
    judge = GoForeign(lines, {2}, GoTarget("example.com/app", "", "main"), member=True)
    text = lines[4]
    m = next(re.finditer(r"\bReload\b", text))
    assert judge(text, m) is False


@pytest.mark.asyncio
async def test_go_directory_holding_another_package_is_incomplete(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {"args.go": _LEGACY, "gen.go": "//go:build ignore\n\npackage main\n"},
        "go",
        ("args.go", "legacyArgs", 3, 5),
        git=False,
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "go: another package shares its directory: gen.go" in out["reasons"]


@pytest.mark.asyncio
async def test_kotlin_same_package_in_another_directory_is_listed(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {
            "src/com/ex/Util.kt": "package com.ex\n\nclass Helper {\n}\n",
            "src/com/ex/Main.kt": "package com.ex\n\nval h = Helper()\n",
            # Kotlin does not tie a package to its directory.
            "app/misc/Extra.kt": "package com.ex\n\nval e = Helper()\n",
        },
        "kotlin",
        ("src/com/ex/Util.kt", "Helper", 3, 4),
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("src/com/ex/Main.kt", 3, "reference") in _sites(out)
    assert ("app/misc/Extra.kt", 3, "reference") in _sites(out)
    assert out["complete"] is True, out.get("reasons")


_OPEN_RO = "pub(crate) fn open_ro(path: &str) -> u8 {\n    0\n}\n"


@pytest.mark.asyncio
async def test_rust_path_qualified_uses_are_listed_and_complete(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {
            "src/index.rs": _OPEN_RO,
            # No ``use``: the path names the function.
            "src/source.rs": "fn read(p: &str) -> u8 {\n    crate::index::open_ro(p)\n}\n",
            "src/memory/mod.rs": "fn up(p: &str) -> u8 {\n    super::index::open_ro(p)\n}\n",
            # Names it only as a longer word: not a site.
            "src/other.rs": "fn open_ro_all() {}\nfn f() { crate::other::open_ro_all() }\n",
        },
        "rust",
        ("src/index.rs", "open_ro", 1, 3),
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    sites = _sites(out)
    assert ("src/source.rs", 2, "reference") in sites
    assert ("src/memory/mod.rs", 2, "reference") in sites
    assert not any(p == "src/other.rs" for p, _n, _k in sites)
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_rust_method_called_on_a_value_stays_incomplete(session, repo_id, tmp_path):
    """``value.open()`` names no path: the member scan still says what it cannot see."""
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {
            "src/index.rs": "pub struct Store;\n\nimpl Store {\n    pub fn open(&self) {}\n}\n",
            "src/app.rs": "fn go() {\n    crate::make().open();\n}\n",
        },
        "rust",
        ("src/index.rs", "Store::open", 4, 4),
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "member: an unscanned file names it: src/app.rs" in out["reasons"]


@pytest.mark.asyncio
async def test_rust_without_git_to_search_is_incomplete(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {"src/index.rs": _OPEN_RO},
        "rust",
        ("src/index.rs", "open_ro", 1, 3),
        git=False,
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "rust: could not search for ::open_ro" in out["reasons"]


_FIND = (
    "package cobra\n\nfunc run(args []string) error {\n\treturn Find(args)\n}\n\n"
    "func Find(args []string) error {\n\treturn nil\n}\n"
)


@pytest.mark.asyncio
async def test_dirty_file_labels_a_shifted_call_as_a_call(session, repo_id, tmp_path, monkeypatch):
    node = await _seed_package(
        session, repo_id, tmp_path, {"find.go": _FIND}, "go", ("find.go", "Find", 7, 9), git=False
    )
    session.add(_edge(1, repo_id, "find.go::run", "find.go::Find", "calls", call_lines_json="[4]"))
    await session.flush()
    # Three lines inserted above both: the call lands on Find's indexed line.
    edited = _FIND.replace("\n\nfunc run", "\n\n// a\n// b\n// c\nfunc run", 1)
    (tmp_path / "find.go").write_text(edited, encoding="utf-8")
    _dirty(monkeypatch, frozenset({"find.go"}))

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert _sites(out) == [("find.go", 10, "definition"), ("find.go", 7, "call")]
    assert not any(r.startswith("stale") for r in out.get("reasons", []))


_OP = """package p;

enum Op {
    PLUS {
        int apply(int a) { return a; }
    };
    abstract int apply(int a);
}

class Box {
    void put(int x) {}
    void put(String s) {}
}
"""


@pytest.mark.parametrize(
    ("symbol_id", "parent", "line"),
    [("p/Op.java::Box::put#1(String)", "Box", 13), ("p/Op.java::Op::PLUS::apply", "Op", 6)],
)
def test_live_definition_relocates_overloads_and_enum_constant_members(
    tmp_path, symbol_id, parent, line
):
    (tmp_path / "p").mkdir()
    # One line inserted at the top moves every symbol down by one.
    (tmp_path / "p" / "Op.java").write_text("// edited\n" + _OP, encoding="utf-8")
    node = GraphNode(
        node_id=symbol_id, file_path="p/Op.java", start_line=1, end_line=1, parent_symbol_id=parent
    )

    name = _edit_sites._bare_name(node)

    assert _edit_sites._live_definition(tmp_path, node, name, "java") == (line, line)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("header", "facade"), [("", "UtilKt"), ('@file:JvmName("Tools")\n', "Tools")]
)
async def test_java_callers_of_a_kotlin_top_level_function_are_listed(
    session, repo_id, tmp_path, header, facade
):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {
            "src/com/ex/Util.kt": f"{header}package com.ex\n\nfun foo() = 1\n",
            "src/app/A.java": (
                f"package app;\n\nimport com.ex.{facade};\n\n"
                f"class A {{ int a = {facade}.foo(); }}\n"
            ),
            "src/app/B.java": (
                f"package app;\n\nimport static com.ex.{facade}.foo;\n\nclass B {{ int b = foo(); }}\n"
            ),
        },
        "kotlin",
        ("src/com/ex/Util.kt", "foo", 3 + bool(header), 3 + bool(header)),
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    sites = _sites(out)
    assert ("src/app/A.java", 5, "reference") in sites
    assert ("src/app/B.java", 3, "import") in sites
    assert ("src/app/B.java", 5, "reference") in sites
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_oversize_package_file_is_incomplete(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {"args.go": _LEGACY, "big.go": "package cobra\n" + "// x\n" * 500_000},
        "go",
        ("args.go", "legacyArgs", 3, 5),
        git=False,
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "unreadable: big.go" in out["reasons"]


@pytest.mark.asyncio
async def test_same_name_re_export_is_not_a_rename(session, repo_id, tmp_path):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("pkg/__init__.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})],
    )
    (tmp_path / "pkg" / "__init__.py").write_text(
        "from .catalog import backend_of as backend_of\n", encoding="utf-8"
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("pkg/__init__.py", 1, "import") in _sites(out)
    assert out["complete"] is True, out.get("reasons")


async def _seed_method(session, repo_id, tmp_path, outside: str):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "pkg").mkdir()
    (tmp_path / "app").mkdir()
    (tmp_path / "pkg" / "store.py").write_text(
        "class Store:\n    def fetch_rows(self):\n        return []\n", encoding="utf-8"
    )
    (tmp_path / "app" / "use.py").write_text(
        "from pkg.store import Store\n\nrows = Store().fetch_rows()\n", encoding="utf-8"
    )
    (tmp_path / "app" / "other.py").write_text(outside, encoding="utf-8")
    sym = "pkg/store.py::Store::fetch_rows"
    node = GraphNode(
        id="ref_method",
        repository_id=repo_id,
        node_id=sym,
        node_type="symbol",
        name="fetch_rows",
        file_path="pkg/store.py",
        kind="method",
        language="python",
        start_line=2,
        end_line=3,
        created_at=_NOW,
    )
    session.add_all(
        [
            node,
            _edge(
                1, repo_id, "app/use.py", "pkg/store.py", "imports", imported_names_json='["Store"]'
            ),
            _edge(2, repo_id, "app/use.py::__module__", sym, "calls", call_lines_json="[3]"),
        ]
    )
    await session.flush()
    return node


@pytest.mark.asyncio
async def test_member_with_no_untyped_access_elsewhere_is_complete(session, repo_id, tmp_path):
    node = await _seed_method(session, repo_id, tmp_path, "fetch_rows_total = 0\n")

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("app/use.py", 3, "call") in _sites(out)
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_member_called_on_a_receiver_the_graph_did_not_type_is_a_call(
    session, repo_id, tmp_path
):
    node = await _seed_method(session, repo_id, tmp_path, "fetch_rows_total = 0\n")
    (tmp_path / "app" / "use.py").write_text(
        "from pkg.store import Store\n\n"
        "rows = Store().fetch_rows()\n"
        "def load(db: Store):\n"
        "    return db.fetch_rows(\n        limit=1)\n"
        "    # db.fetch_rows() in a comment\n"
        "    spy = mock.MagicMock(wraps=db.fetch_rows)\n"
        "    log('db.fetch_rows() failed', db)\n",
        encoding="utf-8",
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    kinds = {n: k for p, n, k in _sites(out) if p == "app/use.py"}
    # The comment, the value use and the sentence in a string stay references.
    assert kinds == {3: "call", 5: "call", 7: "reference", 8: "reference", 9: "reference"}


@pytest.mark.asyncio
async def test_member_call_on_a_variable_named_like_a_definition_keyword(
    session, repo_id, tmp_path
):
    node = await _seed_method(session, repo_id, tmp_path, "fetch_rows_total = 0\n")
    (tmp_path / "app" / "use.py").write_text(
        "from pkg.store import Store\n\n"
        "rows = Store().fetch_rows()\n"
        "for sub in subs: sub.fetch_rows()\n"
        "if fn is not None and fn.fetch_rows(): pass\n"
        "tail = rows[::fetch_rows(2)]\n"
        "tail = rows[n::fetch_rows(2)]\n",
        encoding="utf-8",
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    kinds = {n: k for p, n, k in _sites(out) if p == "app/use.py"}
    # A variable named ``sub`` or ``fn`` opens no definition; a slice step is no receiver.
    assert kinds == {3: "call", 4: "call", 5: "call", 6: "reference", 7: "reference"}


@pytest.mark.asyncio
async def test_member_on_a_scope_operator_is_a_call_where_it_scopes(session, repo_id, tmp_path):
    node = await _seed_method(session, repo_id, tmp_path, "fetch_rows_total = 0\n")
    (tmp_path / "app" / "use.php").write_text(
        "<?php\n$a = Store::fetch_rows(1);\n$b = ::fetch_rows(2);\n", encoding="utf-8"
    )
    session.add(
        _edge(3, repo_id, "app/use.php", "pkg/store.py", "imports", imported_names_json="[]")
    )
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    kinds = {n: k for p, n, k in _sites(out) if p == "app/use.php"}
    assert kinds == {2: "call", 3: "reference"}


@pytest.mark.asyncio
async def test_member_named_after_a_spread_is_no_receiver_call(session, repo_id, tmp_path):
    node = await _seed_method(session, repo_id, tmp_path, "fetch_rows_total = 0\n")
    (tmp_path / "app" / "spread.ts").write_text(
        "const all = [...fetch_rows(id)]\nconst one = store.fetch_rows()\n", encoding="utf-8"
    )
    session.add(
        _edge(3, repo_id, "app/spread.ts", "pkg/store.py", "imports", imported_names_json="[]")
    )
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    kinds = {n: k for p, n, k in _sites(out) if p == "app/spread.ts"}
    assert kinds == {1: "reference", 2: "call"}


@pytest.mark.asyncio
async def test_member_accessed_on_an_untyped_receiver_names_the_file(session, repo_id, tmp_path):
    node = await _seed_method(
        session, repo_id, tmp_path, "def load(store):\n    return store.fetch_rows()\n"
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "member: an unscanned file names it: app/other.py" in (out["reasons"])


@pytest.mark.asyncio
async def test_member_named_by_an_inherited_bare_use_elsewhere_is_incomplete(
    session, repo_id, tmp_path
):
    # No receiver is written, yet the file may still reach the member.
    node = await _seed_method(
        session, repo_id, tmp_path, "class Sub(Base):\n    run = fetch_rows\n"
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "member: an unscanned file names it: app/other.py" in out["reasons"]


@pytest.mark.asyncio
async def test_a_method_reached_through_its_base_names_the_base(session, repo_id, tmp_path):
    node = await _seed_method(session, repo_id, tmp_path, "fetch_rows_total = 0\n")
    base = "pkg/base.py::BaseStore::fetch_rows"
    session.add(_edge(90, repo_id, base, node.node_id, "dispatches_to", confidence=0.75))
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert f"calls through the base method are not listed: {base}" in out["reasons"]


@pytest.mark.asyncio
async def test_an_overridden_method_names_its_overrides(session, repo_id, tmp_path):
    node = await _seed_method(session, repo_id, tmp_path, "fetch_rows_total = 0\n")
    override = "pkg/sql.py::SqlStore::fetch_rows"
    session.add(_edge(91, repo_id, node.node_id, override, "dispatches_to", confidence=0.75))
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert f"1 overriding methods are not listed: {override}" in out["reasons"]


@pytest.mark.asyncio
async def test_uses_an_importing_file_binds_itself_are_not_sites(session, repo_id, tmp_path):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/api.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})],
    )
    (tmp_path / "app" / "api.py").write_text(
        "from pkg import catalog\n"
        "from pkg.catalog import MODELS\n"
        "\n"
        "class Row:\n"
        "    backend_of: str = ''\n"
        "\n"
        "def run(ctx, backend_of=None):\n"
        "    ctx.backend_of\n"
        "    backend_of = 1\n"
        "    return catalog.backend_of(Row(backend_of='x'))\n",
        encoding="utf-8",
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    # Only the use through the imported module is the symbol.
    assert [s for s in _sites(out) if s[0] == "app/api.py"] == [("app/api.py", 10, "reference")]
    assert out["complete"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("ROW = {backend_of: 1}", True),
        ("ROW = {'é': 1, backend_of: 2}", True),
        ("ROW = {\n    backend_of: 1,\n}", True),
        ("PART = MODELS[0, backend_of:2]", True),
        ("TEXT = f'{backend_of:>10}'", True),
        ("for x in MODELS, backend_of:\n    pass", True),
        ("ROW = {1: lambda: backend_of}", True),
        ("backend_of: str = ''", False),
        ("k = 0; backend_of: int = 1", False),
        ("k = 1\rj = 2\nclass Row:\n    backend_of: str", False),
        ("match MODELS:\n    case backend_of:\n        pass", False),
        ("match MODELS:\n    case int() as backend_of:\n        pass", False),
        ("match MODELS:\n    case {1: x} if x is backend_of:\n        pass", True),
        ("def run(*backend_of: int):\n    pass", False),
        ("def run(**backend_of: int):\n    pass", False),
        ("class Row:\n    backend_of: str", False),
        ("def run(a, backend_of: str):\n    pass", False),
        ("def run(\n    a,\n    backend_of: str,\n):\n    pass", False),
        ("PICK = {'é': 1, 2: lambda a, backend_of: a}", False),
        ("ROW = dict(a=1, backend_of=2)", False),
    ],
)
async def test_a_name_before_a_colon_is_a_use_unless_it_declares(
    session, repo_id, tmp_path, line, kept
):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/api.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})],
    )
    (tmp_path / "app" / "api.py").write_text(
        f"from pkg.catalog import MODELS, backend_of\n{line}\n", encoding="utf-8"
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    at = 1 + next(i for i, t in enumerate(line.split("\n"), 1) if "backend_of" in t)
    sites = [s for s in _sites(out) if s[0] == "app/api.py"]
    assert sites == [("app/api.py", 1, "import"), *([("app/api.py", at, "reference")] * kept)]
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_a_use_no_field_could_be_stays_complete_in_a_file_that_does_not_parse(
    session, repo_id, tmp_path
):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/api.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})],
    )
    (tmp_path / "app" / "api.py").write_text(
        "from pkg.catalog import backend_of\nif x == backend_of:\n    print 'python 2'\n",
        encoding="utf-8",
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("app/api.py", 2, "reference") in _sites(out)
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_a_byte_order_mark_hides_no_import_and_no_field(session, repo_id, tmp_path):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/api.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})],
    )
    (tmp_path / "app" / "api.py").write_text(
        "from pkg.catalog import backend_of\nROW = {backend_of: 1}\nclass Row:\n    backend_of: str\n",
        encoding="utf-8-sig",
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    sites = [s for s in _sites(out) if s[0] == "app/api.py"]
    assert sites == [("app/api.py", 1, "import"), ("app/api.py", 2, "reference")]
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", ["print 'python 2'\nROW = {backend_of: 1}\n", "k = 1\nROW = {backend_of: 1\n"]
)
async def test_a_name_before_a_colon_in_a_file_that_does_not_parse_is_incomplete(
    session, repo_id, tmp_path, body
):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[("app/api.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'})],
    )
    (tmp_path / "app" / "api.py").write_text(
        f"from pkg.catalog import backend_of\n{body}", encoding="utf-8"
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("app/api.py", 3, "reference") in _sites(out)
    assert out["complete"] is False
    assert any("app/api.py" in reason for reason in out["reasons"])


@pytest.mark.asyncio
async def test_rename_to_edits_a_dict_key(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path)
    (tmp_path / _USER).write_text(
        "from pkg.catalog import backend_of\nROW = {\n    backend_of: 1,\n}\n", encoding="utf-8"
    )

    out = await edit_set_block(session, repo_id, tmp_path, node, rename_to="engine_of")

    assert _edits(out, _USER)[3] == ("    backend_of: 1,", "    engine_of: 1,")


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["const row = { [pick]: 1 };", "const row = { pick };"])
async def test_a_computed_or_shorthand_key_in_typescript_is_a_site(
    session, repo_id, tmp_path, body
):
    files = {"web/a.ts": _PICK, "web/b.ts": f"import {{ pick }} from './a';\n{body}\n"}
    node = await _seed_js(session, repo_id, tmp_path, files)

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert ("web/b.ts", 2, "reference") in _sites(out)


@pytest.mark.asyncio
async def test_a_typescript_mock_key_is_a_site_and_a_local_mock_is_not(session, repo_id, tmp_path):
    node = await _seed_js(
        session,
        repo_id,
        tmp_path,
        {
            "web/a.ts": _PICK,
            "web/a.test.ts": (
                "const pick = vi.fn();\n"
                "vi.mock('./a', () => ({\n"
                "  pick: (...args) => pick(...args),\n"
                "}));\n"
                "pick.mockReset();\n"
            ),
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert [s for s in _sites(out) if s[0] == "web/a.test.ts"] == [
        ("web/a.test.ts", 3, "reference")
    ]


@pytest.mark.asyncio
async def test_another_class_member_of_the_same_name_is_not_listed(session, repo_id, tmp_path):
    node = await _seed_method(
        session,
        repo_id,
        tmp_path,
        "class Other:\n"
        "    def fetch_rows(self):\n"
        "        return self.fetch_rows()\n"
        "\n"
        "    def load(self, store):\n"
        "        return store.fetch_rows()\n",
    )
    session.add(
        _edge(
            92, repo_id, "app/other.py", "pkg/store.py", "imports", imported_names_json='["Store"]'
        )
    )
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert [s for s in _sites(out) if s[0] == "app/other.py"] == [("app/other.py", 6, "reference")]
    assert out["complete"] is False
    assert any(r.startswith("another class defines its own member") for r in out["reasons"])


@pytest.mark.parametrize(
    ("holder", "user", "handed"),
    [
        # A dotted file name and an index file are named by their import specifier.
        ("web/user.service.ts", "import * as s from './user.service'\nconst m = s\n", True),
        ("web/lib/index.ts", "import * as s from './lib/index'\nconst m = s\n", True),
        ("web/lib/index.ts", "import * as s from './lib'\nconst m = s\n", True),
        # A directory specifier names the directory's index.
        ("web/index.ts", "import * as s from '.'\nconst m = s\n", True),
        ("web/index.ts", "const s = require('../web')\nconst m = s\n", True),
        # A relative specifier resolves from the importing file: another
        # directory's index, or a same-named file elsewhere, is not the module.
        ("web/lib/index.ts", "import * as s from './api/index'\nconst m = s\n", False),
        ("web/lib/index.ts", "import * as s from '..'\nconst m = s\n", False),
        ("web/x/a.ts", "import * as s from './a'\nconst m = s\n", False),
        # A JavaScript literal holding the namespace hands it on.
        ("web/a.ts", "import * as s from './a'\nconst api = { s }\n", True),
        ("web/a.ts", "import * as s from './a'\nconst api = { k: s, j: 1 }\n", True),
        ("web/a.ts", "import * as s from './a'\nconst all = [s]\n", True),
        ("web/a.ts", "import * as s from './a'\nconst api = { a, s }\n", True),
        # Call arguments are not a literal, as ``f(mod)`` is not.
        ("web/a.ts", "import * as s from './a'\nexpect(a, s, b)\n", False),
        ("web/a.ts", "import * as s from './a'\nf({ a }, s, b)\n", False),
        # A package specifier names an index by its directory.
        ("web/lib/index.ts", "import * as s from 'pkg/index'\nconst m = s\n", False),
        ("web/lib/index.ts", "import * as s from 'app/lib/index'\nconst m = s\n", True),
        # A member of the required module is not the module.
        ("web/m.ts", "const s = require('./m').helper\nconst m = s\n", False),
        # A comparison reads the namespace, it does not hand it on.
        ("web/a.ts", "import * as s from './a'\nconst ok = s !== undefined\n", False),
        ("web/a.ts", "import * as s from './a'\nfunction f() { return s != null }\n", False),
        ("web/a.ts", "import * as s from './a'\nconst m = s!\n", True),
        # A Python module named index is imported by that name.
        ("pkg/index.py", "from pkg import index\nm = index\n", True),
        # A keyword argument passes the module to a call, as a positional one does.
        (
            "pkg/catalog.py",
            "from pkg import catalog\npatch.object(target=catalog, attr='x')\n",
            False,
        ),
    ],
)
def test_a_module_handed_on_is_found_by_the_name_its_import_spells(tmp_path, holder, user, handed):
    rel = "web/u.ts" if holder.startswith("web/") else "app/u.py"
    (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / rel).write_text(user, encoding="utf-8")

    assert _edit_sites._hands_on_module(tmp_path, rel, {holder}) is handed


@pytest.mark.parametrize("name", ["backend_of", "$scope", "operator+", "__init__"])
def test_the_hint_query_is_read_as_a_regex_by_search_codebase(name):
    from repowise.server.mcp_server._query_shape import query_pattern

    shape = query_pattern(_edit_sites._word_regex(name))

    assert shape is not None and shape[0] == "regex"


@pytest.mark.asyncio
async def test_a_budget_cut_beside_another_reason_still_gives_the_hint(
    session, repo_id, tmp_path, monkeypatch
):
    files = {"web/a.ts": _PICK, "web/m.ts": "import * as a from './a'\nconst m = a\nm.pick(1)\n"}
    files.update({f"web/u{i:02}.ts": "import { pick } from './a'\npick(1)\n" for i in range(40)})
    node = await _seed_js(session, repo_id, tmp_path, files)
    node.name = "web.a.pick"  # a qualified name: the query keeps its last part
    monkeypatch.setattr(_edit_sites, "effective_char_budget", lambda: 1000)

    out = await edit_set_block(session, repo_id, tmp_path, node, _collector(tmp_path))

    assert len(out["reasons"]) > 1
    assert "files shown to fit" in out["reasons"][-1]
    assert out["hint"] == _edit_sites.incomplete_hint("pick")
    assert r'query="\bpick\b"' in out["hint"]


def test_go_method_named_on_a_parameter_alone_on_its_line_is_kept():
    from repowise.server.mcp_server._edit_sites_go import GoForeign, GoTarget

    lines = [
        "package main",
        'import "example.com/app/config"',
        "func run(",
        "\tconfig *Config,",
        ") {",
        "\tconfig.Reload()",
        "}",
    ]
    judge = GoForeign(lines, {2}, GoTarget("example.com/app", "", "main"), member=True)
    text = lines[5]
    assert judge(text, next(re.finditer("Reload", text))) is False


def test_go_root_package_without_a_module_is_not_judged():
    from repowise.server.mcp_server._edit_sites_go import GoTarget, go_judge

    target = GoTarget(None, "", "repo")
    assert go_judge("cmd/main.go", ['import "x/repo"'], {1}, target, member=False) is None


def test_go_method_named_on_a_grouped_parameter_is_kept():
    from repowise.server.mcp_server._edit_sites_go import GoForeign, GoTarget

    lines = [
        "package main",
        'import "example.com/app/cfg"',
        "func run(cfg, other *Config) {",
        "\tcfg.Reload()",
        "}",
    ]
    judge = GoForeign(lines, {2}, GoTarget("example.com/app", "", "main"), member=True)
    text = lines[3]
    assert judge(text, next(re.finditer("Reload", text))) is False


def test_go_quoted_module_path_is_read_unquoted(tmp_path):
    from repowise.server.mcp_server._edit_sites_go import go_target

    (tmp_path / "go.mod").write_text('module "example.com/app"\n', encoding="utf-8")
    target = go_target(tmp_path, "pkg/a.go", ["package pkg"])
    assert target.import_path == "example.com/app/pkg"


def test_go_method_on_a_guessed_qualifier_is_kept():
    from repowise.server.mcp_server._edit_sites_go import GoForeign, GoTarget

    # The package may declare another name, and ``config`` be a package-level value.
    lines = ["package main", 'import "example.com/app/config"', "\tconfig.Load()"]
    judge = GoForeign(lines, {2}, GoTarget("example.com/app", "", "main"), member=True)
    assert judge(lines[2], next(re.finditer("Load", lines[2]))) is False


# Two classes each with their own ``_init`` (httpx's Client/AsyncClient).
_TWINS = """class Base:
    pass


class Client(Base):
    def __init__(self):
        self._init(1)

    def _init(self, x):
        return x


class AsyncClient(Base):
    def __init__(self):
        self._init(2)

    def _init(self, x):
        return x


class SyncClient(Client):
    def _init(self, x):
        return self._init(x)
"""


async def _seed_twins(session, repo_id, tmp_path, rel: str, text: str, language: str, symbols):
    """Write *rel* and index its symbols ``(node_id, kind, start, end)``; the first is the target."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / rel).write_text(text, encoding="utf-8")
    nodes = [
        GraphNode(
            id=f"twin_{i}",
            repository_id=repo_id,
            node_id=f"{rel}::{sid}",
            node_type="symbol",
            name=sid.split("::")[-1],
            file_path=rel,
            kind=kind,
            language=language,
            start_line=start,
            end_line=end,
            created_at=_NOW,
        )
        for i, (sid, kind, start, end) in enumerate(symbols)
    ]
    session.add_all(nodes)
    await session.flush()
    return nodes[0]


_TWIN_SYMBOLS = [
    ("AsyncClient::_init", "method", 17, 18),
    ("Base", "class", 1, 2),
    ("Client", "class", 5, 10),
    ("Client::_init", "method", 9, 10),
    ("AsyncClient", "class", 13, 18),
    ("SyncClient", "class", 21, 23),
    ("SyncClient::_init", "method", 22, 23),
]


@pytest.mark.asyncio
async def test_an_unrelated_class_s_same_named_member_is_not_a_site(session, repo_id, tmp_path):
    rel = "pkg/client.py"
    node = await _seed_twins(session, repo_id, tmp_path, rel, _TWINS, "python", _TWIN_SYMBOLS)
    session.add_all(
        [
            _edge(1, repo_id, f"{rel}::Client", f"{rel}::Base", "extends"),
            _edge(2, repo_id, f"{rel}::AsyncClient", f"{rel}::Base", "extends"),
            _edge(3, repo_id, f"{rel}::SyncClient", f"{rel}::Client", "extends"),
        ]
    )
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    lines = {n for p, n, _k in _sites(out) if p == rel}
    # Its own definition and the self-call in its own class stay.
    assert {17, 15} <= lines
    # Client's definition and Client's self-call are Client's member.
    assert not {9, 7} & lines
    # SyncClient (headed ``class SyncClient(Client)``) is not related to AsyncClient.
    assert not {22, 23} & lines
    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_a_subclass_override_in_the_definition_file_stays_listed(session, repo_id, tmp_path):
    rel = "pkg/client.py"
    target = ("Client::_init", "method", 9, 10)
    symbols = [target] + [s for s in _TWIN_SYMBOLS if s != target]
    node = await _seed_twins(session, repo_id, tmp_path, rel, _TWINS, "python", symbols)
    session.add_all(
        [
            _edge(1, repo_id, f"{rel}::Client", f"{rel}::Base", "extends"),
            _edge(2, repo_id, f"{rel}::AsyncClient", f"{rel}::Base", "extends"),
        ]
    )
    await session.flush()
    # No extends edge for SyncClient: its header naming Client keeps it related.
    out = await reference_edit_set(session, repo_id, tmp_path, node)

    lines = {n for p, n, _k in _sites(out) if p == rel}
    assert {9, 7, 22, 23} <= lines
    assert not {17, 15} & lines


@pytest.mark.asyncio
async def test_a_subclass_by_extends_edge_stays_listed(session, repo_id, tmp_path):
    rel = "pkg/client.py"
    text = _TWINS.replace("class SyncClient(Client):", "class SyncClient(Mixed):")
    target = ("Client::_init", "method", 9, 10)
    symbols = [target] + [s for s in _TWIN_SYMBOLS if s != target]
    node = await _seed_twins(session, repo_id, tmp_path, rel, text, "python", symbols)
    session.add(_edge(1, repo_id, f"{rel}::SyncClient", f"{rel}::Client", "extends"))
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert {22, 23} <= {n for p, n, _k in _sites(out) if p == rel}


_GO_TWINS = """package main

type Go struct{}

type UI struct{}

func (g Go) Lint() error {
	return nil
}

func (u UI) Lint() error {
	return nil
}

type Linter interface {
	Lint() error
}
"""


@pytest.mark.asyncio
@pytest.mark.parametrize("implements", [False, True])
async def test_a_go_receiver_twin_stays_listed(session, repo_id, tmp_path, implements):
    rel = "magefile.go"
    node = await _seed_twins(
        session,
        repo_id,
        tmp_path,
        rel,
        _GO_TWINS,
        "go",
        [
            ("Go::Lint", "method", 7, 9),
            ("Go", "struct", 3, 3),
            ("UI", "struct", 5, 5),
            ("UI::Lint", "method", 11, 13),
            ("Linter", "interface", 15, 17),
            ("Linter::Lint", "method", 16, 16),
        ],
    )
    if implements:
        session.add(_edge(1, repo_id, f"{rel}::Go", f"{rel}::Linter", "method_implements"))
        await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    lines = {n for p, n, _k in _sites(out) if p == rel}
    # A receiver's calls cannot be told apart, so its definition stays with them.
    assert {7, 11, 16} <= lines


@pytest.mark.asyncio
async def test_a_cousin_override_of_an_inherited_member_stays_listed(session, repo_id, tmp_path):
    rel = "pkg/client.py"
    text = _TWINS.replace("    pass\n", "    def _init(self, x): ...\n", 1)
    symbols = [*_TWIN_SYMBOLS, ("Base::_init", "method", 2, 2)]
    node = await _seed_twins(session, repo_id, tmp_path, rel, text, "python", symbols)
    session.add_all(
        [
            _edge(1, repo_id, f"{rel}::Client", f"{rel}::Base", "extends"),
            _edge(2, repo_id, f"{rel}::AsyncClient", f"{rel}::Base", "extends"),
        ]
    )
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    # Both override Base._init: a rename of one reaches the whole family.
    assert {2, 7, 9} <= {n for p, n, _k in _sites(out) if p == rel}


@pytest.mark.asyncio
@pytest.mark.parametrize("unresolved", ["Client", "AsyncClient"])
async def test_a_declared_base_the_index_lacks_keeps_the_twin(
    session, repo_id, tmp_path, unresolved
):
    rel = "pkg/client.py"
    node = await _seed_twins(session, repo_id, tmp_path, rel, _TWINS, "python", _TWIN_SYMBOLS)
    # The twin's class (Client) or the symbol's (AsyncClient) declares ``(Base)``
    # with no extends edge: their inheritance is unknown.
    resolved = {"Client", "AsyncClient"} - {unresolved}
    session.add_all(
        _edge(i, repo_id, f"{rel}::{c}", f"{rel}::Base", "extends") for i, c in enumerate(resolved)
    )
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert {7, 9} <= {n for p, n, _k in _sites(out) if p == rel}


_NESTED = """class Target:
    def run(self):
        return 1


class Outer:
    def run(self):
        return 2

    class Inner(Target):
        def go(self):
            return self.run()
"""


@pytest.mark.asyncio
async def test_self_uses_in_a_twin_class_holding_a_nested_class_are_kept(
    session, repo_id, tmp_path
):
    rel = "pkg/nested.py"
    node = await _seed_twins(
        session,
        repo_id,
        tmp_path,
        rel,
        _NESTED,
        "python",
        [
            ("Target::run", "method", 2, 3),
            ("Target", "class", 1, 3),
            ("Outer", "class", 6, 12),
            ("Outer::run", "method", 7, 8),
            ("Outer::Inner", "class", 10, 12),
        ],
    )
    session.add(_edge(1, repo_id, f"{rel}::Outer::Inner", f"{rel}::Target", "extends"))
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    lines = {n for p, n, _k in _sites(out) if p == rel}
    # Inner inherits Target: its ``self.run()`` is the symbol.
    assert 12 in lines
    # Outer's calls cannot be told apart, so its definition stays with them.
    assert 7 in lines


@pytest.mark.asyncio
async def test_a_symbol_without_indexed_lines_has_no_twins(session, repo_id, tmp_path):
    from repowise.server.mcp_server._edit_sites_twins import sibling_twins

    rel = "pkg/client.py"
    node = await _seed_twins(session, repo_id, tmp_path, rel, _TWINS, "python", _TWIN_SYMBOLS)
    node.start_line = None

    assert await sibling_twins(session, repo_id, node, "_init", set(), frozenset()) is None


_DENSE_C = """/*
 * dense_alloc - carve a chunk
 */
static void *
dense_alloc(int size)
{
\treturn 0;
}

/* dense_alloc but for shared memory. */
void *
shared_alloc(int size)
{
\t// falls back to dense_alloc
\treturn dense_alloc(size);
}
"""


@pytest.mark.asyncio
async def test_c_comments_are_prose_not_references(session, repo_id, tmp_path):
    node = await _seed_package(
        session,
        repo_id,
        tmp_path,
        {"hash.c": _DENSE_C},
        "c",
        ("hash.c", "dense_alloc", 4, 8),
        git=False,
    )

    out = await edit_set_block(session, repo_id, tmp_path, node)

    assert out["files"]["hash.c"] == {"definition": [5], "reference": [15]}
    assert out["prose_lines"] == 3


@pytest.mark.parametrize(
    "text",
    [
        "#error don't do this\nfoo(x);",
        "int a = 1'000; foo(x);",
        "char c = '\\''; foo(x);",
        '#define Q "\nfoo(x);',
    ],
)
def test_a_c_literal_never_masks_the_next_line(text):
    from repowise.server.mcp_server._c_masks import c_family_masks

    full, _comments = c_family_masks(text)
    assert full is not None and "foo(x);" in full.split("\n")[-1]


def test_a_cpp_raw_string_leaves_the_file_unmasked():
    from repowise.server.mcp_server._c_masks import c_family_masks

    assert c_family_masks('auto s = R"x(a " b)x"; foo(x);') == (None, None)


def test_c_mask_reads_openers_splices_and_prefixes():
    from repowise.server.mcp_server._c_masks import c_family_masks

    # ``/*/`` does not close on its own opener.
    full, _ = c_family_masks("/*/ still a comment\nname here */ code();")
    assert full.split("\n") == [" " * 19, " " * 12 + " code();"]
    # A ``//`` comment ending in a backslash runs on into the next line.
    full, _ = c_family_masks("// note \\\nname\ncode();")
    assert full.split("\n")[1:] == ["    ", "code();"]
    # An encoding prefix opens a string; a word or number before a quote does not.
    full, _ = c_family_masks('x = L"name"; y = u8"name"; z = 1\'000;')
    assert "name" not in full and "1'000" in full


def test_c_mask_carries_a_spliced_string_and_reads_keyword_literals():
    from repowise.server.mcp_server._c_masks import c_family_masks

    # A string continued by a backslash stays a string on the next line.
    full, _ = c_family_masks('s = "first \\\nname here";\ncode();')
    assert full.split("\n")[1:] == [" " * 10 + ";", "code();"]
    # A keyword may run straight into a literal.
    full, _ = c_family_masks("return\"name\"; case'n': code();")
    assert "name" not in full and "code();" in full


@pytest.mark.asyncio
async def test_block_greps_the_name_once_for_its_files_and_documents(
    session, repo_id, tmp_path, monkeypatch
):
    from repowise.server.mcp_server import _line_hits

    node = await _seed_method(session, repo_id, tmp_path, "x = 1\n")
    (tmp_path / "README.md").write_text("Call `fetch_rows` for the rows.\n", encoding="utf-8")
    calls = []
    real = _line_hits._git_files_holding

    def counted(root, needle, **kw):
        calls.append(needle)
        return real(root, needle, **kw)

    monkeypatch.setattr(_line_hits, "_git_files_holding", counted)

    out = await edit_set_block(session, repo_id, tmp_path, node, _collector(tmp_path))

    assert out["files"]["README.md"] == {"doc": [1]}
    assert out["files"]["app/use.py"]["call"] == [3]
    assert calls == ["fetch_rows"]
    # No grep answer outlives the block.
    assert _line_hits._HOLDING_MEMO.get() is None


def _edits(out, path):
    return {e["line"]: (e["old"], e["new"]) for e in out["files"][path].get("edits", [])}


@pytest.mark.asyncio
async def test_rename_to_previews_each_listed_line_with_its_indentation(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path)

    out = await edit_set_block(session, repo_id, tmp_path, node, rename_to="engine_of")
    plain = await edit_set_block(session, repo_id, tmp_path, node)
    rows = await reference_edit_set(session, repo_id, tmp_path, node)

    assert _edits(out, _DEF) == {
        2: ('    return backend_of("x")', '    return engine_of("x")'),
        5: ("def backend_of(name):", "def engine_of(name):"),
    }
    assert _edits(out, _USER) == {
        3: ("    backend_of,", "    engine_of,"),
        9: ('        self.b = backend_of("m")', '        self.b = engine_of("m")'),
        10: ('        self.label = "backend_of"', '        self.label = "engine_of"'),
    }
    assert out["complete"] is True, out.get("reasons")
    assert not any("edits" in kinds for kinds in plain["files"].values())
    assert not any({"cols", "source"} & set(s) for s in rows["sites"])


@pytest.mark.asyncio
async def test_rename_to_leaves_the_module_path_and_alias_uses(session, repo_id, tmp_path):
    node = await _seed(
        session,
        repo_id,
        tmp_path,
        extra=[
            ("app/api.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'}),
            ("app/mod.py", _DEF, "imports", {"imported_names_json": '["backend_of"]'}),
        ],
    )
    (tmp_path / "app" / "api.py").write_text(
        "from pkg.catalog import backend_of as pick_backend\n\nx = pick_backend(1)\n",
        encoding="utf-8",
    )
    (tmp_path / "app" / "mod.py").write_text(
        "from pkg.backend_of import backend_of\n", encoding="utf-8"
    )

    out = await edit_set_block(session, repo_id, tmp_path, node, rename_to="engine_of")

    assert _edits(out, "app/api.py") == {
        1: (
            "from pkg.catalog import backend_of as pick_backend",
            "from pkg.catalog import engine_of as pick_backend",
        )
    }
    assert _edits(out, "app/mod.py") == {
        1: ("from pkg.backend_of import backend_of", "from pkg.backend_of import engine_of")
    }


@pytest.mark.asyncio
async def test_rename_to_skips_same_name_lines_and_edits_every_doc_line(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path)
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "other.py").write_text("def backend_of():\n    pass\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "use.md").write_text(
        "Call `backend_of`.\n\nThen backend_of again.\n", encoding="utf-8"
    )
    other = GraphNode(
        id="ref_other",
        repository_id=repo_id,
        node_id="lib/other.py::backend_of",
        node_type="symbol",
        name="backend_of",
        file_path="lib/other.py",
        kind="function",
        language="python",
        start_line=1,
        end_line=2,
        created_at=_NOW,
    )
    session.add(other)
    await session.flush()

    out = await edit_set_block(session, repo_id, tmp_path, node, rename_to="engine_of")

    assert out["files"]["lib/other.py"] == {"same_name": [1]}
    assert _edits(out, "docs/use.md") == {
        1: ("Call `backend_of`.", "Call `engine_of`."),
        3: ("Then backend_of again.", "Then engine_of again."),
    }


@pytest.mark.asyncio
async def test_get_context_rename_to_alone_serves_references_with_edits(
    setup_mcp, session, tmp_path
):
    from repowise.server.mcp_server import get_context

    await _seed(session, setup_mcp, tmp_path)
    await session.commit()

    resp = await get_context([_SYM], rename_to="engine_of")
    refs = resp["targets"][_SYM]["references"]

    assert refs["files"][_DEF]["edits"][0] == {
        "line": 2,
        "old": '    return backend_of("x")',
        "new": '    return engine_of("x")',
    }
    assert "ignored_arguments" not in resp


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "targets"),
    [("", [_SYM]), ("engine of", [_SYM]), ("backend_of", [_SYM]), ("engine_of", [_SYM, _DEF])],
)
async def test_get_context_ignores_a_rename_to_that_names_nothing_new(
    setup_mcp, session, tmp_path, value, targets
):
    from repowise.server.mcp_server import get_context

    await _seed(session, setup_mcp, tmp_path)
    await session.commit()

    resp = await get_context(targets, rename_to=value)

    [entry] = resp["ignored_arguments"]
    assert entry["argument"] == "rename_to"
    assert entry["values"] == [value]
    assert "references" not in resp["targets"][_SYM]


@pytest.mark.asyncio
async def test_rename_to_keeps_a_module_that_shares_the_name(session, repo_id, tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "slugify.py").write_text("def slugify(s):\n    pass\n", encoding="utf-8")
    (tmp_path / "test_s.py").write_text(
        "from pkg.slugify import slugify\n\n"
        '@patch("pkg.slugify.slugify")\n'
        "def test_x(m):\n    slugify(m)\n    pkg.slugify(m)\n",
        encoding="utf-8",
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "s.md").write_text("See pkg/slugify.py for `slugify`.\n", encoding="utf-8")
    node = GraphNode(
        id="slug_sym",
        repository_id=repo_id,
        node_id="pkg/slugify.py::slugify",
        node_type="symbol",
        name="slugify",
        file_path="pkg/slugify.py",
        kind="function",
        language="python",
        start_line=1,
        end_line=2,
        created_at=_NOW,
    )
    imp = _edge(
        1, repo_id, "test_s.py", "pkg/slugify.py", "imports", imported_names_json='["slugify"]'
    )
    session.add_all([node, imp])
    await session.flush()

    out = await edit_set_block(session, repo_id, tmp_path, node, rename_to="engine")

    assert _edits(out, "test_s.py") == {
        1: ("from pkg.slugify import slugify", "from pkg.slugify import engine"),
        3: ('@patch("pkg.slugify.slugify")', '@patch("pkg.slugify.engine")'),
        5: ("    slugify(m)", "    engine(m)"),
        6: ("    pkg.slugify(m)", "    pkg.engine(m)"),
    }
    assert _edits(out, "docs/s.md") == {
        1: ("See pkg/slugify.py for `slugify`.", "See pkg/slugify.py for `engine`.")
    }


@pytest.mark.asyncio
async def test_rename_to_edits_never_cost_a_file_its_lines(
    session, repo_id, tmp_path, monkeypatch
):
    body = "export function pick(x) { return x }\n" + "".join(
        f"const value_{i:03} = pick({i}) // a fairly long trailing comment\n" for i in range(150)
    )
    files = {"web/a.ts": body, "web/u.ts": "import { pick } from './a'\npick(1)\n"}
    node = await _seed_js(session, repo_id, tmp_path, files)
    monkeypatch.setattr(_edit_sites, "effective_char_budget", lambda: 4000)
    collector = _collector(tmp_path)

    plain = await edit_set_block(session, repo_id, tmp_path, node)
    out = await edit_set_block(session, repo_id, tmp_path, node, collector, rename_to="choose")

    lines_only = {p: {k: v for k, v in f.items() if k != "edits"} for p, f in out["files"].items()}
    assert lines_only == plain["files"]
    assert out["complete"] == plain["complete"] and out.get("reasons") == plain.get("reasons")
    assert "edits" not in out["files"]["web/a.ts"]
    assert out["edits_omitted"] == ["web/a.ts"]
    assert _edits(out, "web/u.ts") == {
        1: ("import { pick } from './a'", "import { choose } from './a'"),
        2: ("pick(1)", "choose(1)"),
    }
    response: dict = {}
    collector.attach(response)
    assert response["_meta"]["omitted"]["refs"]


@pytest.mark.parametrize(
    ("def_path", "name", "new_name", "old", "new"),
    [
        ("web/Button.tsx", "Button", "Ok", "<Button f={f}>Go</Button>", "<Ok f={f}>Go</Ok>"),
        ("pkg/s/__init__.py", "s", "eng", 'p("pkg.s.s")', 'p("pkg.s.eng")'),
        ("slugify.py", "slugify", "eng", 'p("slugify.slugify")', 'p("slugify.eng")'),
        ("src/response.js", "response", "reply", "return response.json()", "return reply.json()"),
        ("src/count.ts", "count", "n", "x = total/count", "x = total/n"),
        ("scripts/deploy", "deploy", "ship", "deploy()", "ship()"),
        ("web/pick.ts", "pick", "go", "jest.mock('./pick'); pick(1)", "jest.mock('./pick'); go(1)"),
        ("Button.tsx", "Button", "Ok", "<Button>Go</Button>", "<Ok>Go</Ok>"),
        ("count.py", "count", "n", "x = total/count", "x = total/n"),
        ("pkg/name.py", "name", "new", "from pkg.name import name", "from pkg.name import new"),
        ("pkg/name.py", "name", "new", "from .name import name", "from .name import new"),
        ("p/nm.py", "nm", "n", "import p.nm; p.nm.nm()", "import p.nm; p.nm.n()"),
        # A Java class is its file: a dotted path names the class, not a module.
        ("com/foo/B.java", "B", "Ok", "import com.foo.B; foo.B.X", "import com.foo.Ok; foo.Ok.X"),
        ("views/index.py", "index", "home", "views.index.index", "views.index.home"),
    ],
)
def test_rename_edits_keep_only_the_definition_module_path(
    tmp_path, def_path, name, new_name, old, new
):
    site = {"path": "x", "line": 1, "kind": "reference", "source": old}
    node = GraphNode(node_id=f"{def_path}::{name}", name=name, file_path=def_path)

    out = _edit_sites._rename_edits(tmp_path, [site], node, new_name)

    assert out["x"] == [{"line": 1, "old": old, "new": new}]


@pytest.mark.asyncio
async def test_get_context_rename_to_takes_one_target_across_repos(monkeypatch):
    from repowise.server.mcp_server.tool_context import context as ctx_mod

    routed = ctx_mod.get_context
    passed = []

    async def one_repo(local, **kw):
        passed.append(kw["rename_to"])
        return {"targets": {}}

    async def run_grouped(routes, call):
        await call("b", ["y.py::bar"])
        return {"targets": {}}

    async def route_targets(targets):
        return targets

    monkeypatch.setattr(ctx_mod, "route_targets", route_targets)
    monkeypatch.setattr(ctx_mod, "needs_routing", lambda routes: True)
    monkeypatch.setattr(ctx_mod, "run_grouped", run_grouped)
    monkeypatch.setattr(ctx_mod, "get_context", one_repo)

    resp = await routed(["a:x.py::foo", "b:y.py::bar"], rename_to="baz")

    assert passed == [None]
    [entry] = resp["ignored_arguments"]
    assert entry["argument"] == "rename_to"


@pytest.mark.parametrize("target", ["A.java::A::m#1", "a.cs::Foo::m`1"])
def test_rename_target_reads_the_name_past_an_overload_or_generic_mark(target):
    from repowise.server.mcp_server.tool_context.context import _rename_target

    ignored: list = []

    assert _rename_target("m", [target], ignored) is None
    assert ignored[0]["reason"] == "it is the target's own name"


@pytest.mark.parametrize(
    ("name", "target", "reason"),
    [
        ("a.b", "x.py::foo", "it is not an identifier"),
        ("1x", "x.ts::foo", "it is not an identifier"),
        ("", "x.py::foo", "it is not an identifier"),
        ("class", "x.py::foo", "it is a Python keyword"),
        ("class", "parse_config", "it is a Python keyword"),
        ("class", "x.ts::foo", None),  # only Python keywords are checked
        ("ok?", "user.rb::valid?", None),
    ],
)
def test_rename_target_refuses_a_name_that_is_not_an_identifier(name, target, reason):
    from repowise.server.mcp_server.tool_context.context import _rename_target

    ignored: list = []

    if reason is None:
        assert _rename_target(name, [target], ignored) == name
        assert ignored == []
    else:
        assert _rename_target(name, [target], ignored) is None
        assert ignored[0]["reason"] == reason


def _write_outside(tmp_path, files: dict[str, str]) -> None:
    """Files no import edge reaches, in a git tree so the name search can see them."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")


@pytest.mark.asyncio
async def test_a_name_held_only_outside_the_scan_is_never_complete(session, repo_id, tmp_path):
    """A test registry and a YAML config name the function without importing
    it: neither is a candidate, so the set must not answer complete (#7526)."""
    node = await _seed(session, repo_id, tmp_path)
    _write_outside(
        tmp_path,
        {
            "tests/test_registry.py": (
                "# Every failure path must bill through ``backend_of``.\n"
                'SITES = {("catalog.py", "backend_of"): "bills the attempt"}\n'
            ),
            "config/jobs.yaml": "on_failure: pkg.catalog.backend_of\n",
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert (
        "an unscanned file names it: config/jobs.yaml, tests/test_registry.py" in out["reasons"]
    )


@pytest.mark.asyncio
async def test_a_member_named_only_in_config_is_never_complete(session, repo_id, tmp_path):
    """The member check reads its own language family; a YAML file naming the
    method is outside it and must still break completeness (#7526)."""
    node = await _seed_method(session, repo_id, tmp_path, "fetch_rows_total = 0\n")
    _write_outside(tmp_path, {"config/jobs.yaml": "handler: pkg.store.Store.fetch_rows\n"})

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "an unscanned file names it: config/jobs.yaml" in out["reasons"]


@pytest.mark.asyncio
async def test_an_unscanned_same_name_definition_and_doc_stay_complete(
    session, repo_id, tmp_path
):
    """Another file defining its own ``backend_of`` is not a use of this one,
    and a document naming it is the wider doc kind, not a code site."""
    node = await _seed(session, repo_id, tmp_path)
    _write_outside(
        tmp_path,
        {
            "other/catalog.py": "def backend_of(name):\n    return name.upper()\n",
            "docs/guide.md": "Call `backend_of` to resolve a backend.\n",
            "CHANGELOG.md": "* Added backend_of\n",
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_an_unscanned_vendored_or_generated_file_stays_complete(session, repo_id, tmp_path):
    """A lockfile or a vendored copy naming the function is not edited by hand,
    so it holds no site to change and leaves the set complete."""
    node = await _seed(session, repo_id, tmp_path)
    _write_outside(
        tmp_path,
        {
            "package-lock.json": '{"name": "backend_of"}\n',
            "vendor/lib/catalog.py": "x = backend_of\n",
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_an_unscanned_longer_word_stays_complete(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path)
    _write_outside(tmp_path, {"config/jobs.yaml": "on_failure: pkg.catalog.backend_of_all\n"})

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is True, out.get("reasons")


@pytest.mark.asyncio
async def test_a_member_named_by_a_same_name_definer_is_never_complete(session, repo_id, tmp_path):
    """A same-family file defining its own ``fetch_rows`` may still call the
    target's through an untyped receiver, so the member check reports it:
    the same-name carve-out is for symbols that are not members."""
    node = await _seed_method(session, repo_id, tmp_path, "fetch_rows_total = 0\n")
    _write_outside(
        tmp_path,
        {
            "other/cache.py": (
                "class Cache:\n"
                "    def fetch_rows(self):\n"
                "        return []\n"
                "\n"
                "def load(store):\n"
                "    return store.fetch_rows()\n"
            ),
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "member: an unscanned file names it: other/cache.py" in out["reasons"]


@pytest.mark.asyncio
async def test_a_keyword_argument_line_is_not_a_definition(session, repo_id, tmp_path):
    """``backend_of=backend_of`` inside a multi-line call is a use passed as a
    keyword argument, not the file defining its own ``backend_of``."""
    node = await _seed(session, repo_id, tmp_path)
    _write_outside(
        tmp_path,
        {
            "app/wiring.py": (
                "def wire(backend_of):\n"
                "    return build(\n"
                "        backend_of=backend_of,\n"
                "    )\n"
            ),
            "app/wiring_last.py": (
                "def wire(backend_of):\n"
                "    return build(\n"
                "        backend_of=backend_of\n"
                "    )\n"
            ),
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "an unscanned file names it: app/wiring.py, app/wiring_last.py" in out["reasons"]


@pytest.mark.asyncio
async def test_a_braceless_else_call_is_not_a_definition(session, repo_id, tmp_path):
    """``else backend_of(x);`` and ``export default backend_of(x);`` call the
    function; the keyword in front is not a return type."""
    node = await _seed(session, repo_id, tmp_path)
    _write_outside(
        tmp_path,
        {
            "web/route.js": "if (ready) go();\nelse backend_of(x);\n",
            "web/entry.js": "export default backend_of(cfg);\n",
        },
    )

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert "an unscanned file names it: web/entry.js, web/route.js" in out["reasons"]


@pytest.mark.asyncio
async def test_the_unscanned_check_reads_a_bounded_number_of_files(
    session, repo_id, tmp_path, monkeypatch
):
    """A common member name held as a substring by many files must not make
    the check read every one; the unread rest break completeness instead."""
    node = await _seed_method(session, repo_id, tmp_path, "fetch_rows_total = 0\n")
    _write_outside(
        tmp_path,
        {f"bulk/f{i:03d}.json": '{"fetch_rows_total": 0}\n' for i in range(150)},
    )
    bulk_reads: list[str] = []
    read_lines = _edit_sites._read_lines

    def counting(root, rel):
        if rel.startswith("bulk/"):
            bulk_reads.append(rel)
        return read_lines(root, rel)

    monkeypatch.setattr(_edit_sites, "_read_lines", counting)

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert out["complete"] is False
    assert any("more unscanned files hold the name" in r for r in out["reasons"])
    assert len(bulk_reads) <= 100


@pytest.mark.asyncio
async def test_a_site_only_a_guess_joins_leaves_the_set_incomplete(session, repo_id, tmp_path):
    node = await _seed(session, repo_id, tmp_path)
    edge = await session.get(GraphEdge, "ref_edge_2")
    edge.confidence, edge.resolution_origin = 0.75, "receiver_typed_global"
    await session.flush()

    out = await reference_edit_set(session, repo_id, tmp_path, node)

    assert (_USER, 9, "call") in _sites(out)
    assert out["complete"] is False
    assert out["reasons"] == [f"a call {GUESS_PHRASE}"]

    edge.confidence, edge.resolution_origin = 0.5, "global_unique"
    await session.flush()
    out = await reference_edit_set(session, repo_id, tmp_path, node)
    assert out["reasons"] == ["low-confidence call edges", f"a call {GUESS_PHRASE}"]
