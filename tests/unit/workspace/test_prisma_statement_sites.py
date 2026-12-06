"""Prisma Client statement sites (TypeScript / JavaScript).

Statements are the text Prisma 5.22, 6.19 and 7.10 sent to PostgreSQL 15, as
``pg_stat_statements`` stored it (captured on a scratch database, one query
form at a time). Each case pins which function the join names, or that it
names none when the code leaves room for another sender.
"""

from __future__ import annotations

import re

from repowise.core.evidence.statement_join import match_statement, statement_shape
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
