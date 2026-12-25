"""What a change did to the code's shape: files, dependencies, links and public API."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.changes import structure as st
from repowise.core.changes.evidence import EvidenceInputs, _structure, item_line, line_text


def _git(root: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Ann",
        "GIT_AUTHOR_EMAIL": "ann@example.com",
        "GIT_COMMITTER_NAME": "Ann",
        "GIT_COMMITTER_EMAIL": "ann@example.com",
    }
    return subprocess.run(
        ["git", *args], cwd=root, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_PYPROJECT = '[project]\nname = "demo"\nversion = "1"\ndependencies = [{deps}]\n'


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "commit.gpgsign", "false")
    _write(
        root,
        {
            "pyproject.toml": _PYPROJECT.format(deps='"requests>=2"'),
            "src/lib/api.py": (
                "def public(a):\n    return a\n\n\n"
                "def gone():\n    return 1\n\n\n"
                "def _private():\n    return 2\n"
            ),
            "src/lib/old_name.py": "def moved_file():\n    return 3\n",
            "src/lib/util.py": "def shared():\n    return 5\n\n\ndef stays():\n    return 6\n",
            "tests/test_api.py": "def helper():\n    return 4\n",
            "examples/demo/requirements.txt": "flask\n",
        },
    )
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "chore: seed")
    _write(
        root,
        {
            "pyproject.toml": _PYPROJECT.format(deps='"requests>=2", "httpx"'),
            "src/lib/api.py": (
                "def public(a, b):\n    return a + b\n\n\ndef shared():\n    return 5\n"
            ),
            "src/lib/util.py": "def stays():\n    return 6\n",
            "examples/demo/requirements.txt": "flask\ndjango\n",
            "src/web/new.py": "from src.lib.api import public\n",
            "tests/test_api.py": "X = 1\n",
        },
    )
    _git(root, "mv", "src/lib/old_name.py", "src/lib/new_name.py")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "feat: reshape")
    return root, _git(root, "rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_without_an_index_files_and_dependencies_are_read_from_git(repo):
    from repowise.core.changes.collect import evidence_for_revspec

    root, head = repo
    item = (await evidence_for_revspec(None, "", root, head)).item("structure")
    files = {(r["status"], r["path"], r.get("from")) for r in item.details if r["kind"] == "file"}
    assert files == {
        ("added", "src/web/new.py", None),
        ("renamed", "src/lib/new_name.py", "src/lib/old_name.py"),
    }
    deps = [r for r in item.details if r["kind"] == "dependency"]
    assert [(r["change"], r["name"], r["ecosystem"]) for r in deps] == [("added", "httpx", "pypi")]
    # An example's manifest declares nothing the product depends on.
    assert item.value["manifests"] == ["pyproject.toml"]
    # The index facts say why they are missing rather than reading as none.
    assert item.value["links"] is None and item.value["api"] is None
    notes = {r["fact"]: r["reason"] for r in item.details if r["kind"] == "note"}
    assert notes["api"] == notes["links"] == "the repository has no index"


@pytest.mark.asyncio
async def test_public_api_changes_count_only_in_production_code(tmp_path, repo):
    from repowise.core.changes.collect import evidence_for_revspec
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import get_session

    root, head = repo
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo_row = await upsert_repository(session, name="repo", local_path=str(root))
            evidence = await evidence_for_revspec(session, repo_row.id, root, head)
    finally:
        await engine.dispose()
    item = evidence.item("structure")
    api = {
        (r["symbol"], r["change"], r["certainty"], r["reason"])
        for r in item.details
        if r["kind"] == "api"
    }
    # The private function and the test helper are gone too, but neither is API.
    # `shared` moved to another of the change's files: the code lives on, only
    # an import of its old path breaks, so the row stays and reads uncertain.
    assert api == {
        ("public", "signature", "measured", "added the required `b`"),
        ("gone", "removed", "measured", None),
        ("shared", "removed", "uncertain", "moved to src/lib/api.py"),
    }
    assert item.status == "attention" and item.value["api"] == 3
    # The contract lane now compares signatures for the checklist too.
    assert evidence.item("contracts").value["breaking_symbols"] == 0


def test_the_line_counts_every_fact_and_reads_plainly():
    facts = st.StructureFacts(
        files=[
            {"kind": "file", "status": "added", "path": "a.py"},
            {"kind": "file", "status": "removed", "path": "b.py"},
        ],
        dependencies=[{"kind": "dependency", "change": "added", "name": "httpx"}],
        links=[{"kind": "link", "from": "a.py", "to": "c.py"}],
        api=[],
    )
    item = _structure(EvidenceInputs(structure=facts)).to_dict()
    line = item_line(item)
    assert line["params"]["files"] == 2 and line["params"]["deps"] == 1
    assert line_text(line) == (
        "Files: 1 added, 1 removed; 1 new dependency; 1 new link between components"
    )
    assert item["status"] == "ok"


def test_a_fact_that_could_not_be_read_says_nothing_in_the_line():
    facts = st.StructureFacts(dependencies=None, dependencies_reason="could not be read")
    item = _structure(EvidenceInputs(structure=facts)).to_dict()
    assert line_text(item_line(item)) == "No file added, removed or renamed"
    assert {"kind": "note", "fact": "dependencies", "reason": "could not be read"} in item[
        "details"
    ]


@pytest.mark.asyncio
async def test_links_cross_components_through_added_files_only(monkeypatch):
    edges = [
        ("web/new.py", "lib/api.py"),  # added file imports another component
        ("web/old.py", "web/new.py"),  # same component
        ("lib/untouched.py", "web/new.py"),  # importer outside the change: a later wiring
        ("lib/edited.py", "web/new.py"),  # importer edited in the change
        ("web/new.py", "external:react"),  # an outside package: no component link
    ]

    async def _edges(session, repo_id, paths):
        return edges

    async def _owner(session, repo_id, root, paths):
        return {p: p.split("/")[0] for p in paths}

    monkeypatch.setattr(st, "_component_of", _owner)
    monkeypatch.setattr("repowise.core.persistence.crud.get_import_edges_touching", _edges)
    rows = await st.link_rows(None, "r", Path("."), ["web/new.py"], ["web/new.py", "lib/edited.py"])
    assert [(r["from"], r["to"]) for r in rows] == [
        ("lib/edited.py", "web/new.py"),
        ("web/new.py", "lib/api.py"),
    ]
    assert rows[0]["from_component"] == "lib" and rows[0]["to_component"] == "web"


def test_a_list_cut_short_says_so():
    files = [
        {"kind": "file", "status": "added", "path": f"f{i}.py"} for i in range(st.MAX_ROWS + 3)
    ]
    facts = st.StructureFacts(
        files=files, dependencies=[], links=[], api=None, api_reason="too many"
    )
    item = _structure(EvidenceInputs(structure=facts)).to_dict()
    assert item["value"]["files"]["added"] == st.MAX_ROWS + 3
    assert sum(r["kind"] == "file" for r in item["details"]) == st.MAX_ROWS
    notes = [(r["fact"], r["reason"]) for r in item["details"] if r["kind"] == "note"]
    assert notes == [
        ("api", "too many"),
        ("files", f"listing the first {st.MAX_ROWS} of {st.MAX_ROWS + 3}"),
    ]


def _pf(path: str, *symbols: tuple[str, str]):
    def sym(sid: str, kind: str):
        name = sid.rsplit("::", 1)[-1]
        parent = sid.split("::")[-2] if sid.count("::") > 1 else None
        return SimpleNamespace(
            id=sid,
            name=name,
            kind=kind,
            visibility="public",
            parent_name=parent,
            signature=f"def {name}()",
            start_line=1,
            end_line=2,
        )

    return SimpleNamespace(
        file_info=SimpleNamespace(path=path), symbols=[sym(f"{path}::{s}", k) for s, k in symbols]
    )


def test_a_move_pairs_on_the_qualified_name_not_the_bare_one():
    base = [
        _pf("a.py", ("Client", "class"), ("Client::connect", "method"), ("helper", "function")),
        _pf("b.py", ("Server", "class"), ("Server::connect", "method")),
    ]
    head = [
        _pf("a.py", ("Client", "class")),
        _pf("b.py", ("Server", "class"), ("Server::connect", "method")),
        _pf("c.py", ("helper", "function")),
    ]
    inputs = st.ApiInputs({"links": []}, base, head, st.public_ids(base), ("a.py", "b.py", "c.py"))
    rows = st.api_rows(st.api_impact(inputs), inputs)
    # `Server::connect` surviving does not hide `Client::connect`; `helper`
    # moved to c.py, so only its old import path breaks.
    assert [(r["symbol_id"], r["change"], r["certainty"], r["reason"]) for r in rows] == [
        ("a.py::Client::connect", "removed", "measured", None),
        ("a.py::helper", "removed", "uncertain", "moved to c.py"),
    ]


def test_a_dependency_another_manifest_already_declares_is_still_new_where_added():
    base = {"a/requirements.txt": b"requests\n", "b/requirements.txt": b"flask\n"}
    head = {"a/requirements.txt": b"requests\n", "b/requirements.txt": b"flask\nrequests\n"}

    class _Source:
        def read(self, sha, paths):
            side = base if sha == "base" else head
            return {p: side[p] for p in paths if p in side}

    entries = [SimpleNamespace(base_path=p, head_path=p, path=p) for p in sorted(base)]
    rows = st.dependency_rows(_Source(), "base", "head", entries)
    assert [(r["change"], r["name"], r["manifest"]) for r in rows] == [
        ("added", "requests", "b/requirements.txt")
    ]


class _Sides:
    """A revision source over two dicts of manifest bytes, ``base`` and ``head``."""

    def __init__(self, base: dict[str, bytes], head: dict[str, bytes]):
        self.sides = {"base": base, "head": head}

    def read(self, sha, paths):
        side = self.sides[sha]
        return {p: side[p] for p in paths if p in side}


def _entry(path: str, status: str = "modified"):
    return SimpleNamespace(base_path=path, head_path=path, path=path, status=status)


_ROOT_BEFORE = """[project]
name = "app"
version = "1"
dependencies = ["tree-sitter-language-pack>=1.14,<2"]

[project.optional-dependencies]
mcp = ["mcp>=1"]

[tool.uv.workspace]
members = ["packages/core"]
"""

_ROOT_AFTER = """[project]
name = "app"
version = "1"
dependencies = [
    "tree-sitter-language-pack>=1.14,<=1.29.0",
    "app-grammars==0.1.0; (sys_platform == 'linux' and (platform_machine == 'x86_64' or platform_machine == 'aarch64')) or (sys_platform == 'win32' and platform_machine == 'AMD64')",
]

[project.optional-dependencies]
all = ["app[mcp]"]
mcp = ["mcp>=1"]

[tool.uv.workspace]
members = ["packages/core", "packages/grammars"]

[tool.uv.sources]
app-grammars = { workspace = true }
"""


def test_a_dependency_on_the_repositorys_own_new_package_is_a_dependency_added():
    # The shape of a change that ships a new workspace package and makes the
    # root depend on it, behind platform markers, in one go: the package's own
    # manifest sits in the change too, which is what made it vanish before.
    grammars = b'[project]\nname = "app-grammars"\nversion = "0.1.0"\ndependencies = []\n'
    sides = _Sides(
        {"pyproject.toml": _ROOT_BEFORE.encode()},
        {"pyproject.toml": _ROOT_AFTER.encode(), "packages/grammars/pyproject.toml": grammars},
    )
    entries = [_entry("pyproject.toml"), _entry("packages/grammars/pyproject.toml", "added")]
    rows = st.dependency_rows(sides, "base", "head", entries)
    # The version bound change is not counted, and the extra the root gained
    # (``app[mcp]``) names the package itself, so it is no dependency.
    assert [(r["change"], r["name"], r["manifest"]) for r in rows] == [
        ("added", "app-grammars", "pyproject.toml")
    ]
    # Read without the package's manifest, the same dependency is the same row.
    alone = st.dependency_rows(sides, "base", "head", entries[:1])
    assert [(r["change"], r["name"]) for r in alone] == [("added", "app-grammars")]


def test_a_sibling_package_counts_the_same_whichever_manifests_the_change_touched():
    root = b'{"name": "root", "private": true, "workspaces": ["packages/*"]}'
    core = b'{"name": "@org/core", "version": "1.0.0"}'
    before = b'{"name": "@org/web", "dependencies": {"react": "^18"}}'
    after = (
        b'{"name": "@org/web", "dependencies": {"react": "^18", "@org/core": "^1.0.0",'
        b' "@org/ui": "workspace:*"}}'
    )
    web = "packages/web/package.json"
    sides = _Sides(
        {"package.json": root, "packages/core/package.json": core, web: before},
        {"package.json": root, "packages/core/package.json": core, web: after},
    )
    every = [_entry("package.json"), _entry("packages/core/package.json"), _entry(web)]
    for entries in (every, every[2:]):
        rows = st.dependency_rows(sides, "base", "head", entries)
        # A ``workspace:`` dependency is the repo's own code by construction: never read.
        assert [(r["change"], r["name"]) for r in rows] == [("added", "@org/core")]


def test_only_a_manifest_naming_itself_is_dropped_by_its_ecosystems_rules():
    assert st._names_itself("pypi", "App_Grammars", "app-grammars")
    # npm names are not PyPI names: ``foo.bar`` depending on ``foo-bar`` is a dependency.
    assert not st._names_itself("npm", "foo-bar", "foo.bar")
    assert st._names_itself("npm", "foo.bar", "foo.bar")
    assert not st._names_itself("cargo", "serde", None)


def test_more_manifests_than_are_read_leave_the_dependencies_unknown():
    paths = [f"svc{i}/requirements.txt" for i in range(st.MAX_MANIFESTS + 1)]
    sides = _Sides({p: b"flask\n" for p in paths}, {p: b"flask\n" for p in paths})
    with pytest.raises(ValueError, match=f"over the {st.MAX_MANIFESTS} read"):
        st.dependency_rows(sides, "base", "head", [_entry(p) for p in paths])
    # At the cap, every manifest is read.
    assert st.dependency_rows(sides, "base", "head", [_entry(p) for p in paths[:-1]]) == []


@pytest.mark.asyncio
async def test_a_change_over_the_manifest_cap_reads_its_dependencies_as_not_measured():
    from repowise.core.changes import collect

    entries = [_entry(f"svc{i}/package.json") for i in range(st.MAX_MANIFESTS + 1)]
    pair = SimpleNamespace(working_tree=False, head_sha="h", base_sha="b")
    rows, reason = await collect._dependencies(".", pair, entries)
    assert rows is None and reason == f"21 manifests, over the {st.MAX_MANIFESTS} read per change"
    facts = st.StructureFacts(
        dependencies=None, dependencies_reason=reason, manifests=[e.path for e in entries]
    )
    notes = [
        r
        for r in _structure(EvidenceInputs(structure=facts)).to_dict()["details"]
        if r["kind"] == "note"
    ]
    # One note, the reason: no "read the first 20" beside it.
    assert notes == [{"kind": "note", "fact": "dependencies", "reason": reason}]


def test_a_file_compared_on_neither_side_leaves_the_api_partly_known():
    facts = st.StructureFacts(
        dependencies=[], links=[], api=[], api_reason="1 production file(s) could not be parsed"
    )
    item = _structure(EvidenceInputs(structure=facts)).to_dict()
    assert item["status"] == "unknown"
    assert {
        "kind": "note",
        "fact": "api",
        "reason": "1 production file(s) could not be parsed",
    } in item["details"]


# -- might-break precision: what still reaches the old symbol, and how sure a row is


def _sides(base: dict[str, str], head: dict[str, str], closed: frozenset[str] = frozenset()):
    """``(impact, inputs)`` from real parses of both sides."""
    b = st.parse_files({p: t.encode() for p, t in base.items()})
    h = st.parse_files({p: t.encode() for p, t in head.items()})
    inputs = st.ApiInputs(
        {"links": []}, b, h, st.public_ids(b), tuple(sorted({*base, *head})), (), closed, head
    )
    return st.api_impact(inputs), inputs


def _api(base: dict[str, str], head: dict[str, str], **kw) -> list[tuple]:
    impact, inputs = _sides(base, head, **kw)
    return [
        (r["qualified"], r["change"], r["certainty"], r["reason"])
        for r in st.api_rows(impact, inputs)
    ]


def test_a_method_moved_up_to_a_base_class_is_no_removal():
    base = {
        "forges/gitlab.py": (
            "class GitLabClient:\n"
            "    def request(self, path):\n        return path\n\n"
            "    def close(self):\n        return None\n"
        )
    }
    head = {
        "forges/rest.py": (
            "class ForgeApi:\n    def request(self, path):\n        return path\n\n\n"
            "class Paged(ForgeApi):\n    def close(self):\n        return None\n"
        ),
        "forges/gitlab.py": "from forges import rest\n\n\nclass GitLabClient(rest.Paged):\n    pass\n",
    }
    # `request` two hops up, `close` one; the module prefix on the base is read through.
    assert _api(base, head) == []


def test_a_same_named_function_in_an_unrelated_edited_module_hides_no_removal():
    base = {
        "old_client.py": "def connect(url):\n    return url\n",
        "server.py": "def connect(port):\n    return port\n",
    }
    head = {"server.py": "def connect(port):\n    return port + 1\n"}
    assert _api(base, head) == [("connect", "removed", "measured", None)]


def test_a_module_moved_without_a_compatibility_export_warns_about_the_import():
    base = {"pkg/old.py": "def connect(url):\n    return url\n", "pkg/__init__.py": ""}
    head = {"pkg/new.py": "def connect(url):\n    return url\n", "pkg/__init__.py": ""}
    assert _api(base, head) == [("connect", "removed", "uncertain", "moved to pkg/new.py")]
    # The package face re-exports it from the new home: the public path holds.
    head["pkg/__init__.py"] = "from pkg.new import connect\n"
    assert _api(base, head) == []


def test_an_alias_that_keeps_the_old_name_is_no_removal():
    base = {"release.py": "def parse_release(text):\n    return text\n"}
    head = {
        "release.py": "from versions import release_parts as parse_release\n\n\ndef other():\n    return parse_release('1')\n"
    }
    assert _api(base, head) == []


@pytest.mark.parametrize(
    "value",
    [
        "memo(Inner)",
        "memo (Inner)",
        "(React.memo<Props>(Inner))",
        "forwardRef((p, r) => null)",
        "debounce(run, 5)",
        "styled.div`x`",
        "() => {}",
        "other",
        "3",
    ],
)
def test_a_typescript_function_that_became_a_value_is_no_break(value):
    base = {"a.tsx": "export function Card() {\n  return 1;\n}\n"}
    listed = f"const Card = {value};\nexport {{\n  Card,\n  type Props,\n}};\n"
    for head in (f"export const Card = {value};\n", listed):
        assert _api(base, {"a.tsx": head}) == [], head


@pytest.mark.parametrize(
    ("exported", "kept"),
    [
        ("module.exports = { f };", True),
        ("module.exports = { f: g };", True),
        ("module.exports = { a: { b: 1 }, f, ...rest };", True),
        ("module.exports = {\n  g,\n  // the old name\n  f,\n};", True),
        ("module.exports = {\n  a(x) {\n    return x;\n  },\n  f() {},\n};", True),
        ("exports = module.exports = { f };", True),
        ("Object.assign(module.exports, { f });", True),
        ("exports.f = f;", True),
        ("module.exports = {\n  /** Kept. */\n  f: g,\n};", True),
        ("module.exports = { url: 'http://x/{', 'f': g };", True),
        ("module.exports = { glob: 'a/**', re: /\\/*$/, f };", True),
        ("module.exports = { label: 'a, f: b' };", False),
        ("module.exports = { g };", False),
        ("module.exports = { h: f };", False),
        ("module.exports = { h: { f } };", False),
        ("module.exports = {\n  g,\n  // f,\n};", False),
        ("// module.exports = { f };", False),
        ("const own = { f };", False),
        ("export default { f };", False),
    ],
)
def test_a_function_that_became_a_value_stays_when_the_file_exports_it(exported, kept):
    base = {"a.js": "export function f() {}\nexport function g() {}\n"}
    head = {"a.js": f"const f = g;\nexport function g() {{}}\n{exported}\n"}
    assert _rows(base, head) == ({} if kept else {"f": "measured"})


@pytest.mark.parametrize(
    ("head", "kept"),
    [
        ("import { f } from './x';\nexport { f };\n", True),
        ("import {\n  a,\n  b as f,\n} from './x';\nexport {\n  a,\n  f,\n};\n", True),
        ("import { f } from './x';\nmodule.exports = { f };\n", True),
        ("import { f } from './x';\nf();\n", False),
        ("import { f as a } from './x';\nexport { f };\n", False),
        ("import type { f } from './x';\nexport { f };\n", False),
    ],
)
def test_a_function_that_is_imported_and_exported_again_is_no_removal(head, kept):
    assert _rows({"a.ts": "export function f() {}\n"}, {"a.ts": head}) == (
        {} if kept else {"f": "measured"}
    )


def test_a_typescript_function_kept_as_a_private_value_is_removed():
    base = {"a.ts": "export function f() {}\nexport function g() {}\n"}
    kept = "export function g() {}\nexport { h as fx };\nexport const { f: h } = g;\n// exports.f = 1\n// export { f };\n/*\nexport const f = g;\n*/\n"
    assert _rows(base, {"a.ts": "const f = g;\n" + kept}) == {"f": "measured"}
    # A list that names what is no longer there keeps nothing.
    assert _rows(base, {"a.ts": kept + "export { f };\n"}) == {"f": "measured"}


@pytest.mark.parametrize(
    "head",
    [
        "f = lru_cache(_load)\n",
        "f = partial(g, 1)\n",
        "f = lambda: 1\n",
        "f = other\n",
        "f, h = other, 2\n",
        "if __name__ != '__main__':\n    f = other\n",
        "f = None\n\n\ndef init():\n    global f\n    f = g\n",
        "if FAST:\n    f = fast\nelse:\n    f = slow\n",
        "try:\n    import x\nexcept E:\n\n    def h():\n        pass\n\n    f: F = other\n",
    ],
)
def test_a_python_function_that_became_a_value_is_no_break(head):
    assert _api({"a.py": "def f():\n    return 1\n"}, {"a.py": head}) == []


@pytest.mark.parametrize(
    "code",
    [
        "def h():\n    f = 1\n    return f\n",
        "if X:\n\n    def h():\n        f = 1\n        return f\n",
        "try:\n\n    class G:\n        f = 1\nexcept E:\n    pass\n",
        "if X:\n    setup(\n        f=1,\n    )\n",
        'if __name__ == "__main__":\n    f = g()\n',
    ],
)
def test_another_binding_of_the_name_does_not_keep_a_removed_function(code):
    head = "def g():\n    return 1\n\n\n" + code
    assert _rows({"a.py": "def f():\n    return 1\n\n\n" + head}, {"a.py": head}) == {
        "f": "measured"
    }


def test_a_property_that_became_an_attribute_is_no_removal():
    base = {"db.py": "class Results:\n    @property\n    def columns(self):\n        return []\n"}
    head = {
        "db.py": "class Results:\n    def __init__(self, columns):\n        self.columns = columns\n"
    }
    assert _api(base, head) == []


def test_a_keyword_argument_or_local_named_like_the_method_hides_no_removal():
    base = {
        "job.py": "class Job:\n    def run(self):\n        return 1\n\n    def go(self):\n        return 2\n"
    }
    head = {
        "job.py": (
            "class Job:\n    def go(self):\n        run = 1\n"
            "        return start(\n            run=True,\n        )\n"
        )
    }
    assert _api(base, head) == [("Job.run", "removed", "measured", None)]


def test_a_removed_class_carries_its_members_in_one_row():
    base = {
        "rows.py": "class Row:\n    def __init__(self, data):\n        self.data = data\n\n    def keys(self):\n        return []\n"
    }
    head = {"rows.py": "X = 1\n"}
    assert _api(base, head) == [("Row", "removed", "measured", None)]


def test_a_framework_handler_signature_is_uncertain_and_a_plain_one_measured():
    base = {
        "routes.py": "@router.get('/pages')\ndef pages(session):\n    return session\n\n\ndef helper(a):\n    return a\n"
    }
    head = {
        "routes.py": "@router.get('/pages')\ndef pages(repo_id, session):\n    return session\n\n\ndef helper(repo_id, a):\n    return a\n"
    }
    rows = {q: c for q, _, c, _ in _api(base, head)}
    assert rows == {"pages": "uncertain", "helper": "measured"}


def test_an_unknown_signature_effect_reads_uncertain_never_breaking():
    _, inputs = _sides({"a.py": "def f(x):\n    return x\n"}, {"a.py": "def f(x):\n    return x\n"})
    change = SimpleNamespace(
        change="signature",
        file="a.py",
        name="f",
        symbol_id="a.py::f",
        kind="function",
        signature_effect="unknown",
        signature_reason=None,
        outside_production_callers_total=3,
        outside_production_guessed_total=0,
    )
    (row,) = st.api_rows(SimpleNamespace(changes=[change]), inputs)
    assert (row["effect"], row["certainty"]) == ("unknown", "uncertain")
    assert row["callers"] == 3 and "guessed_callers" not in row
    change.outside_production_guessed_total = 2
    (row,) = st.api_rows(SimpleNamespace(changes=[change]), inputs)
    assert (row["callers"], row["guessed_callers"]) == (3, 2)


def test_code_no_outside_consumer_can_import_has_no_public_api():
    base = {
        "internal/lock.go": "package internal\n\nfunc Lock(f string) error {\n\treturn nil\n}\n"
    }
    head = {
        "internal/lock.go": "package internal\n\nfunc Lock(ctx int, f string) error {\n\treturn nil\n}\n"
    }
    assert _api(base, head, closed=frozenset(base)) == []
    assert [c for _, _, c, _ in _api(base, head)] == ["measured"]


def _rows(base: dict[str, str], head: dict[str, str]) -> dict[str, str]:
    return {q: certainty for q, _change, certainty, _reason in _api(base, head)}


def test_members_of_a_hidden_class_or_inside_a_function_body_are_no_public_api():
    cs = "namespace N {\n public class A {\n  private class In { public In() {} public void Q() {} }\n  %s\n }\n}\n"
    assert _rows(
        {"A.cs": cs % "public void P() {}"}, {"A.cs": cs.replace("public void Q() {}", "") % ""}
    ) == {"A.P": "measured"}
    java = "public class B {\n public Object f() { return new Object() { %s }; }\n}\n"
    assert _rows({"B.java": java % "public void run() {}"}, {"B.java": java % ""}) == {}


def test_a_public_class_in_a_csharp_namespace_block_is_public():
    base = {
        "A.cs": "namespace N {\n public class A { public void F() {} }\n public class B {}\n}\n"
    }
    head = {"A.cs": "namespace N {\n public class B {}\n}\n"}
    assert _rows(base, head) == {"N.A": "measured"}


def test_nullable_marks_and_an_added_overload_remove_nothing():
    base = {
        "A.cs": "public class A {\n public void F(string s, int n) {}\n public void F(Foo s, int n) {}\n}\n"
    }
    head = {
        "A.cs": "public class A {\n public void F(string? s, int n) {}\n public void F(Foo? s, int n) {}\n}\n"
    }
    assert _rows(base, head) == {}
    assert _rows(head, base) == {}
    one = {"P.java": "public class P {\n public int parse(String s) { return 1; }\n}\n"}
    two = {
        "P.java": "public class P {\n public int parse(String s) { return 1; }\n public int parse(int n) { return n; }\n}\n"
    }
    assert _rows(one, two) == {}
    assert len(_rows(two, one)) == 1  # parse(int) is gone


def test_a_csharp_or_go_name_moved_to_another_file_of_its_namespace_is_no_removal():
    part = "namespace N {\n public partial class A { public void F() {} }\n}\n"
    rest = "namespace N {\n public partial class A { public void G() {} }\n}\n"
    assert _rows({"A.One.cs": part, "A.cs": rest}, {"A.cs": rest}) == {"A.F": "measured"}
    moved = rest.replace("}\n}", "public void F() {} }\n}")
    assert _rows({"A.One.cs": part, "A.cs": rest}, {"A.cs": moved}) == {}
    go = "package p\n\nfunc Open(name string) error {\n\treturn nil\n}\n"
    assert (
        _rows({"p/a.go": go, "p/b.go": "package p\n"}, {"p/a.go": "package p\n", "p/b.go": go})
        == {}
    )
    # Another folder is another package: its callers name it.
    assert _rows({"p/a.go": go}, {"p/a.go": "package p\n", "q/b.go": go}) == {"Open": "uncertain"}


def test_a_csharp_namespace_written_without_its_block_moves_nothing():
    block = (
        "namespace N\n{\n public class A\n {\n  public void F() {}\n  public void G() {}\n }\n}\n"
    )
    flat = "namespace N;\n\npublic class A\n{\n public void F() {}\n}\n"
    assert _rows({"A.cs": block}, {"A.cs": flat}) == {"A.G": "measured"}
    assert _rows({"A.cs": flat}, {"A.cs": block}) == {}
    # Another namespace is another name to import.
    moved = {"A.cs": flat.replace("N;", "N.Sub;")}
    assert _rows({"A.cs": block.replace("N\n", "N.Old\n", 1)}, moved) == {"N.Old.A": "measured"}


def test_a_partial_class_with_a_part_the_change_left_alone_is_not_removed(tmp_path, monkeypatch):
    from repowise.core.analysis.change_health.sources import GitRevisionSource

    part = "namespace N;\npublic partial class %s { public void F() {} }\n"
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    # ``B`` lives on in another namespace, which is another class.
    other = (part % "B").replace("N;", "M;")
    record = "namespace N;\npublic partial record class C { }\n"
    _write(tmp_path, {"A.cs": part % "A", "B.cs": other, "C.cs": record})
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "feat: seed")
    source = GitRevisionSource(str(tmp_path), hunks=False)
    lost = {"A.One.cs": part % "A", "B.One.cs": part % "B", "C.One.cs": record}
    base = st.parse_files({p: t.encode() for p, t in lost.items()})
    head = _git(tmp_path, "rev-parse", "HEAD")
    assert st._partial_left(source, head, base, []) == {"N.A", "N.C"}
    assert st._partial_left(None, head, base, base) == frozenset()
    # More names than a command line holds.
    many = "namespace N;\n" + "".join(
        f"public partial class {'L' * 90}{i} {{ }}\n" for i in range(999)
    )
    more = [*base, *st.parse_files({"M.cs": many.encode()})]
    assert st._partial_left(source, head, more, []) == {"N.A", "N.C"}
    # More files than are parsed: a class of a name still written is not called removed.
    monkeypatch.setattr(st, "MAX_PARSED_FILES", 0)
    assert st._partial_left(source, head, more, []) == {"N.A", "N.B", "N.C"}


def test_what_an_anonymous_class_or_a_module_holds_for_itself_is_no_public_api():
    field = "public class B {\n public static final Runnable R = new Runnable() { %s };\n}\n"
    assert _rows({"B.java": field % "public void run() {}"}, {"B.java": field % ""}) == {}
    own = '__author__ = "x"\nlogger = logging.getLogger(__name__)\nT = TypeVar("T")\nOLD = 1\n'
    assert _rows({"a.py": own}, {"a.py": ""}) == {"OLD": "measured"}
    run = "def run(log=logging.getLogger('x')):\n    pass\n"
    assert _rows({"a.py": run}, {"a.py": ""}) == {"run": "measured"}


def test_overloads_that_share_an_id_break_nobody_when_each_still_fits():
    java = "public class P {\n public int f(%s s) { return 1; }\n public int f(%s s) { return 2; }\n}\n"
    base = {"P.java": java % ("String", "long[]")}
    assert _rows(base, {"P.java": java % ("long[]", "String")}) == {}
    assert len(_rows(base, {"P.java": java % ("int[]", "String")})) == 1
    # One deleted: its calls do not fit the one that stays, first or last.
    one = "public class P {\n public int f(%s s) { return 1; }\n}\n"
    for left in ("String", "long[]"):
        assert len(_rows(base, {"P.java": one % left})) == 1
    kotlin = "package p\n\nfun f(x: Int) {}\n"
    assert len(_rows({"A.kt": kotlin + "fun f(x: String) {}\n"}, {"A.kt": kotlin})) == 1


def test_a_constructor_the_compiler_writes_is_no_removal():
    base = {"A.java": "public class A {\n public A() {}\n public void f() {}\n}\n"}
    assert _rows(base, {"A.java": "public class A {\n public void f() {}\n}\n"}) == {}
    # With another constructor left the compiler writes none.
    head = {"A.java": "public class A {\n public A(int n) {}\n public void f() {}\n}\n"}
    assert list(_rows(base, head).values()) == ["measured"]

    # Another part of a partial class may hold one that takes values.
    cs = "namespace N;\npublic partial class A {\n%s public void F() {}\n}\n"
    base = {"A.cs": cs % " public A() {}\n"}
    assert list(_rows(base, {"A.cs": cs % ""}).values()) == ["measured"]


def test_a_kotlin_function_named_like_an_interface_hides_none_of_its_members():
    job = "package p\n\ninterface Job {\n fun cancel()\n%s}\n\nfun Job(x: Int): Job = TODO()\n"
    rows = _rows({"A.kt": job % " fun join()\n"}, {"A.kt": job % ""})
    assert rows == {"Job.join": "measured"}


def test_a_primary_constructor_leaves_no_empty_one():
    base = {"A.cs": "namespace N;\npublic class A { public A() {} public void F() {} }\n"}
    for value in ("int n", '[Description("id")] int n'):
        head = {"A.cs": f"namespace N;\npublic class A({value}) {{ public void F() {{}} }}\n"}
        assert list(_rows(base, head).values()) == ["measured"]


def test_what_stands_in_another_namespace_or_for_another_system_hides_no_removal():
    cls = "namespace %s;\npublic class A { public void F() {} %s}\n"
    base = {"x/A.cs": cls % ("X", "public void G() {} "), "y/A.cs": cls % ("Y", "")}
    head = {"x/A.cs": "namespace X;\npublic class A { public void G() {} }\n"}
    assert _rows(base, {**head, "y/A.cs": cls % ("Y", "") + "\n"}) == {"A.F": "measured"}
    go = "package p\n\nfunc F(a int) {}\n"
    linux = {"p/f_linux.go": go + "\n"}
    assert _rows({"p/f_windows.go": go, "p/f_linux.go": go}, linux) == {"F": "measured"}
    for tag in ("//go:build", "// +build", "//go:build\t"):
        tagged = f"{tag} linux\n\n{go}"
        both = {"p/kqueue.go": f"{tag} darwin\n\n{go}", "p/epoll.go": tagged}
        assert _rows(both, {"p/epoll.go": tagged + "\n"}) == {"F": "measured"}


def test_a_removed_constant_or_alias_is_a_row_and_an_edited_one_is_not():
    base = {
        "a.py": "LIMIT = 1\nOLD = 2\n_HIDDEN = 3\n",
        "b.ts": "export type Id = string;\nexport type Gone = string;\n",
    }
    head = {"a.py": "LIMIT = 5\n", "b.ts": "export type Id = number;\n"}
    assert _rows(base, head) == {"OLD": "measured", "Gone": "measured"}


def test_a_private_python_module_counts_only_the_names_a_public_one_imports(tmp_path):
    from repowise.core.analysis.change_health.sources import GitRevisionSource

    body = "".join(
        f"def {n}():\n    return 1\n\n\n" for n in ("shown", "passed_on", "inner", "tested")
    )
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    files = {
        "pkg/__init__.py": "from ._impl import (\n    shown,  # the public one\n)\nfrom ._face import renamed\n",
        "pkg/_impl.py": body,
        "pkg/_face.py": "from ._impl import inner, passed_on as renamed\n",
        "tests/test_impl.py": "from pkg._impl import tested\n",
    }
    _write(tmp_path, files)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "feat: seed")
    base = st.parse_files({p: t.encode() for p, t in files.items()})
    source, public = GitRevisionSource(str(tmp_path), hunks=False), st.public_ids(base)
    pair = SimpleNamespace(
        base_sha=_git(tmp_path, "rev-parse", "HEAD"), head_sha=None, rename_map=dict
    )
    hidden = st._unpublished(source, pair, base, [], public)
    assert hidden == {"pkg/_impl.py::inner", "pkg/_impl.py::tested"}
    # Nothing in a private module moved: no history is read at all.
    assert st._unpublished(None, pair, base, base, public) == frozenset()


def test_a_star_import_publishes_what_the_private_module_lists():
    from repowise.core.changes.published_python import python_published

    star = {"pkg/__init__.py": "from ._a import *\n", "pkg/_a.py": '__all__ = ["one"]\n'}
    assert python_published(star, ["pkg/_a.py"]) == {"pkg/_a.py": frozenset({"one", "__all__"})}
    star["pkg/_a.py"] += "__all__ += extra\n"
    assert python_published(star, ["pkg/_a.py"]) == {"pkg/_a.py": None}
    module = {"pkg/__init__.py": "from ._in import models\n"}
    assert python_published(module, ["pkg/_in/models.py"]) == {"pkg/_in/models.py": None}
    assert python_published({}, ["pkg/_a.py"]) == {"pkg/_a.py": frozenset()}


def test_a_script_file_counts_only_the_names_its_package_entry_exports(tmp_path):
    from repowise.core.analysis.change_health.sources import GitRevisionSource

    env = "export const debug = 1;\nexport function inner() {}\nexport function named() {}\n"
    files = {
        "package.json": '{"name": "p", "main": "./dist/index.js", "exports": {".": "./dist/index.js", "./extra": "./dist/extra.js"}}',
        "src/index.ts": 'export * from "./store";\nimport { named } from "./env";\nexport { named as shown };\nexport * from "./box";\n',
        "src/box.ts": "export class Box {\n  open() {}\n  shut() {}\n}\n",
        "src/store.ts": 'import { inner } from "./env";\nexport { debug } from "./env";\nexport function store() {}\n',
        "src/extra.ts": "export function more() {}\n",
        "src/env.ts": env,
    }
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _write(tmp_path, files)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "feat: seed")
    source = GitRevisionSource(str(tmp_path), hunks=False)
    base = st.parse_files({p: t.encode() for p, t in files.items() if p.endswith(".ts")})
    public, before = st.public_ids(base), _git(tmp_path, "rev-parse", "HEAD")
    # ``store`` is gone, ``debug`` is declared in another file the entry reaches.
    # ``Box`` stays and loses a method, so its export hides nothing.
    now = {
        **files,
        "src/box.ts": "export class Box {\n  open() {}\n}\n",
        "src/store.ts": 'export * from "./moved";\n',
        "src/moved.ts": "export const debug = 1;\n",
    }
    _write(tmp_path, now)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "refactor: move")
    pair = SimpleNamespace(
        base_sha=before, head_sha=_git(tmp_path, "rev-parse", "HEAD"), rename_map=dict
    )
    head = st.parse_files({p: now[p].encode() for p in ("src/index.ts", "src/box.ts")})
    hidden = st._unpublished(source, pair, base, head, public)
    assert hidden == {"src/env.ts::inner", "src/env.ts::debug", "src/extra.ts::more"}


def test_a_package_whose_entries_are_not_plain_leaves_its_files_open():
    from repowise.core.changes.published_npm import npm_entry_files

    files = {"src/index.ts", "src/a.ts"}
    assert npm_entry_files("", {"main": "./dist/index.js"}, files) == {".": {"src/index.ts"}}
    assert npm_entry_files("", {"name": "p"}, files) == {".": {"src/index.ts"}}
    assert npm_entry_files("", {}, files) is None  # a manifest that did not parse
    assert npm_entry_files("", {"exports": {"./*": "./dist/*.js"}}, files) is None
    # An app says nothing to import and has no index: nothing of it is published.
    assert npm_entry_files("web", {"name": "web"}, {"web/src/lib/a.ts"}) == {}
    assert npm_entry_files("web", {"files": ["src"]}, {"web/src/lib/a.ts"}) is None
    assert (
        npm_entry_files("", {"exports": {".": "./dist/a.js", "./b": "./dist/b.js"}}, files) is None
    )
    styles = {"exports": {".": "./dist/index.js", "./x.css": "./dist/x.css"}}
    assert npm_entry_files("", styles, files) == {".": {"src/index.ts"}}


def test_a_private_root_package_that_lists_its_files_and_entry_is_published():
    member = b'{"private": true, "files": ["dist"], "main": "dist/index.js"}'

    class _Source:
        def __init__(self, root):
            self.manifests = {"package.json": root, "worker/package.json": member}

        def read(self, sha, paths):
            return {p: self.manifests[p] for p in paths if p in self.manifests}

    paths = ["src/a.ts", "worker/src/b.ts"]
    # A script publishes the root one; a workspace member's list is what it deploys.
    assert st.closed_paths(_Source(member), "base", paths) == {"worker/src/b.ts"}
    assert st.closed_paths(_Source(b'{"private": true, "files": ["x"]}'), "base", paths) == set(
        paths
    )


def test_closed_paths_read_private_packages_go_internal_and_underscore_modules():
    manifests = {
        "package.json": b'{"private": true}',
        "packages/lib/package.json": b'{"name": "lib"}',
    }

    class _Source:
        def read(self, sha, paths):
            assert sha == "base"
            return {p: manifests[p] for p in paths if p in manifests}

    paths = [
        "packages/web/src/a.tsx",  # under the private root
        "packages/lib/src/b.ts",  # a published package nearer than the root
        "internal/lock.go",
        "cmd/main.go",
        "pkg/_impl/core.py",
        "pkg/_util.py",
        "pkg/__init__.py",
        "pkg/api.py",
    ]
    # An underscore Python module is often the public API its package re-exports.
    assert st.closed_paths(_Source(), "base", paths) == {
        "packages/web/src/a.tsx",
        "internal/lock.go",
    }


def test_a_missing_head_blob_reads_unknown_and_invents_no_removal():
    from repowise.core.analysis.change_health.sources import FileChange

    base = {"a.py": b"def keep():\n    return 1\n"}

    class _Source:
        def read(self, sha, paths):
            return {p: base[p] for p in paths if p in base} if sha == "b" else {}

    pair = SimpleNamespace(
        base_sha="b",
        head_sha="h",
        working_tree=False,
        changes=[FileChange(head_path="a.py", base_path="a.py", status="modified")],
        rename_map=lambda: {},
    )
    got_base, got_head, unparsed, _ = st._parsed_sides(_Source(), pair, ["a.py"])
    assert (got_base, got_head, unparsed) == ([], [], ["a.py"])


def test_an_unreadable_or_invalid_manifest_leaves_dependencies_unknown():
    base = {"package.json": b'{"dependencies": {"left-pad": "1"}}'}
    entries = [
        SimpleNamespace(
            base_path="package.json",
            head_path="package.json",
            path="package.json",
            status="modified",
        )
    ]

    class _Source:
        def __init__(self, head):
            self.head = head

        def read(self, sha, paths):
            side = base if sha == "base" else self.head
            return {p: side[p] for p in paths if p in side}

    with pytest.raises(ValueError, match="could not be read"):
        st.dependency_rows(_Source({}), "base", "head", entries)
    with pytest.raises(ValueError, match="does not parse"):
        st.dependency_rows(
            _Source({"package.json": b'{"dependencies": {'}), "base", "head", entries
        )


def test_a_private_symbol_named_like_a_public_class_hides_none_of_its_members():
    def sym(sid, vis, parent=None):
        return SimpleNamespace(
            id=sid, name=sid.rsplit("::", 1)[-1], visibility=vis, parent_name=parent, kind="class"
        )

    pf = SimpleNamespace(
        file_info=SimpleNamespace(path="a.py"),
        symbols=[
            sym("a.py::Client", "public"),
            sym("a.py::Client::send", "public", "Client"),
            sym("a.py::Other::Client", "private", "Other"),
        ],
    )
    assert "a.py::Client::send" in st.public_ids([pf])


def test_certainty_is_derived_for_a_row_kept_before_it_was_written():
    assert st.certainty_of({"change": "removed"}) == "measured"
    assert st.certainty_of({"change": "signature", "effect": "breaking"}) == "measured"
    assert st.certainty_of({"change": "signature", "effect": "unknown"}) == "uncertain"
    assert st.certainty_of({"change": "removed", "certainty": "uncertain"}) == "uncertain"


def test_an_inherited_member_whose_signature_takes_fewer_calls_reads_uncertain():
    base = {
        "c.py": "class Base:\n    pass\n\n\nclass C(Base):\n    def send(self, url):\n        return url\n"
    }
    head = {
        "c.py": (
            "class Base:\n    def send(self, url, timeout):\n        return url\n\n\n"
            "class C(Base):\n    pass\n"
        )
    }
    rows = _api(base, head)
    assert [(q, c, k) for q, c, k, _ in rows] == [("C.send", "removed", "uncertain")]
    assert rows[0][3].startswith("now inherited from Base")


def test_a_plain_method_replaced_by_a_value_still_reads_removed():
    base = {"c.py": "class C:\n    def close(self):\n        return None\n"}
    head = {"c.py": "class C:\n    def __init__(self):\n        self.close = False\n"}
    assert _api(base, head) == [("C.close", "removed", "measured", None)]


def test_a_class_name_rebound_to_an_import_keeps_its_members_rows():
    base = {"a.py": "class Client:\n    def send(self, m):\n        return m\n"}
    head = {"a.py": "from other import Client\n"}
    # The class name still resolves, so no class row; its members say what changed.
    assert _api(base, head) == [("Client.send", "removed", "measured", None)]


def test_a_type_only_import_keeps_no_name_alive():
    base = {"a.ts": "export function connect(url: string) {}\n"}
    head = {"a.ts": "import type { connect } from './b';\nexport const other = 1;\n"}
    assert _api(base, head) == [("connect", "removed", "measured", None)]


def test_a_typescript_re_export_keeps_the_name():
    base = {"a.ts": "export function f() {}\n"}
    head = {"a.ts": "export { g as f } from './b';\n"}
    assert _api(base, head) == []


def test_a_package_face_elsewhere_does_not_cover_a_move():
    base = {"pkg/old.py": "def connect(url):\n    return url\n"}
    head = {
        "pkg/new.py": "def connect(url):\n    return url\n",
        "other/__init__.py": "from pkg.new import connect\n",
    }
    assert _api(base, head) == [("connect", "removed", "uncertain", "moved to pkg/new.py")]


def test_a_side_that_parses_with_errors_or_a_lost_deleted_blob_reads_unknown():
    from repowise.core.analysis.change_health.sources import FileChange

    base = {"a.py": b"def f(x):\n    return x\n", "gone.py": b"def g():\n    return 1\n"}
    head = {"a.py": b"def f(\n"}

    class _Source:
        def read(self, sha, paths):
            side = {"a.py": base["a.py"]} if sha == "b" else head  # gone.py's blob is lost
            return {p: side[p] for p in paths if p in side}

    pair = SimpleNamespace(
        base_sha="b",
        head_sha="h",
        working_tree=False,
        changes=[
            FileChange(head_path="a.py", base_path="a.py", status="modified"),
            FileChange(head_path=None, base_path="gone.py", status="deleted"),
        ],
        rename_map=lambda: {},
    )
    got_base, got_head, unparsed, _ = st._parsed_sides(_Source(), pair, ["a.py", "gone.py"])
    assert (got_base, got_head, unparsed) == ([], [], ["a.py", "gone.py"])


def test_a_new_same_named_function_with_another_contract_is_no_move():
    base = {"old_client.py": "def connect(url):\n    return url\n", "server.py": "X = 1\n"}
    head = {"server.py": "X = 1\n\n\ndef connect(host, port):\n    return host\n"}
    assert _api(base, head) == [("connect", "removed", "measured", None)]


def test_a_change_names_the_public_symbols_it_brought_into_being():
    base = {
        "a.py": "from impl import connect\n\n\ndef keep():\n    return 1\n",
        "old.py": "def moving(url):\n    return url\n",
        "c.py": "class Base:\n    pass\n\n\nclass Client(Base):\n    pass\n",
    }
    head = {
        "a.py": (
            "def keep():\n    return 1\n\n\ndef fresh():\n    return 2\n\n\n"
            "def _hidden():\n    return 3\n\n\ndef connect(url):\n    return url\n"
        ),
        "new.py": "def made():\n    return 4\n\n\ndef moving(url):\n    return url\n",
        "old.py": "from new import moving\n",
        "c.py": (
            "class Base:\n    pass\n\n\nclass Client(Base):\n    def send(self):\n        return 1\n\n\n"
            "class Plain:\n    def go(self):\n        return 1\n"
        ),
    }
    _, inputs = _sides(base, head)
    # `connect` was reachable from a.py already, through its import; `moving`
    # only moved; `Client.send` may override what `Base` gave it.
    assert st.api_added(inputs) == ["a.py::fresh", "c.py::Plain", "c.py::Plain::go", "new.py::made"]


def test_members_of_a_class_brought_in_or_once_inheriting_are_no_births():
    base = {
        "a.py": "from impl import Client\n",
        "b.py": "class Base:\n    pass\n\n\nclass Server(Base):\n    pass\n",
    }
    head = {
        "a.py": "class Client:\n    def send(self, m):\n        return m\n",
        "b.py": "class Base:\n    pass\n\n\nclass Server:\n    def serve(self):\n        return 1\n",
    }
    _, inputs = _sides(base, head)
    # `Client` was imported before and `Server` inherited before: their
    # members may have been reachable already.
    assert st.api_added(inputs) == []


def _commit(root: Path, files: dict[str, str | None], when: str, message: str) -> str:
    for rel, text in files.items():
        if text is None:
            (root / rel).unlink()
    _write(root, {k: v for k, v in files.items() if v is not None})
    _git(root, "add", "-A")
    # Author and committer at the same moment: the committer time is the main line's clock.
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Ann",
        "GIT_AUTHOR_EMAIL": "ann@example.com",
        "GIT_COMMITTER_NAME": "Ann",
        "GIT_COMMITTER_EMAIL": "ann@example.com",
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_DATE": when,
    }
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, env=env, check=True)
    return _git(root, "rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_a_removal_of_a_function_added_inside_the_window_is_no_measured_break(tmp_path):
    # The history behind #7569 and #7607: before the window, paths.py has
    # `is_test_path` and `old_api`. Inside it, a small change edits the file,
    # a second small change adds `is_test_project_dir`, and a large change
    # removes both it and `old_api`. Only the large change is read (the
    # briefing reads the 30 largest), so the birth is in no read shape.
    from datetime import UTC, datetime

    from repowise.core.changes import ranking as rk
    from repowise.core.changes.collect import change_structure
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import get_session

    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "commit.gpgsign", "false")
    path = "src/lib/paths.py"
    base = "def is_test_path(p):\n    return 'test' in p\n\n\ndef old_api():\n    return 1\n"
    seed = _commit(root, {path: base}, "2026-01-01T00:00:00Z", "seed")
    edited = base + "\n\ndef other():\n    return 2\n"
    edit = _commit(root, {path: edited}, "2026-02-01T00:00:00Z", "edit")
    added = (
        edited + "\n\ndef is_test_project_dir(segment):\n    return segment.endswith('.Tests')\n"
    )
    add = _commit(root, {path: added}, "2026-02-02T00:00:00Z", "add")
    removed = (
        "def is_test_path(p):\n    return _is_test_project_dir(p)\n\n\n"
        "def other():\n    return 2\n\n\n"
        "def _is_test_project_dir(s):\n    return s.endswith('.Tests')\n"
    )
    head = _commit(root, {path: removed}, "2026-02-03T00:00:00Z", "remove")

    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo_row = await upsert_repository(session, name="repo", local_path=str(root))
            big = SimpleNamespace(
                change_id="pr-3",
                head_sha=head,
                identity_kind=None,
                merged_at=datetime(2026, 2, 3, tzinfo=UTC),
            )
            facts = await change_structure(session, repo_row.id, root, big, history=True)
    finally:
        await engine.dispose()
    assert {(r["symbol"], r["certainty"]) for r in facts.api} == {
        ("is_test_project_dir", "measured"),
        ("old_api", "measured"),
    }
    jan1, feb2 = 1767225600, 1769990400
    assert facts.api_history == {
        f"{path}::is_test_project_dir": {"commit": add, "gained": feb2, "since": 0},
        f"{path}::old_api": {"commit": seed, "gained": jan1, "since": 0},
    }

    def change(cid: str, sha: str, day: int):
        return SimpleNamespace(
            change_id=cid,
            head_sha=sha,
            merged_at=datetime(2026, 2, day),
            files_json=json.dumps([{"path": path}]),
            files_changed=1,
        )

    window = [change("pr-3", head, 3), change("pr-2", add, 2), change("pr-1", edit, 1)]
    marked = rk.mark_born({"pr-3": rk.shape_from_facts(facts)}, window)["pr-3"].api
    assert {(r["symbol"], r["certainty"]) for r in marked} == {
        ("is_test_project_dir", "uncertain"),  # the window's reader never had it
        ("old_api", "measured"),  # a real break: it was there at the start
    }


def _history_repo(tmp_path: Path, steps: list[dict[str, str | None]]) -> tuple[Path, list[str]]:
    root = tmp_path / "hist"
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "commit.gpgsign", "false")
    shas = [
        _commit(root, files, f"2026-01-{day:02d}T00:00:00Z", f"step {day}")
        for day, files in enumerate(steps, start=1)
    ]
    return root, shas


def _history(root: Path, head: str, *sids: str, landed: int | None = None) -> dict:
    from repowise.core.analysis.change_health.sources import GitRevisionSource

    pair = GitRevisionSource(str(root)).resolve(head)
    when = int(_git(root, "log", "-1", "--format=%ct", head)) if landed is None else landed
    rows = []
    for sid in sids:
        path, *rest = sid.split("::")
        rows.append({"symbol_id": sid, "path": path, "symbol": rest[-1], "certainty": "measured"})
    return st.api_history(str(root), pair, when, rows)


def test_a_symbol_brought_in_from_elsewhere_has_no_history_that_says_born(tmp_path):
    # Moved in from another file (one with a non-ASCII name, which git quotes
    # unless asked not to), bound by a wildcard import or exported under an
    # alias before, or added to a class that inherited until just before: the
    # reader may have had it, so its absence is known from no time at all.
    root, shas = _history_repo(
        tmp_path,
        [
            {
                "src/café.py": "def foo():\n    return 1\n",
                "w.py": "from impl import *\n",
                "k.py": "from base import Base\n\n\nclass K(Base):\n    pass\n",
                "api.ts": "function impl() {}\nexport { impl as baz };\n",
            },
            {"src/café.py": "X = 1\n", "b.py": "def foo():\n    return 1\n"},
            {"w.py": "def bar():\n    return 1\n", "k.py": "class K:\n    pass\n"},
            {"k.py": "class K:\n    def run(self):\n        return 2\n"},
            {"c.py": "def fresh():\n    return 3\n", "api.ts": "export function baz() {}\n"},
            {"e.py": "X = 0\n"},
        ],
    )
    sids = ("b.py::foo", "w.py::bar", "api.ts::baz", "k.py::K::run", "c.py::fresh")
    got = _history(root, shas[-1], *sids)
    for sid in ("b.py::foo", "w.py::bar", "api.ts::baz"):
        assert got[sid]["since"] == got[sid]["gained"], sid
    day = 86400
    assert got["c.py::fresh"] == {"commit": shas[4], "gained": 1767225600 + 4 * day, "since": 0}
    # `run`'s file lacked it cleanly only from step 3 on (step 1 inherited).
    assert got["k.py::K::run"]["since"] == 1767225600 + 2 * day
    # A change whose head is not where it landed (split out of a merge) reads none.
    assert _history(root, shas[-1], "c.py::fresh", landed=1) == {}


def test_a_declaration_lost_without_its_name_count_changing_still_ends_its_run(tmp_path):
    # `def foo` became `# foo`: the name's count holds, so `git log -S` would
    # skip the loss and take step 1 as the last gain. Every line naming it
    # counts, so the gain is step 3's, and step 2's comment means the reader
    # may have had it (the name was in the file just before).
    root, shas = _history_repo(
        tmp_path,
        [
            {"a.py": "def foo():\n    return 1\n"},
            {"a.py": "# foo\n"},
            {"a.py": "# foo\n\n\ndef foo():\n    return 2\n"},
            {"z.py": "Y = 2\n"},
        ],
    )
    got = _history(root, shas[-1], "a.py::foo")["a.py::foo"]
    assert got["commit"] == shas[2] and got["since"] == got["gained"]


def test_a_declaration_whose_name_was_already_in_the_file_still_reads_its_history(tmp_path):
    # `# foo` then `def foo`: the name's count holds, so `git log -S` would
    # skip the declaration's arrival. Here `foo` was declared, dropped, and
    # declared again. The file lacked it from step 3 on, so a window whose
    # oldest change is step 4 began without it; one whose oldest change is
    # step 3 began on step 2's file, which had it (``since`` is not before).
    root, shas = _history_repo(
        tmp_path,
        [
            {"a.py": "# foo\n"},
            {"a.py": "def foo():\n    return 1\n"},
            {"a.py": "X = 1\n"},
            {"a.py": "def foo():\n    return 2\n"},
            {"z.py": "Y = 2\n"},
        ],
    )
    got = _history(root, shas[-1], "a.py::foo")["a.py::foo"]
    assert got["commit"] == shas[3] and got["since"] == 1767225600 + 2 * 86400


def test_a_shallow_clone_reads_no_birth_at_its_cut(tmp_path):
    # In a clone cut short, the oldest commit has no parent but is no first
    # commit: a symbol there since long before reads not known, never born.
    root, shas = _history_repo(
        tmp_path,
        [{"a.py": "def old():\n    return 1\n"}, {"b.py": "X = 1\n"}, {"c.py": "Y = 2\n"}],
    )
    assert _history(root, shas[-1], "a.py::old")["a.py::old"]["since"] == 0
    clone = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "2", root.as_uri(), str(clone))
    assert _history(clone, shas[-1], "a.py::old") == {}
    # Cut where the file lacked it: that version is no first version, so the
    # lack is known only from its time (the full history agrees here).
    root, shas = _history_repo(
        tmp_path / "cut",
        [
            {"a.py": "def foo():\n    return 1\n"},
            {"a.py": "X = 1\n"},
            {"a.py": "def foo():\n    return 2\n"},
            {"b.py": "Y = 2\n"},
        ],
    )
    clone = tmp_path / "cut-shallow"
    _git(tmp_path, "clone", "-q", "--depth", "3", root.as_uri(), str(clone))
    day2 = 1767225600 + 86400
    assert _history(root, shas[-1], "a.py::foo")["a.py::foo"]["since"] == day2
    assert _history(clone, shas[-1], "a.py::foo")["a.py::foo"]["since"] == day2
