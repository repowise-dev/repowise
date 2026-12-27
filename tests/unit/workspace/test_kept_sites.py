"""Statement sites kept per file between two reads: they are those of a full read."""

from __future__ import annotations

import ast
import random
import re
from collections.abc import Callable
from pathlib import Path

import pytest

import repowise.core
from repowise.core.workspace import prisma_queries
from repowise.core.workspace.kept_sites import SITE_READS_FILENAME, SITE_SOURCES, SiteReads
from repowise.core.workspace.statement_sites import read_sites

Texts = dict[str, str]

SCHEMA = """
model User {
  id    Int    @id
  email String @unique
  name  String?
  posts Post[]
  @@map("users")
}

model Post {
  id       Int    @id
  title    String
  authorId Int    @map("author_id")
  author   User   @relation(fields: [authorId], references: [id])
  @@map("posts")
}
"""
REPO: Texts = {
    "prisma/schema.prisma": SCHEMA,
    "src/db.ts": "export const prisma = new PrismaClient();\n",
    # Its filter is what its callers hand over, one of them through the barrel.
    "src/find.ts": """import { prisma } from './db';
export async function findPosts(where, take) {
  return prisma.post.findMany({ where, take });
}
""",
    "src/index.ts": "export * from './find';\n",
    "src/a.ts": """import { findPosts } from './find';
export async function byAuthor(id) { return findPosts({ authorId: id }); }
""",
    "src/b.ts": """import { findPosts } from './index';
export async function byTitle(t) { return findPosts({ title: t }); }
""",
    # A caller that hands on what its own caller gave it.
    "src/page.ts": """import { findPosts } from './find';
export async function firstPage(where) { return findPosts(where, 10); }
""",
    "src/home.ts": """import { firstPage } from './page';
export async function home(id) { return firstPage({ authorId: id, title: 'x' }); }
""",
    "src/user.ts": """import { prisma } from './db';
export async function rename(id, name) {
  return prisma.user.update({ where: { id }, data: { name } });
}
""",
    # Hands a model on, with no query of its own.
    "src/repo.ts": "import { prisma } from './db';\nexport const users = prisma.user;\n",
    "src/sql.ts": "export const COUNT_SQL = 'SELECT count(*) FROM posts WHERE author_id = $1';\n",
    "src/count.ts": """import { COUNT_SQL } from './sql';
export async function count(client, id) { return client.query(COUNT_SQL, [id]); }
""",
    "src/raw.ts": """import { prisma } from './db';
export async function raw(id) { return prisma.$queryRaw`SELECT id FROM users WHERE id = ${id}`; }
""",
    "src/other.ts": "export function unrelated() { return 1; }\n",
}


def _read(texts: Texts, reads: SiteReads | None = None) -> tuple[list, dict]:
    inputs: dict = {}
    return read_sites(texts, inputs, reads=reads), inputs


def _after(texts: Texts, cache_dir: Path) -> tuple[list, dict]:
    """A read that starts from what the last one left in *cache_dir*, and leaves its own."""
    reads = SiteReads(cache_dir)
    found = _read(texts, reads)
    reads.save()
    return found


def _put(path: str, text: str) -> Callable[[Texts], None]:
    return lambda texts: texts.update({path: text})


def _swap(path: str, old: str, new: str) -> Callable[[Texts], None]:
    def edit(texts: Texts) -> None:
        assert old in texts[path]
        texts[path] = texts[path].replace(old, new)

    return edit


def _end(path: str, text: str) -> Callable[[Texts], None]:
    return lambda texts: texts.update({path: texts[path] + text})


def _drop(path: str) -> Callable[[Texts], None]:
    return lambda texts: texts.pop(path) and None


def _move(path: str, to: str) -> Callable[[Texts], None]:
    return lambda texts: texts.update({to: texts.pop(path)})


#: Each moves sites, all but the first in a file the edit does not touch.
EDITS = {
    "a query": _swap("src/user.ts", "data: { name }", "data: { email: name }"),
    "a caller's arguments": _swap("src/a.ts", "authorId: id", "id"),
    "a caller through the barrel": _swap("src/b.ts", "title: t", "id: t"),
    "a caller gone": _drop("src/b.ts"),
    "a caller in a file that held no name": _end(
        "src/other.ts",
        "import { findPosts } from './find';\nfindPosts({ id: 1, title: 'x' });\n",
    ),
    "a new caller": _put(
        "src/c.ts",
        "import { findPosts } from './find';\nexport const f = (x) => findPosts({ id: x });\n",
    ),
    "handed on": _end("src/other.ts", "import { findPosts } from './find';\nwrap(findPosts);\n"),
    "a caller's caller": _swap("src/home.ts", "title: 'x'", "id: 1"),
    "a hook": _end("src/other.ts", "prisma.$use(async (p, next) => next(p));\n"),
    "a schema": _swap("prisma/schema.prisma", '@@map("posts")', '@@map("articles")'),
    "a constant": _swap("src/sql.ts", "author_id = $1", "title = $1"),
    "a constant's reader": _move("src/count.ts", "src/total.ts"),
    # ``fooDb`` is a client to every file once a query on a model is sent through it.
    "a client's name": lambda texts: texts.update(
        {
            "src/other.ts": "export const u = () => fooDb.user.findMany();\n",
            "src/late.ts": "export const x = fooDb.post;\n",
        }
    ),
}


@pytest.mark.parametrize("edit", EDITS.values(), ids=EDITS.keys())
def test_an_edit_reads_again_what_it_moves(tmp_path: Path, edit: Callable[[Texts], None]) -> None:
    before = _after(REPO, tmp_path)
    assert before == _read(REPO)
    texts = dict(REPO)
    edit(texts)
    after = _read(texts)
    assert after[0] != before[0]
    assert _after(texts, tmp_path) == after
    # And back, from what that read left.
    assert _after(REPO, tmp_path) == before


def test_a_module_that_starts_to_re_export_is_followed(tmp_path: Path) -> None:
    """With two functions of the name, the import says which one a call is of."""
    twin = {**REPO, "src/twin.ts": "export function findPosts(x) { return x; }\n"}
    texts = {**twin, "src/index.ts": "export const nothing = 1;\n"}
    _after(texts, tmp_path)
    assert _read(texts)[0] != _read(twin)[0]
    assert _after(twin, tmp_path) == _read(twin)
    assert _after(REPO, tmp_path) == _read(REPO)


def test_an_answer_given_to_another_file_first_counts_for_this_one(tmp_path: Path) -> None:
    """Both files ask who calls ``findPosts``: the second hears what the first was told."""
    twin = """import { prisma } from './db';
export async function findPosts(where) { return prisma.post.findMany({ where }); }
"""
    texts = {**REPO, "src/zwin.ts": twin}
    texts["src/a.ts"] = texts["src/a.ts"].replace("./find", "./zwin")
    _after(texts, tmp_path)
    before = _read(texts)
    texts["src/a.ts"] = texts["src/a.ts"].replace("authorId: id", "id")
    after = _read(texts)
    moved = {site.file_path for site in set(before[0]) ^ set(after[0])}
    assert "src/zwin.ts" in moved
    assert _after(texts, tmp_path) == after


def test_a_failure_is_laid_on_the_file_a_full_read_lays_it_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader fails on ``x.ts``, once ``y.ts`` has a query to ask it for: ``y.ts`` is unread."""
    imported_from = prisma_queries._Reader._imported_from

    def failing(self, file, name, *seen):
        if file.path == "src/x.ts":
            raise RecursionError(name)
        return imported_from(self, file, name, *seen)

    monkeypatch.setattr(prisma_queries._Reader, "_imported_from", failing)
    query = "export const all = (prisma) => prisma.user.findMany();\n"
    texts = {
        "schema.prisma": SCHEMA,
        "src/x.ts": "import * as n from './y';\nn.list({ id: 1 });\n" + query,
        "src/y.ts": "export const y = 1;\n",
    }
    assert not _after(texts, tmp_path)[1]["unread"]
    texts["src/y.ts"] = "export function list(where) { return prisma.user.findMany({ where }); }\n"
    full = _read(texts)
    assert full[1]["unread"] == {"prisma": ["src/y.ts"]}
    assert _after(texts, tmp_path) == full


def test_a_read_without_a_grammar_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.ingestion.parser import grammars

    _after(REPO, tmp_path)
    texts = {**REPO, "src/raw.ts": REPO["src/raw.ts"] + "// a remark\n"}
    with monkeypatch.context() as patch:
        patch.setattr(grammars, "_get_language", lambda _tag: None)
        assert _after(texts, tmp_path) == _read(texts)
        (tmp_path / SITE_READS_FILENAME).unlink()
        assert _after(texts, tmp_path)[0] == []
    assert _after(REPO, tmp_path) == _read(REPO)


def test_a_chain_over_two_lines_is_read_as_before(tmp_path: Path) -> None:
    """A word in a comment does not make the file one with a query builder's chain."""
    texts = {**REPO, "src/chain.ts": "const q = db.orm\n  .public.User.all();\n"}
    found = _after(texts, tmp_path)
    texts["src/chain.ts"] += "// prisma\n"
    assert _after(texts, tmp_path)[0] == found[0] == _read(texts)[0]


def _files_read(monkeypatch: pytest.MonkeyPatch, texts: Texts, cache_dir: Path) -> set[str]:
    read: set[str] = set()
    sites = prisma_queries._Reader.sites
    with monkeypatch.context() as patch:
        patch.setattr(
            prisma_queries._Reader,
            "sites",
            lambda self, path, calls: read.add(path) or sites(self, path, calls),
        )
        _after(texts, cache_dir)
    return read


def test_only_what_an_edit_can_move_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert len(_files_read(monkeypatch, REPO, tmp_path)) > 2
    assert _files_read(monkeypatch, REPO, tmp_path) == set()
    texts = {**REPO, "src/a.ts": REPO["src/a.ts"] + "// a remark\n"}
    assert "src/find.ts" in _files_read(monkeypatch, texts, tmp_path)
    texts["src/raw.ts"] += "// a remark\n"
    assert _files_read(monkeypatch, texts, tmp_path) == {"src/raw.ts"}


def test_edits_in_a_row_leave_what_a_full_read_gives(tmp_path: Path) -> None:
    rnd = random.Random(7)
    words = ["findPosts", "firstPage", "prisma", "users", "COUNT_SQL", "where", "id", "title"]
    texts = dict(REPO)
    last = None
    moved = 0
    for turn in range(150):
        if turn % 15 == 0:
            texts = dict(REPO)
        path = rnd.choice(sorted(texts))
        lines = texts[path].splitlines(keepends=True)
        word = rnd.choice(words)
        kind = rnd.randrange(8)
        if kind == 0 and len(lines) > 1:
            del lines[rnd.randrange(len(lines))]
            texts[path] = "".join(lines)
        elif kind == 1:
            texts[path] = re.sub(rf"\b{word}\b", rnd.choice(words), texts[path], count=1)
        elif kind == 2 and path != "prisma/schema.prisma":
            texts[f"src/{rnd.choice('xyz')}.ts"] = texts.pop(path)
        elif kind == 3:
            texts[path] += f"{word}({{ where: {{ id: 1 }} }});\n"
        elif kind == 4:
            texts[path] += f"export function {word}(a) {{ return {{ where: {{ title: a }} }}; }}\n"
        elif kind == 5:
            texts[path] += f"export * from './{rnd.choice(['find', 'page', 'index', 'sql'])}';\n"
        elif kind == 6:
            texts[path] = texts[path][: len(texts[path]) * 3 // 4]
        else:
            texts[path] += "// a remark\n"
        full = _read(texts)
        assert _after(texts, tmp_path) == full, (turn, kind, path)
        moved += full[0] != last
        last = full[0]
    assert moved > 30


def test_a_read_that_leaves_a_file_out_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _after(REPO, tmp_path)
    stored = (tmp_path / SITE_READS_FILENAME).read_bytes()
    file_of = prisma_queries._Reader.file

    def failing(self, path):
        if path == "src/a.ts":
            raise ValueError("no")
        return file_of(self, path)

    texts = {**REPO, "src/a.ts": REPO["src/a.ts"] + "\n"}
    with monkeypatch.context() as patch:
        patch.setattr(prisma_queries._Reader, "file", failing)
        found, inputs = _after(texts, tmp_path)
        assert inputs["unread"] == {"prisma": ["src/a.ts"]}
        assert (found, inputs) == _read(texts)
    assert (tmp_path / SITE_READS_FILENAME).read_bytes() == stored
    assert _after(REPO, tmp_path) == before


@pytest.mark.parametrize("damage", [None, b"", b"not a pickle"])
def test_a_store_that_cannot_be_used_only_costs_time(tmp_path: Path, damage: bytes | None) -> None:
    full = _after(REPO, tmp_path)
    store = tmp_path / SITE_READS_FILENAME
    if damage is None:
        store.unlink()
    else:
        store.write_bytes(damage)
    assert _after(REPO, tmp_path) == full
    assert store.stat().st_size > 100


def test_without_an_index_folder_nothing_is_kept(tmp_path: Path) -> None:
    assert _after(REPO, tmp_path / "none") == _read(REPO)
    assert not (tmp_path / "none").exists()


def test_equal_sites_stand_in_one_order() -> None:
    """Two that differ only in what they filter on: the readers may give them either way."""
    from repowise.core.evidence.statement_join import Columns, StatementSite
    from repowise.core.workspace.statement_sites import _in_order

    def site(filters: Columns | None) -> StatementSite:
        return StatementSite("a.ts", 1, "sql", "table", "users", "select", "model", filters=filters)

    names = ["author", "body", "email", "id", "name", "price", "title", "views"]
    sites = [site(None), *(site(Columns(frozenset({name}))) for name in names)]
    assert _in_order(reversed(sites)) == _in_order([*sites, *sites]) == sites


def test_the_store_is_dropped_when_code_behind_a_site_changes() -> None:
    """Every module the Prisma reader imports counts in the fingerprint."""
    core = Path(repowise.core.__file__).parent
    imported = {"workspace/prisma_queries.py", "workspace/kept_sites.py"}
    # Its own imports, and those of the modules only it is read with.
    for module in ("prisma_queries", "prisma_models", "unread_files", "sql_text"):
        tree = ast.parse((core / f"workspace/{module}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            name = f"repowise.core.workspace.{node.module}" if node.level else node.module
            if name.startswith("repowise.core."):
                path = "/".join(name.split(".")[2:]) + ".py"
                assert (core / path).is_file(), name
                imported.add(path)
    assert imported - set(SITE_SOURCES) == set()
    assert all((core / source).is_file() for source in SITE_SOURCES)
