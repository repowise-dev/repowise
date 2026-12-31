"""A file the statement site readers fail on costs its own sites, never the others'."""

from __future__ import annotations

import gc
import sys
import weakref
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from repowise.core.persistence.crud import list_statement_sites, stored_sites_fingerprint
from repowise.core.workspace import (
    go_queries,
    java_queries,
    orm_queries,
    prisma_models,
    prisma_queries,
    statement_sites,
)
from repowise.core.workspace.statement_sites import (
    read_python_sites,
    read_sites,
    refresh_statement_sites,
    sites_fingerprint,
)
from repowise.core.workspace.unread_files import UnreadFiles

from ._repo_index import make_repo_index

GOOD = 'def purge(conn):\n    conn.execute("DELETE FROM carts")\n'
PLAIN = 'def load(conn):\n    conn.execute("SELECT id FROM users")\n'
LONG_ARGUMENT = (
    PLAIN
    + '\n\ndef long(conn, x):\n    conn.execute("DELETE FROM logs " + '
    + " + ".join(["x"] * 1500)
    + ")\n"
)
LONG_CHAIN = PLAIN + "\n\ndef long(s):\n    return s.query(U)" + ".filter(1)" * 5000 + ".all()\n"


@pytest.fixture(autouse=True)
def _default_recursion_limit() -> Iterator[None]:
    """Another test in this process may have raised it (the type engine does)."""
    before = sys.getrecursionlimit()
    sys.setrecursionlimit(1000)
    yield
    sys.setrecursionlimit(before)


def _fail_in(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, when: Callable) -> None:
    """*owner*'s *name* runs out of memory on the arguments *when* picks."""
    real = getattr(owner, name)

    def failing(*args: Any, **kwargs: Any) -> Any:
        if when(*args):
            raise MemoryError
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, failing)


def _fail_on_module(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    _fail_in(monkeypatch, orm_queries._Reader, "_read_module", lambda _reader, mod: mod.path == bad)


def _unread(inputs: dict[str, Any]) -> list[str]:
    return sorted({path for files in inputs["unread"].values() for path in files})


def _count_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    reads: list[int] = []
    real = statement_sites._read_python

    def counted(*args: Any, **kwargs: Any) -> Any:
        reads.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(statement_sites, "_read_python", counted)
    return reads


@pytest.fixture(params=["a long argument", "a long chain", "a syntax error", "out of memory"])
def bad_text(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "out of memory":
        _fail_on_module(monkeypatch, "app/bad.py")
    return {
        "a long argument": LONG_ARGUMENT,
        "a long chain": LONG_CHAIN,
        "a syntax error": PLAIN + "\ndef broken(:\n",
    }.get(request.param, PLAIN)


async def test_init_and_update_store_the_other_files_sites(tmp_path: Path, bad_text: str) -> None:
    repo = tmp_path / "svc"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "good.py").write_text(GOOD)
    (repo / "app" / "bad.py").write_text(bad_text)
    index = await make_repo_index(repo, {})
    session, repo_id = index.session, index.repo_id

    async def stored() -> list[tuple[str, str | None]]:
        return [(s.file_path, s.name) for s in await list_statement_sites(session, repo_id)]

    try:
        await refresh_statement_sites(session, repo_id, repo)
        assert await stored() == [("app/good.py", "carts")]
        assert await stored_sites_fingerprint(session, repo_id) == sites_fingerprint(repo)

        (repo / "app" / "good.py").write_text(GOOD.replace("carts", "orders"))
        await refresh_statement_sites(session, repo_id, repo, changed_paths=["app/good.py"])
        assert await stored() == [("app/good.py", "orders")]
    finally:
        await index.close()


async def test_an_unread_file_or_reader_keeps_its_rows_while_the_file_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "svc"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "good.py").write_text(GOOD)
    (repo / "app" / "bad.py").write_text(PLAIN)
    (repo / "go.mod").write_text("module example.com/app\n")
    (repo / "main.go").write_text(_GO)
    index = await make_repo_index(repo, {})
    session, repo_id = index.session, index.repo_id

    async def update(*changed: str) -> list[tuple[str, str | None]]:
        await refresh_statement_sites(session, repo_id, repo, changed_paths=changed)
        return [(s.file_path, s.name) for s in await list_statement_sites(session, repo_id)]

    go, users, carts = ("main.go", "carts"), ("app/bad.py", "users"), ("app/good.py", "carts")
    try:
        await refresh_statement_sites(session, repo_id, repo)
        with monkeypatch.context() as failing:
            _fail_on_module(failing, "app/bad.py")
            assert await update("app/good.py") == [users, carts, go]
            (repo / "app" / "bad.py").write_text(PLAIN.replace("users", "accounts"))
            assert await update("app/bad.py") == [carts, go]
        # Read again on its next change, whatever the file says then.
        accounts = ("app/bad.py", "accounts")
        assert await update("app/bad.py") == [accounts, carts, go]

        # A failure no file explains gives up its reader only.
        with monkeypatch.context() as failing:
            _fail_in(failing, statement_sites, "_Repo", lambda *_args: True)
            (repo / "main.go").write_text(_GO.replace("carts", "orders"))
            (repo / "app" / "good.py").write_text(GOOD.replace("carts", "orders"))
            assert await update("main.go", "app/good.py") == [accounts, ("main.go", "orders")]
        # The next change to any source file reads it again.
        (repo / "app" / "util.py").write_text("X = 1\n")
        assert ("app/good.py", "orders") in await update("app/util.py")
    finally:
        await index.close()


@pytest.mark.parametrize(
    ("text", "most"), [(LONG_CHAIN, 1), (LONG_ARGUMENT, 2)], ids=["chain", "argument"]
)
def test_many_bad_files_cost_at_most_one_more_read(
    monkeypatch: pytest.MonkeyPatch, text: str, most: int
) -> None:
    reads = _count_reads(monkeypatch)
    bad = {f"app/bad{i}.py": text for i in range(30)}
    inputs: dict[str, Any] = {}
    sites = read_sites({**bad, "app/good.py": GOOD}, inputs)
    assert [(s.file_path, s.name) for s in sites] == [("app/good.py", "carts")]
    assert _unread(inputs) == sorted(bad)
    assert inputs["given_up"] == []
    assert len(reads) <= most


def test_a_parser_that_reports_depth_as_a_syntax_error_is_the_same(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = statement_sites.parse_python

    def parse(source: str) -> Any:
        try:
            return real(source)
        except RecursionError as exc:
            raise SyntaxError("nested too deeply") from exc

    monkeypatch.setattr(statement_sites, "parse_python", parse)
    inputs: dict[str, Any] = {}
    sites = read_sites({"app/bad.py": LONG_CHAIN, "app/good.py": GOOD}, inputs)
    assert [s.file_path for s in sites] == ["app/good.py"]
    assert _unread(inputs) == ["app/bad.py"]


_HELPER = 'def run(conn, table):\n    conn.execute(f"DELETE FROM {table}")\n\n\n' + GOOD
_CALLER = 'from app.b import run\n\n\ndef go(conn):\n    run(conn, "logs")\n\n\n' + PLAIN


@pytest.mark.parametrize("bad", ["app/a.py", "app/b.py"])
def test_a_failure_across_files_costs_the_file_that_causes_it(
    monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    """a.py calls a helper of b.py, and the failure shows in b.py both times: when only
    a.py's call fails there, b.py is healthy; when b.py's own turn fails too, a.py is."""
    texts = {"app/a.py": _CALLER, "app/b.py": _HELPER, "app/c.py": PLAIN}
    whole = {(s.file_path, s.line, s.name) for s in read_python_sites(texts)}

    real_run = orm_queries._Reader.run

    def run(reader: Any, fn: Any, binding: Any, depth: int) -> Any:
        led_here = [f.module.path for f in reader._running]
        if fn.module.path == "app/b.py" and (bad == "app/b.py" or "app/a.py" in led_here):
            raise MemoryError
        return real_run(reader, fn, binding, depth)

    monkeypatch.setattr(orm_queries._Reader, "run", run)
    # The query reader follows a helper only when it hands on a query: lead a.py there.
    real = orm_queries._Reader._read_module

    def through(reader: Any, mod: Any) -> None:
        real(reader, mod)
        helper = reader.repo.module("app/b.py") if mod.path == "app/a.py" else None
        if helper is not None:
            reader._running.append(mod.functions[0])
            try:
                reader.run(helper.functions[0], {}, 0)
            finally:
                reader._running.pop()

    monkeypatch.setattr(orm_queries._Reader, "_read_module", through)
    inputs: dict[str, Any] = {}
    found = {(s.file_path, s.line, s.name) for s in read_sites(texts, inputs)}
    assert _unread(inputs) == [bad]
    healthy = {"app/a.py", "app/b.py", "app/c.py"} - {bad}
    literal = {s for s in whole if s[0] in healthy and s[2] in ("carts", "users")}
    assert len(literal) == 2
    assert literal <= found


def test_trying_a_file_again_keeps_the_other_unread_files_on_the_list() -> None:
    """The failed try stopped before it came to the file that does not parse."""
    unread = UnreadFiles({"app/bad.py", "app/broken.py"})
    used: list[str] = []

    def read() -> list[str]:
        unread.unparsed.clear()
        used.clear()
        if "app/bad.py" not in unread:
            path = "app/bad.py"
            raise MemoryError(path)
        unread.unparsed.add("app/broken.py")
        used.append("app/good.py")
        return ["row"]

    assert unread.read(read) == ["row"]
    assert list(unread) == ["app/bad.py", "app/broken.py"]
    assert used == ["app/good.py"]


def _fail_on(path: str) -> None:
    """In a frame of its own, which names no other file on any Python version."""
    raise MemoryError(path)


def _read_led_to_a_failure(unread: UnreadFiles, files: list[str], bad: set[str]) -> list[str]:
    """Each file leads to ``shared.py``, whose own turn goes well. While a file of *bad* is
    read, the shared file fails for every one."""
    with unread.reading("shared.py"):
        pass
    left = [path for path in files if path not in unread]
    for turn in left:
        with unread.reading(turn):
            if bad.intersection(left):
                _fail_on("shared.py")
    return left


def test_a_good_file_among_many_left_out_on_suspicion_comes_back() -> None:
    files = [f"app/f{i:02}.py" for i in range(20)]
    unread = UnreadFiles({*files, "shared.py"})
    found = unread.read(lambda: _read_led_to_a_failure(unread, files, {"app/f03.py"}))
    assert list(unread) == ["app/f03.py"]
    assert found == [path for path in files if path != "app/f03.py"]


def test_a_closing_read_that_fails_is_a_failure() -> None:
    unread = UnreadFiles({"app/a.py"})
    reads = 0

    def read() -> str:
        nonlocal reads
        reads += 1
        if reads != 2:  # only the read after the first failure goes well
            path = "app/a.py"
            raise MemoryError(path)
        return "rows"

    with pytest.raises(MemoryError):
        unread.read(read)


def test_a_call_an_unread_file_may_hold_is_not_ruled_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """With every call read, the helper's table is known; a file not read may name another."""
    helper = "def wipe(client, table):\n    return client.table(table).delete().execute()\n"
    caller = 'from app.b import wipe\n\n\ndef go(client):\n    wipe(client, "logs")\n'
    texts = {"app/b.py": helper, "app/a.py": caller, "app/bad.py": caller + PLAIN}
    assert "app/b.py" not in {s.file_path for s in read_python_sites(texts)}
    _fail_in(
        monkeypatch, statement_sites, "_scan", lambda _repo, mod, *_a: mod.path == "app/bad.py"
    )
    sites = {(s.file_path, s.name, s.via) for s in read_python_sites(texts)}
    assert sites == {("app/a.py", "logs", "wrapper"), ("app/b.py", None, "runtime")}


def test_a_call_in_a_file_that_does_not_parse_is_not_ruled_out() -> None:
    helper = "def wipe(client, table):\n    return client.table(table).delete().execute()\n"
    caller = 'from app.b import wipe\n\n\ndef go(client):\n    wipe(client, "logs")\n'
    broken = "import app.b as m\n\nm.wipe(client, name)\n\ndef broken(:\n"
    texts = {"app/b.py": helper, "app/a.py": caller, "app/bad.py": broken}
    sites = {(s.file_path, s.name, s.via) for s in read_python_sites(texts)}
    assert sites == {("app/a.py", "logs", "wrapper"), ("app/b.py", None, "runtime")}


@pytest.mark.parametrize("error", [RecursionError, MemoryError])
def test_the_names_of_a_file_nested_too_deep_are_unknown(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def parse(_source: str) -> Any:
        raise error

    monkeypatch.setattr(statement_sites, "parse_python", parse)
    assert statement_sites._file_references("x = 1\n") is None


_SCHEMA = "model User {\n  id Int @id\n}\n"
_TS = "export async function f(prisma) {\n  return prisma.user.findMany();\n}\n"
_ENTITY = "@Entity('users') class User { @PrimaryGeneratedColumn() id: number; }\n"
_REPO_CALL = "function f() { return getRepository(User).find(); }\n"
_GO = 'package app\n\nfunc F(db *sql.DB) {\n\tdb.Exec("DELETE FROM carts")\n}\n'
_POM = "<project><artifactId>spring-boot-starter-jdbc</artifactId></project>"
_JAVA = 'class A {\n  void f() {\n    jdbc.update("DELETE FROM carts");\n  }\n}\n'


@pytest.mark.parametrize(
    ("owner", "extra", "suffix", "text"),
    [
        (prisma_queries._File, {"schema.prisma": _SCHEMA}, ".ts", _TS),
        (prisma_queries._File, {"src/user.ts": _ENTITY}, ".ts", _REPO_CALL),
        (go_queries._File, {"go.mod": "module example.com/app\n"}, ".go", _GO),
        (java_queries._File, {"pom.xml": _POM}, ".java", _JAVA),
    ],
    ids=["prisma", "typeorm", "go", "java"],
)
def test_the_other_languages_lose_one_file_too(
    monkeypatch: pytest.MonkeyPatch, owner: type, extra: dict[str, str], suffix: str, text: str
) -> None:
    good, bad = f"src/good{suffix}", f"src/bad{suffix}"
    texts = {**extra, bad: text, good: text}
    assert {good, bad} <= {s.file_path for s in read_sites(texts)}
    _fail_in(monkeypatch, owner, "__init__", lambda _file, path, *_args: path == bad)
    inputs: dict[str, Any] = {}
    found = {s.file_path for s in read_sites(texts, inputs)}
    assert good in found
    assert bad not in found
    assert _unread(inputs) == [bad]
    assert inputs["given_up"] == []
    assert bad in inputs["files"]


def _java(name: str, table: str, extends: str = "") -> str:
    return (
        "import org.springframework.jdbc.core.JdbcTemplate;\n"
        f"class {name}{extends} {{\n  JdbcTemplate jdbc;\n"
        f'  void f() {{\n    jdbc.update("DELETE FROM {table}");\n  }}\n}}\n'
    )


@pytest.mark.parametrize(
    ("owner", "texts", "bad", "kept"),
    [
        (
            java_queries._File,
            {
                "pom.xml": _POM,
                "src/Base.java": _java("Base", "bases"),
                "src/Child.java": _java("Child", "carts", " extends Base"),
            },
            "src/Base.java",
            {("src/Child.java", "carts", "sql")},
        ),
        (  # what the entity maps is not known, so Hibernate may send this one
            java_queries._File,
            {
                "pom.xml": _POM.replace("jdbc", "data-jpa"),
                "src/Bad.java": "@Entity\nclass Bad {}\n",
                "src/Good.java": _java("Good", "carts"),
            },
            "src/Bad.java",
            {("src/Good.java", "carts", "open")},
        ),
        (  # any text of a module that prepares statements may be sent elsewhere
            go_queries._File,
            {
                "go.mod": "module example.com/app\n",
                "bad.go": 'package app\n\nfunc P(db *sql.DB) {\n\tdb.Prepare("SELECT 1 FROM a")\n}\n',
                "good.go": _GO,
            },
            "bad.go",
            {("good.go", "carts", "open")},
        ),
    ],
    ids=["java superclass", "java entity", "go prepare"],
)
def test_what_an_unread_file_says_about_others_is_not_ruled_out(
    monkeypatch: pytest.MonkeyPatch,
    owner: type,
    texts: dict[str, str],
    bad: str,
    kept: set[tuple[str, str, str]],
) -> None:
    _fail_in(monkeypatch, owner, "__init__", lambda _file, path, *_args: path == bad)
    inputs: dict[str, Any] = {}
    assert {(s.file_path, s.name, s.via) for s in read_sites(texts, inputs)} == kept
    assert _unread(inputs) == [bad]
    assert inputs["given_up"] == []


@pytest.mark.parametrize(
    ("owner", "manifest", "suffix", "text"),
    [(go_queries._File, "go.mod", ".go", _GO), (java_queries._File, "pom.xml", ".java", _JAVA)],
)
def test_many_files_that_fail_on_opening_leave_the_good_one(
    monkeypatch: pytest.MonkeyPatch, owner: type, manifest: str, suffix: str, text: str
) -> None:
    _fail_in(monkeypatch, owner, "__init__", lambda _file, path, *_args: "bad" in path)
    head = {"go.mod": "module example.com/app\n", "pom.xml": _POM}[manifest]
    bad = {f"bad{i}{suffix}": text for i in range(30)}
    inputs: dict[str, Any] = {}
    sites = read_sites({manifest: head, **bad, f"good{suffix}": text}, inputs)
    assert [s.file_path for s in sites] == [f"good{suffix}"]
    assert _unread(inputs) == sorted(bad)
    assert inputs["given_up"] == []


@pytest.mark.parametrize(
    ("entity", "name"), [(_ENTITY.replace("users", "accounts"), "accounts"), (None, None)]
)
async def test_a_reader_given_up_does_not_undo_another_of_the_same_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entity: str | None, name: str | None
) -> None:
    """The Prisma reader fails on an update that moves, or ends, what the TypeORM one finds."""
    repo = tmp_path / "svc"
    repo.mkdir()
    (repo / "entity.ts").write_text(_ENTITY)
    (repo / "query.ts").write_text(_REPO_CALL)
    index = await make_repo_index(repo, {})
    session, repo_id = index.session, index.repo_id

    def failing(*_args: Any) -> Any:
        raise MemoryError

    try:
        await refresh_statement_sites(session, repo_id, repo)
        assert [s.name for s in await list_statement_sites(session, repo_id)] == ["users"]
        monkeypatch.setattr(statement_sites, "read_prisma_sites", failing)
        if entity is None:
            (repo / "entity.ts").unlink()
        else:
            (repo / "entity.ts").write_text(entity)
        await refresh_statement_sites(session, repo_id, repo, changed_paths=["entity.ts"])
        stored = await list_statement_sites(session, repo_id)
        assert [(s.file_path, s.name) for s in stored] == ([("query.ts", name)] if name else [])
    finally:
        await index.close()


def test_a_file_one_reader_fails_on_is_still_read_by_the_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    texts = {
        "schema.prisma": _SCHEMA,
        "entity.ts": _ENTITY,
        "query.ts": _REPO_CALL + "// prisma.user.findMany()\n",
    }
    _fail_in(
        monkeypatch,
        prisma_queries._Reader,
        "calls",
        lambda _reader, file, *_args: getattr(file, "path", file) == "query.ts",
    )
    inputs: dict[str, Any] = {}
    sites = read_sites(texts, inputs)
    assert inputs["unread"] == {"prisma": ["query.ts"]}
    assert [(s.file_path, s.name) for s in sites] == [("query.ts", "users")]


def test_many_files_that_fail_on_an_unused_constant_leave_the_good_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = {f"bad{i}.go": f'package app\n\nconst Q{i} = "DELETE FROM b{i}"\n' for i in range(30)}
    _fail_in(monkeypatch, go_queries, "_site", lambda path, *_args: "bad" in path)
    inputs: dict[str, Any] = {}
    sites = read_sites({"go.mod": "module example.com/app\n", **bad, "good.go": _GO}, inputs)
    assert [(s.file_path, s.name) for s in sites] == [("good.go", "carts")]
    assert _unread(inputs) == sorted(bad)


def test_an_unread_file_of_no_entity_takes_no_entity_away(monkeypatch: pytest.MonkeyPatch) -> None:
    texts = {
        "entity.ts": _ENTITY,
        "good.ts": _REPO_CALL,
        "bad.ts": "interface User { id: number }\n" + _REPO_CALL,
    }
    _fail_in(monkeypatch, prisma_queries._File, "__init__", lambda _f, path, *_a: path == "bad.ts")
    assert [(s.file_path, s.name) for s in read_sites(texts)] == [("good.ts", "users")]


def test_an_unread_prisma_schema_leaves_the_models_of_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its model names and settings still say how the others are read."""
    bad = 'datasource db {\n  relationMode = "prisma"\n}\nmodel Tag {\n  id Int @id\n}\n'
    good = (
        "model User {\n  id Int @id\n  posts Post[]\n  tags Tag[]\n}\n"
        "model Post {\n  id Int @id\n  userId Int\n"
        "  user User @relation(fields: [userId], references: [id])\n}\n"
    )
    update = "prisma.post.update({ where: { id: 1 }, data: { userId: 2 } })"
    query = _TS + f"export async function g(prisma) {{\n  return {update};\n}}\n"
    texts = {"bad.prisma": bad, "good.prisma": good, "query.ts": query}
    whole = [s for s in read_sites(texts) if s.file_path == "query.ts"]
    assert ("user", "select", 5) in {(s.name, s.verb, s.line) for s in whole}
    _fail_in(monkeypatch, prisma_models, "_blocks", lambda text: "model Tag" in text)
    inputs: dict[str, Any] = {}
    assert [s for s in read_sites(texts, inputs) if s.file_path == "query.ts"] == whole
    assert _unread(inputs) == ["bad.prisma"]


def test_the_warning_says_what_is_missing_and_why(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _fail_on_module(monkeypatch, "bad.py")
    texts = {"good.py": GOOD, "bad.py": PLAIN, "newer.py": PLAIN + "\ndef (:\n"}
    read_sites(texts, {})
    version = f"Python {sys.version_info.major}.{sys.version_info.minor}"
    assert [record.getMessage() for record in caplog.records] == [
        "Some database queries in 1 file(s) may be missing, because "
        f"{version}, which runs repowise, cannot parse them: newer.py",
        "Some database queries in 1 file(s) may be missing, because reading them failed: bad.py",
    ]


@pytest.mark.parametrize("chained", [False, True])
def test_a_read_that_starts_again_frees_the_trees_of_the_one_that_failed(chained: bool) -> None:
    class Tree:
        def __init__(self) -> None:
            self.parent = self  # a cycle, as a module and its functions are

    def raise_from(held: Tree) -> None:
        try:
            raise KeyError(held.parent is held)
        except KeyError as exc:
            raise ValueError from exc

    unread = UnreadFiles({"app/a.py"})
    trees: list[weakref.ref[Tree]] = []
    collecting: list[bool] = []

    def read() -> None:
        collecting.append(gc.isenabled())
        gc.collect()
        assert all(tree() is None for tree in trees)
        tree = Tree()
        trees.append(weakref.ref(tree))
        if "app/a.py" not in unread:
            with unread.reading("app/a.py"):
                if chained:
                    raise_from(tree)
                raise ValueError(tree.parent is tree)

    unread.read(read)
    assert len(trees) == 2
    assert collecting == [False, True]
    assert gc.isenabled()
