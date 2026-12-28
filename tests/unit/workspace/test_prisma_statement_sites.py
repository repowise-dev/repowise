"""Prisma Client statement sites (TypeScript / JavaScript).

Statements are the text Prisma 5.22, 6.19 and 7.10 sent to PostgreSQL 15, as
``pg_stat_statements`` stored it (captured on a scratch database, one query
form at a time). Each case pins which function the join names, or that it
names none when the code leaves room for another sender.
"""

from __future__ import annotations

import re

import pytest

from repowise.core.evidence.statement_join import match_statement, statement_shape
from repowise.core.workspace import prisma_queries
from repowise.core.workspace.prisma_queries import read_prisma_sites
from repowise.core.workspace.statement_sites import attach_functions, read_sites

SCHEMA = """
datasource db {
  provider = "postgresql"
  url      = env("DATABASE_URL")
}

generator client {
  provider = "prisma-client-js"
}

model User {
  id        Int      @id @default(autoincrement())
  email     String   @unique
  name      String?  @map("full_name")
  createdAt DateTime @default(now()) @map("created_at")
  posts     Post[]
  profile   Profile?
  @@map("users")
}

model Post {
  id        Int     @id @default(autoincrement())
  title     String
  published Boolean @default(false)
  views     Int     @default(0)
  authorId  Int     @map("author_id")
  author    User    @relation(fields: [authorId], references: [id])
  tags      Tag[]
  @@map("posts")
}

model Profile {
  id     String  @id @default(uuid())
  bio    String?
  userId Int     @unique @map("user_id")
  user   User    @relation(fields: [userId], references: [id])
}

model Tag {
  id    Int    @id @default(autoincrement())
  name  String @unique
  posts Post[]
}
"""

_USERS = 'SELECT "public"."users"."id", "public"."users"."email", "public"."users"."full_name", "public"."users"."created_at" FROM "public"."users"'
_POSTS = 'SELECT "public"."posts"."id", "public"."posts"."title", "public"."posts"."published", "public"."posts"."views", "public"."posts"."author_id" FROM "public"."posts"'
FIND_ALL = f"{_USERS} WHERE $2=$3 OFFSET $1"
FIND_ALL_V5 = f"{_USERS} WHERE 1=1 OFFSET $1"
FIND_BY_EMAIL = f'{_USERS} WHERE "public"."users"."email" = $1 OFFSET $2'
FIND_UNIQUE = f'{_USERS} WHERE ("public"."users"."id" = $1 AND $4=$5) LIMIT $2 OFFSET $3'
POSTS_OF = f'{_POSTS} WHERE ("public"."posts"."author_id" = $1 AND "public"."posts"."published" = $2) OFFSET $3'
POSTS_LOAD = f'{_POSTS} WHERE "public"."posts"."author_id" IN ($1) OFFSET $2'
SELECT_TWO = 'SELECT "public"."users"."id", "public"."users"."email" FROM "public"."users" WHERE $2=$3 OFFSET $1'
COUNT = 'SELECT COUNT(*) AS "_count$_all" FROM (SELECT "public"."posts"."id" FROM "public"."posts" WHERE "public"."posts"."author_id" = $1 OFFSET $2) AS "sub"'
AGGREGATE = 'SELECT SUM("views") AS "_sum$views", AVG("views") AS "_avg$views" FROM (SELECT "public"."posts"."views" FROM "public"."posts" WHERE "public"."posts"."published" = $1 OFFSET $2) AS "sub"'
GROUP_BY = 'SELECT COUNT(*) AS "_count$_all", SUM("public"."posts"."views") AS "_sum$views", "public"."posts"."author_id" FROM "public"."posts" WHERE $2=$3 GROUP BY "public"."posts"."author_id" OFFSET $1'
INSERT_USER = 'INSERT INTO "public"."users" ("email","full_name","created_at") VALUES ($1,$2,$3) RETURNING "public"."users"."id", "public"."users"."email", "public"."users"."full_name", "public"."users"."created_at"'
INSERT_POSTS = 'INSERT INTO "public"."posts" ("title","published","views","author_id") VALUES ($1,$2,$3,$4), ($5,$6,$7,$8)'
UPDATE_POST = 'UPDATE "public"."posts" SET "title" = $1 WHERE ("public"."posts"."id" = $2 AND $3=$4) RETURNING "public"."posts"."id", "public"."posts"."title", "public"."posts"."published", "public"."posts"."views", "public"."posts"."author_id"'
DELETE_TAG = 'DELETE FROM "public"."Tag" WHERE "public"."Tag"."name" = $1'
M2M_JOIN_V5 = 'SELECT "public"."_PostToTag"."A", "public"."_PostToTag"."B" FROM "public"."_PostToTag" WHERE "public"."_PostToTag"."A" IN ($1)'
M2M_TAGS_V5 = 'SELECT "public"."Tag"."id", "public"."Tag"."name" FROM "public"."Tag" WHERE "public"."Tag"."id" IN ($1) OFFSET $2'
M2M_TAGS_V7 = 'SELECT "public"."Tag"."id", "public"."Tag"."name", "t0"."A" AS "PostToTag@Post" FROM "public"."Tag" INNER JOIN "public"."_PostToTag" AS "t0" ON "t0"."B" = "public"."Tag"."id" WHERE ($3=$4 AND "t0"."A" IN ($1)) OFFSET $2'
RAW = "SELECT id, title FROM posts WHERE author_id = $1"

_FN_RE = re.compile(
    r"^(?:export\s+)?(?:async\s+)?function\s+(\w+)|^(?:export\s+)?const\s+(\w+)\s*="
)


def _spans(texts: dict[str, str]) -> dict[str, list[tuple[int, int, str]]]:
    """Top-level functions, each to the line before the next one."""
    spans: dict[str, list[tuple[int, int, str]]] = {}
    for path, text in texts.items():
        if not path.endswith(".ts"):
            continue
        lines = text.splitlines()
        heads = [
            (i + 1, m.group(1) or m.group(2))
            for i, line in enumerate(lines)
            if (m := _FN_RE.match(line))
        ]
        for k, (start, name) in enumerate(heads):
            end = heads[k + 1][0] - 1 if k + 1 < len(heads) else len(lines)
            spans.setdefault(path, []).append((start, end, f"{path}::{name}"))
    return spans


def _issuer(
    code: str | dict[str, str], statement: str, schema: str = SCHEMA
) -> tuple[str | None, str | None]:
    texts = {"src/q.ts": code} if isinstance(code, str) else dict(code)
    texts["prisma/schema.prisma"] = schema
    sites = attach_functions(read_sites(texts), _spans(texts))
    match = match_statement(statement_shape(statement), sites)
    return match.issuer, match.symbol_id


def _named(code: str | dict[str, str], statement: str, **kw: str) -> str | None:
    issuer, symbol = _issuer(code, statement, **kw)
    return symbol if issuer == "function" else issuer


LIST_AND_FIND = """
import { prisma } from './db';
export async function listUsers() {
  return prisma.user.findMany();
}
export async function byEmail(email: string) {
  return prisma.user.findMany({ where: { email } });
}
export async function postsOf(authorId: number) {
  return prisma.post.findMany({ where: { authorId, published: false } });
}
"""


def test_a_find_names_the_function_whose_filter_it_tests() -> None:
    assert _named(LIST_AND_FIND, FIND_BY_EMAIL) == "src/q.ts::byEmail"
    assert _named(LIST_AND_FIND, POSTS_OF) == "src/q.ts::postsOf"


def test_a_find_with_no_filter_of_its_own_stays_open_while_another_could_send_it() -> None:
    # byEmail's email filter drops out when its value is undefined at run time.
    assert _named(LIST_AND_FIND, FIND_ALL) == "ambiguous"
    assert _named(LIST_AND_FIND, FIND_ALL_V5) == "ambiguous"


def test_a_select_narrows_the_columns() -> None:
    code = (
        LIST_AND_FIND
        + """
export async function emails() {
  return prisma.user.findMany({ select: { id: true, email: true } });
}
"""
    )
    assert _named(code, SELECT_TWO) == "src/q.ts::emails"


def test_a_count_and_an_aggregate_read_through_their_subquery() -> None:
    code = """
export async function posts(authorId: number) {
  return prisma.post.findMany({ where: { authorId } });
}
export async function countPosts(authorId: number) {
  return prisma.post.count({ where: { authorId } });
}
export async function viewSums() {
  return prisma.post.aggregate({ _sum: { views: true }, _avg: { views: true }, where: { published: false } });
}
export async function byAuthor() {
  return prisma.post.groupBy({ by: ['authorId'], _count: { _all: true }, _sum: { views: true } });
}
"""
    assert _named(code, COUNT) == "src/q.ts::countPosts"
    assert _named(code, AGGREGATE) == "src/q.ts::viewSums"
    assert _named(code, GROUP_BY) == "src/q.ts::byAuthor"


def test_an_include_loads_its_relation_in_the_same_function() -> None:
    code = """
export async function withPosts() {
  return prisma.user.findMany({ include: { posts: true } });
}
"""
    assert _named(code, POSTS_LOAD) == "src/q.ts::withPosts"
    other = (
        code
        + """
export async function postsOf(authorId: number) {
  return prisma.post.findMany({ where: { authorId } });
}
"""
    )
    # A find by the same key could send that text too.
    assert _named(other, POSTS_LOAD) == "ambiguous"


def test_a_many_to_many_include_reads_the_join_table_in_every_version() -> None:
    code = """
export async function tagged() {
  return prisma.post.findMany({ include: { tags: true } });
}
"""
    assert _named(code, M2M_JOIN_V5) == "src/q.ts::tagged"
    assert _named(code, M2M_TAGS_V5) == "src/q.ts::tagged"
    assert _named(code, M2M_TAGS_V7) == "src/q.ts::tagged"


def test_writes_carry_their_columns_and_the_defaults_prisma_fills() -> None:
    code = """
export async function signUp(email: string) {
  return prisma.user.create({ data: { email, name: 'A' } });
}
export async function bulk(authorId: number) {
  return prisma.post.createMany({ data: [{ title: 'a', authorId }, { title: 'b', authorId }] });
}
export async function rename(id: number, title: string) {
  return prisma.post.update({ where: { id }, data: { title } });
}
export async function dropTag(name: string) {
  return prisma.tag.deleteMany({ where: { name } });
}
"""
    assert _named(code, INSERT_USER) == "src/q.ts::signUp"
    assert _named(code, INSERT_POSTS) == "src/q.ts::bulk"
    assert _named(code, UPDATE_POST) == "src/q.ts::rename"
    assert _named(code, DELETE_TAG) == "src/q.ts::dropTag"


def test_arguments_held_in_a_parameter_are_read_at_each_caller() -> None:
    code = """
function findUser(criteria: any) {
  return prisma.user.findUnique(criteria);
}
export async function getUser(id: number) {
  return findUser({ where: { id }, select: { id: true, email: true } });
}
"""
    assert (
        _named(
            code,
            SELECT_TWO.replace(
                "WHERE $2=$3 OFFSET $1",
                'WHERE ("public"."users"."id" = $1 AND $4=$5) LIMIT $2 OFFSET $3',
            ),
        )
        == "src/q.ts::findUser"
    )
    # The plain find-by-id text is not one findUser's callers send.
    assert _named(code, FIND_UNIQUE) is None


def test_a_model_held_in_a_parameter_is_read_at_each_caller() -> None:
    files = {
        "src/lib/db.ts": """
const client = new PrismaClient();
export async function paged(model: string, criteria: any) {
  return client[model].findMany({ ...criteria, take: 20 });
}
export async function other() {
  return client.post.findMany({ where: { published: true } });
}
""",
        "src/q.ts": """
import { paged } from './lib/db';
export async function emails() {
  return paged('user', { where: { email: 'a' } });
}
""",
    }
    assert _named(files, FIND_BY_EMAIL) == "src/lib/db.ts::paged"
    # One run of the helper reads one caller's model, so its sites say who chose it.
    vias = {s.line: s.via for s in read_sites({**files, "prisma/schema.prisma": SCHEMA})}
    assert vias == {4: "passed", 7: "model"}


def test_a_model_the_function_names_itself_is_not_passed() -> None:
    code = """
const client = new PrismaClient();
export async function all() {
  await client.post.findMany({});
  const model = 'user';
  return client[model].findMany({});
}
"""
    files = {"src/q.ts": code, "prisma/schema.prisma": SCHEMA}
    assert {(s.name, s.via) for s in read_sites(files)} == {("posts", "model"), ("users", "model")}


def test_an_include_the_reader_cannot_see_keeps_every_reachable_read_open() -> None:
    code = """
export async function withAnything(include: any) {
  return prisma.user.findMany({ include });
}
export const handlers = { withAnything };
export async function postsOf(authorId: number) {
  return prisma.post.findMany({ where: { authorId, published: false } });
}
"""
    assert _named(code, POSTS_OF) == "ambiguous"


def test_data_the_reader_cannot_see_keeps_reachable_writes_open_but_not_reads() -> None:
    code = """
export async function update(id: number, body: any) {
  return prisma.user.update({ where: { id }, data: { ...body } });
}
export const handlers = { update };
export async function bulk(authorId: number) {
  return prisma.post.createMany({ data: [{ title: 'a', authorId }, { title: 'b', authorId }] });
}
export async function postsOf(authorId: number) {
  return prisma.post.findMany({ where: { authorId, published: false } });
}
"""
    assert _named(code, INSERT_POSTS) == "ambiguous"
    assert _named(code, POSTS_OF) == "src/q.ts::postsOf"


def test_a_delegate_handed_on_keeps_its_tables_open() -> None:
    code = """
export async function byEmail(email: string) {
  return prisma.user.findMany({ where: { email } });
}
export function repo() {
  return paginate(prisma.user);
}
"""
    assert _named(code, FIND_BY_EMAIL) == "ambiguous"


def test_a_property_of_another_object_named_like_a_model_is_no_delegate() -> None:
    code = """
export async function byEmail(email: string) {
  return prisma.user.findMany({ where: { email } });
}
export function who(session: any) {
  return audit(session.user);
}
"""
    assert _named(code, FIND_BY_EMAIL) == "src/q.ts::byEmail"


def test_a_helper_nothing_names_sends_nothing() -> None:
    code = """
async function unused(criteria: any) {
  return prisma.user.findMany(criteria);
}
export async function byEmail(email: string) {
  return prisma.user.findMany({ where: { email } });
}
"""
    assert _named(code, FIND_BY_EMAIL) == "src/q.ts::byEmail"
    exported = (
        code.replace("async function unused", "export async function unused")
        + "export const api = { unused };\n"
    )
    assert _named(exported, FIND_BY_EMAIL) == "ambiguous"


def test_relation_mode_prisma_deletes_read_the_rows_that_reference_them() -> None:
    schema = SCHEMA.replace(
        'url      = env("DATABASE_URL")',
        'url      = env("DATABASE_URL")\n  relationMode = "prisma"',
    )
    code = """
export async function removeUser(id: number) {
  return prisma.user.delete({ where: { id } });
}
export async function postsOf(authorId: number) {
  return prisma.post.findMany({ where: { authorId, published: false } });
}
"""
    children = 'SELECT "public"."posts"."id", "public"."posts"."author_id" FROM "public"."posts" WHERE ($3=$4 AND "public"."posts"."author_id" IN ($1)) OFFSET $2'
    assert _named(code, children, schema=schema) == "src/q.ts::removeUser"
    assert _named(code, POSTS_OF, schema=schema) == "src/q.ts::postsOf"


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        ("create({ data: { title: 't', authorId: 1 } })", {("insert", "posts")}),
        ("createMany({ data: [{ title: 't', authorId: 1 }] })", {("insert", "posts")}),
        (
            "create({ data: { title: 't', author: { connect: { id: 1 } } } })",
            {("insert", "posts"), ("select", "users")},
        ),
        (
            "update({ where: { id: 1 }, data: { title: 't' } })",
            {("update", "posts"), ("select", "posts"), ("select", "users"), ("select", "tag")},
        ),
        (
            "upsert({ where: { id: 1 }, create: { title: 't', authorId: 1 }, update: {} })",
            {
                ("insert", "posts"),
                ("update", "posts"),
                ("select", "posts"),
                ("select", "users"),
                ("select", "tag"),
            },
        ),
    ],
    ids=["create", "createMany", "create-connect", "update", "upsert"],
)
def test_relation_mode_prisma_creates_read_no_related_rows(
    call: str, expected: set[tuple[str, str]]
) -> None:
    schema = SCHEMA.replace(
        'url      = env("DATABASE_URL")',
        'url      = env("DATABASE_URL")\n  relationMode = "prisma"',
    )
    code = f"export async function write(prisma) {{\n  await prisma.post.{call};\n}}\n"
    sites = read_prisma_sites({"schema.prisma": schema, "src/q.ts": code})
    assert {(s.verb, s.name) for s in sites} == expected


def test_raw_queries_are_literal_sql_sites() -> None:
    code = """
export async function raw(id: number) {
  return prisma.$queryRaw`SELECT id, title FROM posts WHERE author_id = ${id}`;
}
export async function steps(n: number) {
  return [1, 2].map((i) => `select ${i} as level, count(*) as count from level${i}`).join(' union ');
}
"""
    assert _named(code, RAW) == "src/q.ts::raw"
    # A table glued to an interpolation no model's table starts with (a CTE) is none of them.
    assert _named(code, FIND_BY_EMAIL) is None


def test_without_a_schema_typescript_issues_nothing() -> None:
    texts = {"src/q.ts": LIST_AND_FIND}
    assert read_sites(texts) == []


def test_a_node_cron_job_is_no_database_schedule() -> None:
    code = LIST_AND_FIND + "\ncron.schedule('*/5 * * * *', async () => { await run(); });\n"
    assert _named(code, FIND_BY_EMAIL) == "src/q.ts::byEmail"


def test_a_select_always_reads_the_id() -> None:
    code = """
export async function emailOf(id: number) {
  return prisma.user.findUnique({ where: { id }, select: { email: true } });
}
"""
    statement = 'SELECT "public"."users"."id", "public"."users"."email" FROM "public"."users" WHERE ("public"."users"."id" = $1 AND $4=$5) LIMIT $2 OFFSET $3'
    assert _named(code, statement) == "src/q.ts::emailOf"


def test_sql_with_quoted_aliases_is_read_and_clickhouse_sql_is_not() -> None:
    code = """
export async function sessions(websiteId: string) {
  return rawQuery(
    `select session.session_id as "id", session.browser from session where session.website_id = {{websiteId::uuid}}`,
    { websiteId },
  );
}
export async function clickhouseSessions(websiteId: string) {
  return rawQuery(
    `select session_id as "id", browser from session where website_id = {websiteId:UUID}`,
    { websiteId },
  );
}
"""
    statement = 'select session.session_id as "id", session.browser from session where session.website_id = $1::uuid'
    assert _named(code, statement) == "src/q.ts::sessions"


BY_EMAIL = """
export async function byEmail(email: string) {
  return prisma.user.findMany({ where: { email } });
}
"""


def test_an_exported_function_no_code_calls_may_still_send() -> None:
    # A framework runs a route handler; its arguments are unknown.
    code = (
        BY_EMAIL
        + """
export async function GET(req: any) {
  return prisma.user.findMany({ where: req.query });
}
"""
    )
    assert _named(code, FIND_BY_EMAIL) == "ambiguous"


def test_a_parameter_default_is_what_a_call_without_it_sends() -> None:
    code = """
function list(where = { email: 'x' }) {
  return prisma.user.findMany({ where });
}
export async function all() {
  return list();
}
export async function c(name: string) {
  return prisma.user.findMany({ where: { name } });
}
"""
    assert _named(code, FIND_BY_EMAIL) == "src/q.ts::list"


def test_a_destructured_parameter_shadows_a_module_constant() -> None:
    code = (
        """
const where = {};
export async function list({ where }: any) {
  return prisma.user.findMany({ where });
}
export const handlers = { list };
"""
        + BY_EMAIL
    )
    assert _named(code, FIND_BY_EMAIL) == "ambiguous"


def test_a_where_built_in_place_stays_open() -> None:
    code = """
export async function search(email?: string) {
  const conds: any[] = [];
  if (email) conds.push({ email });
  return prisma.user.findMany({ where: { AND: conds } });
}
export const handlers = { search };
""" + BY_EMAIL.replace("byEmail", "other")
    assert _named(code, FIND_BY_EMAIL) == "ambiguous"


def test_the_declaration_in_the_block_that_reads_it_counts() -> None:
    code = (
        """
export async function pick(a: boolean) {
  if (a) {
    const where = { email: 'x' };
    return where;
  } else {
    const where = { name: 'y' };
    return prisma.user.findMany({ where });
  }
}
"""
        + BY_EMAIL
    )
    assert _named(code, FIND_BY_EMAIL) == "src/q.ts::byEmail"


def test_an_aliased_import_and_a_reference_are_callers_too() -> None:
    files = {
        "src/lib.ts": """
export function query(args: any) {
  return prisma.user.findMany(args);
}
export async function byId(id: number) {
  return query({ where: { id } });
}
""",
        "src/q.ts": """
import { query as run } from './lib';
export async function byEmail(email: string) {
  return run({ where: { email } });
}
""",
        "src/other.ts": BY_EMAIL.replace("byEmail", "direct"),
    }
    assert _named(files, FIND_BY_EMAIL) == "ambiguous"
    files["src/q.ts"] = "import { query } from './lib';\nexport const handlers = [query];\n"
    assert _named(files, FIND_BY_EMAIL) == "ambiguous"


def test_a_destructured_delegate_or_one_handed_on_elsewhere_stays_open() -> None:
    destructured = (
        BY_EMAIL
        + """
export async function list() {
  const { user } = prisma;
  return user.findMany();
}
"""
    )
    assert _named(destructured, FIND_BY_EMAIL) == "ambiguous"
    files = {"src/q.ts": BY_EMAIL, "src/repo.ts": "export const users = prisma.user;\n"}
    assert _named(files, FIND_BY_EMAIL) == "ambiguous"


def test_a_client_extension_with_a_query_component_leaves_columns_and_filters_unread() -> None:
    files = {
        "src/q.ts": BY_EMAIL
        + """
export async function all() {
  return prisma.user.findMany();
}
""",
        "src/db.ts": "export const prisma = base.$extends({ query: { $allModels: { findMany: softDelete } } });\n",
    }
    assert _named(files, FIND_BY_EMAIL) == "ambiguous"
    files["src/db.ts"] = "export const prisma = base.$extends(readReplicas({ url: x }));\n"
    assert _named(files, FIND_BY_EMAIL) == "src/q.ts::byEmail"


def test_an_undefined_select_key_is_not_selected() -> None:
    code = """
export async function emails() {
  return prisma.user.findMany({ select: { id: true, email: true, name: undefined } });
}
"""
    assert _named(code, SELECT_TWO) == "src/q.ts::emails"


def test_sql_held_in_a_module_constant_is_a_site_where_it_is_read() -> None:
    code = """
const POSTS_BY_AUTHOR = 'SELECT id, title FROM posts WHERE author_id = $1';
export async function raw(id: number) {
  return prisma.$queryRawUnsafe(POSTS_BY_AUTHOR, id);
}
export async function other(id: number) {
  return prisma.$queryRaw`SELECT id, title FROM posts WHERE author_id = ${id}`;
}
"""
    assert _named(code, RAW) == "ambiguous"


def _sites_with(header: str) -> list[tuple[str, str]]:
    """The sites when a file with *header* on top reads the constant ``Q`` and sends a query."""
    files = {
        "prisma/schema.prisma": SCHEMA,
        "src/sql.ts": "export const Q = 'SELECT id, title FROM posts WHERE author_id = $1';\n",
        "src/run.ts": header
        + "export async function go(id: number) {\n  return run(Q, id);\n}\n"
        + BY_EMAIL,
    }
    return [(s.file_path, s.via) for s in read_sites(files)]


def test_a_name_destructured_from_itself_costs_its_file_no_site() -> None:
    assert _sites_with("const { Q } = Q;\n") == [("src/run.ts", "model")]


def test_names_destructured_from_each_other_cost_their_file_no_site() -> None:
    assert _sites_with("const { Q } = a;\nconst { a } = Q;\n") == [("src/run.ts", "model")]
    # The loop may start after a step: Q, a, b, a again.
    late = "const { Q } = a;\nconst { a } = b;\nconst { b } = a;\n"
    assert _sites_with(late) == [("src/run.ts", "model")]


def test_a_name_destructured_from_itself_leaves_a_helper_its_known_callers() -> None:
    files = {
        "src/db.ts": """
export async function listed(criteria: any) {
  return prisma.user.findMany(criteria);
}
""",
        "src/q.ts": """
import { listed } from './db';
export async function byEmail(email: string) {
  return listed({ where: { email } });
}
""",
        "src/run.ts": """
const { store } = store;
export async function all() {
  return store.listed({});
}
""",
    }
    assert _named(files, FIND_BY_EMAIL) == "src/db.ts::listed"


def test_a_constant_destructured_from_an_import_is_a_site_where_it_is_read() -> None:
    both = [("src/run.ts", "constant"), ("src/run.ts", "model")]
    assert _sites_with("import sql from './sql';\nconst { Q } = sql;\n") == both
    two_steps = "import lib from './sql';\nconst { sql } = lib;\nconst { Q } = sql;\n"
    assert _sites_with(two_steps) == both


def test_an_exported_helper_only_tests_call_sends_nothing() -> None:
    files = {
        "src/queries/user.ts": """
export async function findUserBy(criteria: any) {
  return prisma.user.findMany(criteria);
}
""",
        "src/q.ts": BY_EMAIL,
    }
    assert _named(files, FIND_BY_EMAIL) == "src/q.ts::byEmail"
    files["src/app/api/users/route.ts"] = files.pop("src/queries/user.ts")
    assert _named(files, FIND_BY_EMAIL) == "ambiguous"


def test_a_prisma_8_query_chain_keeps_its_tables_open() -> None:
    # Prisma 8.0.0-rc.40: one statement per read, columns aliased, no OFFSET.
    v8 = (
        'SELECT "User"."id" AS "id", "User"."email" AS "email" FROM "public"."users" '
        'WHERE "User"."full_name" = $1 LIMIT $2'
    )
    code = """
export async function names() {
  return db.orm.public.User.select('id', 'email').where({ name: 'A' }).limit(10).all();
}
export async function raw() {
  return prisma.$queryRawUnsafe('SELECT "User"."id" AS "id", "User"."email" AS "email" FROM "public"."users" WHERE "User"."full_name" = $1 LIMIT $2');
}
"""
    assert _named(code, v8) == "ambiguous"


def test_a_name_with_an_escape_is_read_as_the_source_writes_it() -> None:
    # JavaScript takes both spellings for one name; the reader compares them as
    # written, so it follows the same spelling and never the other one.
    plain, escaped = "caf\u00e9", "caf\\u00e9"

    def sites(declared: str, used: str) -> list[tuple[str, int, str, list[str]]]:
        files = {
            "prisma/schema.prisma": SCHEMA,
            "src/db.ts": f"""
export async function {declared}(criteria: any) {{
  return prisma.user.findMany(criteria);
}}
""",
            "src/alias.ts": f"""
import {{ {used} as listed }} from './db';
export async function aliased() {{
  return listed({{ where: {{ email: 'a' }} }});
}}
""",
            "src/caller.ts": f"""
import {{ {used} }} from './db';
export async function called() {{
  return {used}({{ where: {{ name: 'a' }} }});
}}
""",
            "src/declared.ts": f"""
export async function local() {{
  const {declared}Args = {{ where: {{ published: true }} }};
  {used}Args.take = 5;
  return prisma.post.findMany({used}Args);
}}
""",
            "src/constant.ts": f"""
const PLAIN_SQL = 'SELECT id FROM posts';
const {declared}_SQL = 'SELECT id, title FROM posts WHERE author_id = $1';
export async function raw(id: number) {{
  return run({used}_SQL, id);
}}
""",
        }
        return sorted(
            (s.file_path, s.line, s.via, sorted(s.filters.optional if s.filters else ()))
            for s in read_sites(files)
        )

    for name in (plain, escaped):
        assert sites(name, name) == [
            ("src/constant.ts", 5, "constant", []),
            ("src/db.ts", 3, "model", ["?", "email"]),
            ("src/db.ts", 3, "model", ["?", "full_name"]),
            ("src/declared.ts", 5, "model", ["?", "published"]),
        ]
    assert sites(plain, escaped) == []
    assert sites(escaped, plain) == []


@pytest.mark.parametrize(
    "literal",
    [
        "'SELECT id FROM posts'",
        "`\n  ( insert into posts (id) values (1)`",
        "`UPDATE\tposts SET views = ${n}`",
        "`\u017felect id from posts`",
        '"\u0131n\u017fert into posts (id) values (1)"',
    ],
)
def test_a_sql_text_is_found_from_the_word_it_starts_with(
    monkeypatch: pytest.MonkeyPatch, literal: str
) -> None:
    files = {
        "prisma/schema.prisma": SCHEMA,
        "src/raw.ts": f"import {{ PrismaClient }} from '@prisma/client';\n"
        f"export function f(db, n) {{ return db.query({literal}); }}\n",
    }
    found = read_sites(files)
    assert [s.name for s in found] == ["posts"]
    monkeypatch.setattr(prisma_queries._File, "sql_literals", prisma_queries._File.walk)
    assert read_sites(files) == found


def test_the_children_that_hold_a_place_are_those_a_look_at_each_finds() -> None:
    items = ", ".join(f"/* c{i} */ x{i % 7}" for i in range(60))
    file = prisma_queries._File("a.ts", f"f([{items}]); const é = [{items}, x1x];")
    for name in ("x1", "x6", "c3", "f"):
        starts = file.starts((name,), file.root)
        assert starts
        for node in file.walk():
            assert prisma_queries._children_holding(node, starts) == [
                c for c in node.named_children if any(c.start_byte <= s < c.end_byte for s in starts)
            ]
