"""Call resolution follows Python/JS ``from x import *`` wildcard re-exports.

A package ``__init__.py`` that re-exports a subpackage with ``from .leaf import
*`` is a barrel: a name defined in ``leaf`` becomes importable straight from the
package. ``build_import_name_maps`` skips the ``*`` (it is not a binding), so the
barrel-origin chain used by call resolution has to learn the forwarded names
from the star import itself. Without that, a call to a barrel-re-exported symbol
dead-ends at the ``__init__`` (where the name is only re-exported, not defined)
and no ``calls`` edge is produced -- unless the global-unique tier happens to
rescue it. These tests pin the followed edge, including the shadowed case where
the global tier cannot help.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder


def _build_calls(tmp_path: Path, files: dict[str, str]):
    """Write files, build the graph, return the resolved ``calls`` edge set."""
    for name, src in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    trav = FileTraverser(tmp_path)
    parser = ASTParser()
    gb = GraphBuilder(repo_path=tmp_path)
    for fi in trav.traverse():
        data = Path(fi.abs_path).read_bytes()
        gb.add_file(parser.parse_file(fi, data))
    graph = gb.build()
    return {
        (src, dst)
        for src, dst, d in graph.edges(data=True)
        if d.get("edge_type") == "calls"
    }


def test_call_through_star_import_barrel_resolves(tmp_path: Path) -> None:
    """Top-level import of a barrel-re-exported name. A same-named method
    elsewhere blocks the global-unique tier, so the edge exists only if the
    ``from .leaf import *`` re-export is followed to the leaf."""
    files = {
        "pkg/leaf.py": "def helper(x):\n    return x\n",
        "pkg/__init__.py": "from pkg.leaf import *\n",
        # shadow: a second `helper` makes the name globally non-unique
        "other.py": "class Thing:\n    def helper(self, x):\n        return x\n",
        "caller.py": "from pkg import helper\n\n\ndef run():\n    return helper(1)\n",
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.py::run", "pkg/leaf.py::helper") in edges, edges
    assert ("caller.py::run", "other.py::Thing::helper") not in edges, edges


def test_namespace_member_resolves_through_a_barrel(tmp_path: Path) -> None:
    """``import * as ns`` binds the barrel, which declares nothing itself.

    The member lookup can only ever miss there, so the re-export map has to be
    chased for the member name too.
    """
    files = {
        "leaf.ts": "export function helper(x: number) {\n  return x;\n}\n",
        "barrel.ts": 'export * from "./leaf.js";\n',
        # a second `helper` defeats the global-unique tier
        "other.ts": "export class Thing {\n  helper(x: number) {\n    return x;\n  }\n}\n",
        "caller.ts": (
            'import * as ns from "./barrel.js";\n\nexport function run() {\n  return ns.helper(1);\n}\n'
        ),
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.ts::run", "leaf.ts::helper") in edges, edges
    assert ("caller.ts::run", "other.ts::Thing::helper") not in edges, edges


def test_namespace_member_resolves_through_a_barrel_over_a_barrel(tmp_path: Path) -> None:
    """Each hop forwards only what its source declares, so a chain of
    re-exporting files breaks at its first link unless what a source itself
    re-exports is forwarded too."""
    files = {
        "leaf.ts": "export function helper(x: number) {\n  return x;\n}\n",
        "inner.ts": 'export * from "./leaf.js";\n',
        "outer.ts": 'export * from "./inner.js";\n',
        "other.ts": "export class Thing {\n  helper(x: number) {\n    return x;\n  }\n}\n",
        "caller.ts": (
            'import * as ns from "./outer.js";\n\nexport function run() {\n  return ns.helper(1);\n}\n'
        ),
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.ts::run", "leaf.ts::helper") in edges, edges
    assert ("caller.ts::run", "other.ts::Thing::helper") not in edges, edges


def test_a_nested_namespace_reexport_is_not_flattened(tmp_path: Path) -> None:
    """``export * as coerce from "./coerce.js"`` puts coerce's names under
    ``coerce``, not at top level, so a bare ``ns.string()`` must take the
    top-level declaration and never the nested one."""
    files = {
        "coerce.ts": "export function string(x: unknown) {\n  return String(x);\n}\n",
        "schemas.ts": "export function string(y: number) {\n  return y;\n}\n",
        "external.ts": (
            'export * as coerce from "./coerce.js";\nexport * from "./schemas.js";\n'
        ),
        "caller.ts": (
            'import * as z from "./external.js";\n\nexport function run() {\n  return z.string(1);\n}\n'
        ),
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.ts::run", "coerce.ts::string") not in edges, edges
    assert ("caller.ts::run", "schemas.ts::string") in edges, edges


def test_namespace_member_through_a_renaming_reexport_takes_the_renamed_symbol(
    tmp_path: Path,
) -> None:
    """``export { foo as bar }`` must bind ``foo``, not a same-named stranger.

    The re-export map records only the declaring file, so the name written at
    the call site is not the name that file declares.
    """
    files = {
        "leaf.ts": (
            "export function foo(x: number) {\n  return x;\n}\n"
            "export function bar(y: string) {\n  return y;\n}\n"
        ),
        "mid.ts": 'export { foo as bar } from "./leaf.js";\n',
        "caller.ts": (
            'import * as ns from "./mid.js";\n\nexport function run() {\n  return ns.bar(1);\n}\n'
        ),
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.ts::run", "leaf.ts::bar") not in edges, edges
    assert ("caller.ts::run", "leaf.ts::foo") in edges, edges


def test_namespace_member_refuses_a_rename_forwarded_across_a_wildcard(
    tmp_path: Path,
) -> None:
    """A wildcard hop hands on the renamed spelling and no binding to undo it
    with, so the name is refused rather than bound to whatever the declaring
    file happens to call ``bar``."""
    files = {
        "leaf.ts": (
            "export function foo(x: number) {\n  return x;\n}\n"
            "export function bar(y: string) {\n  return y;\n}\n"
        ),
        "mid1.ts": 'export { foo as bar } from "./leaf.js";\n',
        "mid2.ts": 'export * from "./mid1.js";\n',
        "caller.ts": (
            'import * as ns from "./mid2.js";\n\nexport function run() {\n  return ns.bar(1);\n}\n'
        ),
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.ts::run", "leaf.ts::bar") not in edges, edges


def test_star_barrel_edge_survives_global_name_shadow(tmp_path: Path) -> None:
    """A same-named method elsewhere makes the name globally non-unique, so the
    Tier-3 fallback cannot resolve the call: only following the star re-export
    produces the edge. This is the persist.py:884 condition."""
    files = {
        "pkg/leaf.py": "def helper(x):\n    return x\n",
        "pkg/__init__.py": "from pkg.leaf import *\n",
        # a second `helper` (a method) defeats the global-unique tier
        "other.py": "class Thing:\n    def helper(self, x):\n        return x\n",
        "caller.py": (
            "def run():\n"
            "    from pkg import helper\n"  # lazy import, as in persist.py
            "    return helper(1)\n"
        ),
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.py::run", "pkg/leaf.py::helper") in edges, edges
    # and it did NOT mis-resolve to the shadowing method
    assert ("caller.py::run", "other.py::Thing::helper") not in edges, edges


def test_namespace_member_resolves_through_a_local_export_alias(tmp_path: Path) -> None:
    """``export { stringType as string }`` publishes a symbol under a new name.

    The clause carries no ``from``, so it is not an import and the barrel map
    never sees it; the file's symbol table keeps ``stringType`` while every
    lookup through the namespace asks for ``string``. A second ``string``
    elsewhere defeats the global-unique tier, so the edge exists only if the
    published name is read.
    """
    files = {
        "leaf.ts": (
            "function stringType(x: number) {\n  return x;\n}\n\n"
            "export { stringType as string };\n"
        ),
        "barrel.ts": 'export * from "./leaf.js";\n',
        "other.ts": "export class Thing {\n  string(x: number) {\n    return x;\n  }\n}\n",
        "caller.ts": (
            'import * as ns from "./barrel.js";\n\n'
            "export function run() {\n  return ns.string(1);\n}\n"
        ),
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.ts::run", "leaf.ts::stringType") in edges, edges
    assert ("caller.ts::run", "other.ts::Thing::string") not in edges, edges


def test_default_export_alias_beats_a_same_named_stranger(tmp_path: Path) -> None:
    """``export { _set as default }`` against a default import of that module.

    The importer's local name is its own choice, so the only link between the
    call and the declaration is the alias. Without it the call falls to a
    weaker tier and binds a same-named symbol in an unrelated file.
    """
    files = {
        "set.ts": "function _set(x: number) {\n  return x;\n}\n\nexport { _set as default };\n",
        "stranger.ts": "export function set(x: number) {\n  return x;\n}\n",
        "caller.ts": (
            'import set from "./set.js";\n\nexport function run() {\n  return set(1);\n}\n'
        ),
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.ts::run", "set.ts::_set") in edges, edges
    assert ("caller.ts::run", "stranger.ts::set") not in edges, edges


def test_a_commented_out_export_alias_publishes_nothing(tmp_path: Path) -> None:
    """A clause inside a comment names no published symbol.

    The alias map decides which local symbol a module's public name reaches, so
    reading one out of a comment does not mislabel a symbol -- it mints a call
    edge to a local the module never exported.
    """
    files = {
        "leaf.ts": (
            "function real(x: number) {\n  return x;\n}\n\n"
            "// export { real as helper };\n"
            "/* export { real as helper }; */\n"
        ),
        "barrel.ts": 'export * from "./leaf.js";\n',
        "caller.ts": (
            'import * as ns from "./barrel.js";\n\n'
            "export function run() {\n  return ns.helper(1);\n}\n"
        ),
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.ts::run", "leaf.ts::real") not in edges, edges


def test_a_star_reexport_does_not_forward_the_default_export(tmp_path: Path) -> None:
    """``export * from`` re-exports every name but ``default``, so a default
    import of the barrel never binds the leaf's default declaration."""
    files = {
        "leaf.ts": "export default function helper(x: number) {\n  return x;\n}\n",
        "barrel.ts": 'export * from "./leaf.js";\n',
        "caller.ts": 'import h from "./barrel.js";\n\nexport function run() {\n  return h(1);\n}\n',
    }
    edges = _build_calls(tmp_path, files)
    assert ("caller.ts::run", "leaf.ts::helper") not in edges, edges


def _declares_x(tag: str) -> str:
    return f"export function x() {{ return '{tag}'; }}\n"


_CLAUSE = 'export { x } from "./real.js";\n'
_STAR = 'export * from "./header.js";\n'
_USE = 'import { x } from "./index.js";\nexport function run() { return x(); }\n'
_OWN_ALIAS = "function loc() {}\nexport { loc as x };\n"


@pytest.mark.parametrize(
    ("files", "target"),
    [
        pytest.param({"index.ts": _CLAUSE + _STAR}, "real.ts::x", id="clause-then-star"),
        pytest.param(
            {"index.ts": _CLAUSE + 'export * from "./mid.js";\n', "mid.ts": _STAR},
            "real.ts::x",
            id="clause-beside-a-star-over-a-star",
        ),
        pytest.param(
            {  # zreal.ts is a barrel whose origins are built after index.ts's.
                "index.ts": _STAR + 'export { x } from "./zreal.js";\n',
                "zreal.ts": 'export * from "./deep.js";\n',
                "deep.ts": _declares_x("deep"),
            },
            "deep.ts::x",
            id="star-then-clause-to-a-barrel",
        ),
        pytest.param(
            {"index.ts": _CLAUSE + _STAR + 'import { x } from "./other.js";\n'},
            "real.ts::x",
            id="clause-beside-an-own-import-of-the-name",
        ),
        pytest.param(
            {  # real.ts exports header's x as x, beside an own-use x and a star that gives one.
                "index.ts": _CLAUSE + _STAR,
                "real.ts": 'import { x as h } from "./header.js";\nimport { x } from "./other.js";\n'
                'export { h as x };\nexport * from "./other.js";\n',
            },
            "header.ts::x",
            id="clause-the-origins-cannot-follow",
        ),
        pytest.param(
            {  # As above, with a local x in place of the import.
                "index.ts": _CLAUSE + _STAR,
                "real.ts": 'import { x as h } from "./header.js";\nfunction x() {}\nexport { h as x };\n',
            },
            "header.ts::x",
            id="clause-to-a-local-name-its-file-exports-as-another",
        ),
        pytest.param(
            {"index.ts": _CLAUSE + _STAR, "real.ts": _OWN_ALIAS},
            "real.ts::loc",
            id="clause-to-a-local-alias",
        ),
        pytest.param(
            {"index.ts": _OWN_ALIAS + _STAR}, "index.ts::loc", id="own-alias-beside-a-star"
        ),
        pytest.param(
            {"index.ts": _OWN_ALIAS + 'export * from "./mid.js";\n', "mid.ts": _CLAUSE + _STAR},
            "index.ts::loc",
            id="own-alias-beside-a-star-over-a-barrel-with-a-clause",
        ),
        pytest.param(
            {"index.ts": 'import { x as h } from "./header.js";\nexport { h as x };\n' + _STAR},
            "header.ts::x",
            id="alias-of-an-import-beside-a-star",
        ),
        pytest.param(
            {  # A type-only star exports no value.
                "index.ts": 'export { x } from "./mid.js";\n' + _STAR,
                "mid.ts": 'export type * from "./real.js";\nexport * from "./other.js";\n',
            },
            "other.ts::x",
            id="clause-over-a-type-only-star",
        ),
        pytest.param(
            {"index.ts": 'export type { x } from "./real.js";\n' + _STAR},
            "header.ts::x",
            id="type-only-clause",
        ),
        pytest.param(
            {  # The default of real.ts is header's x.
                "index.ts": 'export { default as x } from "./real.js";\n' + _STAR,
                "real.ts": 'export { x as default } from "./header.js";\n' + _declares_x("real"),
            },
            "header.ts::x",
            id="default-clause",
        ),
        pytest.param(
            {  # Python binds the name again at each statement, so the later star wins.
                "pkg/__init__.py": "from pkg.real import x\nfrom pkg.header import *\n",
                "pkg/real.py": "def x(): return 1\n",
                "pkg/header.py": "def x(): return 2\n",
                "use.py": "from pkg import x\n\n\ndef run(): return x()\n",
            },
            "pkg/header.py::x",
            id="python-named-import-then-star",
        ),
    ],
)
def test_a_name_a_barrel_exports_by_a_clause_beats_its_star(
    tmp_path: Path, files: dict[str, str], target: str
) -> None:
    """As in ES, ``export { x } from`` wins over the ``x`` of an ``export *`` of the
    same barrel, in any order; three files declare ``x``, so no global tier answers."""
    base = {f"{tag}.ts": _declares_x(tag) for tag in ("real", "header", "other")}
    edges = _build_calls(tmp_path, {**base, "use.ts": _USE, **files})
    assert {dst for src, dst in edges if src.endswith("::run")} == {target}, edges


@pytest.mark.parametrize(
    ("files", "use", "wrong"),
    [
        pytest.param(
            {
                "index.ts": 'export { x } from "./mid.js";\n' + _STAR,
                "mid.ts": 'export { y as x } from "./real.js";\n',
            },
            _USE,
            "real.ts::x",
            id="renamed-below-the-clause",
        ),
        pytest.param(
            {
                "index.ts": 'export { y as x } from "./mid.js";\n' + _STAR,
                "mid.ts": 'export { x as y } from "./real.js";\n',
            },
            'import * as ns from "./index.js";\nexport function run() { return ns.x(); }\n',
            "real.ts::y",
            id="renamed-and-back-through-a-namespace",
        ),
    ],
)
def test_a_clause_renamed_on_the_way_does_not_call_a_namesake(
    tmp_path: Path, files: dict[str, str], use: str, wrong: str
) -> None:
    """The origin map holds a file, not the name the symbol has there."""
    base = {f"{tag}.ts": _declares_x(tag) for tag in ("real", "header", "other")}
    base["real.ts"] += "export function y() {}\n"
    edges = _build_calls(tmp_path, {**base, **files, "use.ts": use})
    assert ("use.ts::run", wrong) not in edges, edges


_CURRIED = 'import { curry } from "lodash/fp";\nexport const map = curry((x: number) => x);\n'


def test_a_constant_runs_by_its_name_through_a_reexported_namespace(tmp_path: Path) -> None:
    """Nobody can look into what ``curry`` made, so the constant itself is what is called."""
    calls = {
        "named": ('import { util } from "./star";', "util.map(1)"),
        "renamed": ('import { util as u } from "./clause";', "u.map(1)"),
        "chained": ('import { util } from "./outer";', "util.map(1)"),
        "deep": ('import * as outer from "./outer";', "outer.util.map(1)"),
    }
    files = {
        "util.ts": _CURRIED,
        "other.ts": _CURRIED,
        "star.ts": 'export * as util from "./util";\n',
        "clause.ts": 'import * as core from "./util";\nexport { core as util };\n',
        "outer.ts": 'export * from "./star";\n',
    }
    for name, (binding, call) in calls.items():
        files[f"{name}.ts"] = (
            f"{binding}\nexport function run_{name}() {{ return {call}; }}\n"
        )
    assert _build_calls(tmp_path, files) == {
        (f"{name}.ts::run_{name}", "util.ts::map") for name in calls
    }


@pytest.mark.parametrize(
    ("barrel", "use"),
    [
        ('export * as util from "./util";', "export function run(util: any) { util.map(1); }"),
        ('export * as util from "./util";', "export function run() { util.absent(1); }"),
        (
            'import * as a from "./util";\nimport * as b from "./other";\n'
            "export const util: typeof a = b;",
            "export function run() { util.map(1); }",
        ),
        (
            'import * as a from "./util";\nimport * as b from "./other";\n'
            "exports.util = a;\nexports.util = b;",
            "export function run() { util.map(1); }",
        ),
        ('export * from "./hides";', "export function run() { util.map(1); }"),
        ('export * from "./retyped";', "export function run() { util.map(1); }"),
        ('export { util } from "./barrel";', "export function run() { util.map(1); }"),
    ],
    ids=["parameter", "not-exported", "typed-as-another-module", "assigned-twice", "hidden", "hidden-and-typed", "cycle"],
)
def test_a_constant_is_not_guessed_through_a_namespace(
    tmp_path: Path, barrel: str, use: str
) -> None:
    files = {
        "util.ts": _CURRIED,
        "other.ts": _CURRIED,
        "star.ts": 'export * as util from "./util";\n',
        "hides.ts": 'import { make } from "x";\nexport * from "./star";\nexport const util = make();\n',
        "retyped.ts": (
            'import * as a from "./util";\nimport * as b from "./other";\n'
            'export * from "./star";\nexport const util: typeof a = b;\n'
        ),
        "barrel.ts": barrel,
        "caller.ts": f'import {{ util }} from "./barrel";\n{use}\n',
    }
    assert not _build_calls(tmp_path, files)


def test_a_declaration_hides_the_star_behind_it(tmp_path: Path) -> None:
    """What the nearer module calls ``obj`` is unknown, which does not bring back the other."""
    files = {
        "far.ts": "export const obj = { go() {} };\n",
        "near.ts": 'import { make } from "x";\nexport * from "./far";\nexport const obj = make();\n',
        "index.ts": 'export * from "./near";\n',
        "caller.ts": 'import { obj } from "./index";\nexport function run() { obj.go(); }\n',
    }
    assert not _build_calls(tmp_path, files)
