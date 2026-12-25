"""Drizzle query statement sites in TypeScript and JavaScript."""

from __future__ import annotations

from pathlib import Path

from repowise.core.workspace.statement_sites import _repo_texts, _touches, read_sites

SCHEMA = (
    "import { pgTable, text } from 'drizzle-orm/pg-core';\n\n"
    "export const ordersTable = pgTable('orders', { id: text('id').primaryKey() });\n"
)

SAME_FILE = """import { pgTable, text } from 'drizzle-orm/pg-core';

export const ordersTable = pgTable('orders', { id: text('id').primaryKey() });
export async function findOrder(db) { return db.select().from(ordersTable); }
export async function addOrder(db) { return db.insert(ordersTable).values({}); }
export async function changeOrder(db) { return db.update(ordersTable).set({}); }
export async function removeOrder(db) { return db.delete(ordersTable); }
"""


def _sites(texts: dict[str, str]) -> list[tuple[str | None, str | None, str, int, str]]:
    return [
        (site.verb, site.name, site.file_path, site.line, site.via) for site in read_sites(texts)
    ]


def test_four_verbs_and_a_table_in_the_same_file() -> None:
    assert _sites({"src/orders.ts": SAME_FILE}) == [
        ("select", "orders", "src/orders.ts", 4, "model"),
        ("insert", "orders", "src/orders.ts", 5, "model"),
        ("update", "orders", "src/orders.ts", 6, "model"),
        ("delete", "orders", "src/orders.ts", 7, "model"),
    ]


def test_imported_aliased_and_reexported_tables() -> None:
    query = """import { orders as current } from './barrel';

export async function removeOrder(db) {
  return db.delete(current);
}
"""
    texts = {
        "src/schema.ts": SCHEMA,
        "src/barrel.ts": "export { ordersTable as orders } from './schema';\n",
        "src/orders.ts": query,
    }
    assert _sites(texts) == [("delete", "orders", "src/orders.ts", 4, "model")]


def test_namespace_import() -> None:
    query = """import * as schema from './schema';

export async function findOrder(db) {
  return db.select().from(schema.ordersTable);
}
"""
    texts = {"src/schema.ts": SCHEMA, "src/orders.ts": query}
    assert _sites(texts) == [("select", "orders", "src/orders.ts", 4, "model")]


def test_chains_over_several_lines() -> None:
    query = """import { ordersTable } from './schema';

export async function findOrder(db) {
  return db
    .select()
    .from(ordersTable);
}

export async function addOrder(db) {
  return db
    .insert(ordersTable)
    .values({});
}
"""
    texts = {"src/schema.ts": SCHEMA, "src/orders.ts": query}
    assert _sites(texts) == [
        ("select", "orders", "src/orders.ts", 6, "model"),
        ("insert", "orders", "src/orders.ts", 11, "model"),
    ]


def test_unrelated_calls_subqueries_and_shadowing_give_nothing() -> None:
    query = """import { ordersTable } from './schema';

const map = new Map();

export function fromArray() { return Array.from(ordersTable); }
export function fromMap() { map.delete(ordersTable); }
export function fromSubquery(db) {
  const subquery = db.select({ id: ordersTable.id });
  return db.select().from(subquery);
}
export function shadowed(ordersTable) { return db.delete(ordersTable); }
"""
    texts = {"src/schema.ts": SCHEMA, "src/orders.ts": query}
    assert read_sites(texts) == []


def test_a_name_leading_to_two_tables_gives_nothing() -> None:
    texts = {
        "src/a.ts": "export const ordersTable = pgTable('orders', {});\n",
        "src/b.ts": "export const ordersTable = pgTable('refunds', {});\n",
        "src/barrel.ts": "export * from './a';\nexport * from './b';\n",
        "src/q.ts": (
            "import { ordersTable } from './barrel';\n"
            "export function remove(db) { return db.delete(ordersTable); }\n"
        ),
    }
    assert read_sites(texts) == []


def test_schema_qualified_table() -> None:
    texts = {
        "src/schema.ts": (
            "import { pgSchema, text } from 'drizzle-orm/pg-core';\n"
            "export const auth = pgSchema('auth');\n"
            "export const users = auth.table('users', { id: text('id') });\n"
        ),
        "src/q.ts": (
            "import { users } from './schema';\n"
            "export function load(db) { return db.select().from(users); }\n"
        ),
    }
    sites = read_sites(texts)
    assert len(sites) == 1
    assert (sites[0].verb, sites[0].name, sites[0].schema) == ("select", "users", "auth")


def test_checkout_with_drizzle_and_incremental_changes(tmp_path: Path) -> None:
    (tmp_path / "schema.ts").write_text(SCHEMA)
    (tmp_path / "orders.ts").write_text(
        "import { ordersTable } from './schema';\n"
        "export function remove(db) { return db.delete(ordersTable); }\n"
    )
    inputs: dict[str, list[str]] = {}
    sites = read_sites(_repo_texts(tmp_path), inputs)
    assert [(s.verb, s.name, s.file_path) for s in sites] == [("delete", "orders", "orders.ts")]
    assert _touches(tmp_path, ["schema.ts"], inputs)
    assert _touches(tmp_path, ["orders.ts"], inputs)
    (tmp_path / "new.ts").write_text(
        "export function find(db) { return db.select().from(ordersTable); }\n"
    )
    assert _touches(tmp_path, ["new.ts"], inputs)
    (tmp_path / "plain.ts").write_text("export const x = 1;\n")
    assert not _touches(tmp_path, ["plain.ts"], inputs)
    (tmp_path / "more.ts").write_text("export const x = pgTable('x', {});\n")
    assert _touches(tmp_path, ["more.ts"], {})


def test_select_distinct_queries_are_linked() -> None:
    texts = {
        "src/schema.ts": SCHEMA,
        "src/orders.ts": (
            "import { ordersTable } from './schema';\n"
            "export function distinctIds(db) { return db.selectDistinct().from(ordersTable); }\n"
            "export function distinctOn(db) { return db.selectDistinctOn([ordersTable.id]).from(ordersTable); }\n"
        ),
    }
    sites = read_sites(texts)
    assert [(s.verb, s.name) for s in sites] == [("select", "orders"), ("select", "orders")]


def test_module_match_respects_path_segment_boundary() -> None:
    texts = {
        "src/xdb/index.ts": "export const ordersTable = pgTable('orders', {});\n",
        "src/orders.ts": (
            "import { ordersTable } from '@/db';\n"
            "export function remove(db) { return db.delete(ordersTable); }\n"
        ),
    }
    assert read_sites(texts) == []


def test_renamed_object_pattern_shadows_table_import() -> None:
    texts = {
        "src/schema.ts": SCHEMA,
        "src/orders.ts": (
            "import { ordersTable } from './schema';\n"
            "export const f = ({ id: ordersTable }) => db.delete(ordersTable);\n"
        ),
    }
    assert read_sites(texts) == []


def test_star_reexport_does_not_forward_default_export() -> None:
    texts = {
        "src/orders.ts": "export default pgTable('orders', {});\n",
        "src/index.ts": "export * from './orders';\n",
        "src/q.ts": (
            "import orders from './index';\n"
            "export function remove(db) { return db.delete(orders); }\n"
        ),
    }
    assert read_sites(texts) == []


def test_member_expression_collection_receivers_give_nothing() -> None:
    query = """import { ordersTable } from './schema';

class SeenStore {
  private seen = new Set<string>();
  clear() { return this.seen.delete(ordersTable); }
}
"""
    texts = {"src/schema.ts": SCHEMA, "src/orders.ts": query}
    assert read_sites(texts) == []


def test_member_expression_drizzle_handles_are_linked() -> None:
    query = """import { drizzle, NodePgDatabase } from 'drizzle-orm/node-postgres';
import { ordersTable } from './schema';

class Store {
  private seen = new Set<string>();
  private db: NodePgDatabase;
  constructor(private tx: NodePgDatabase) {}
  clearSeen() { return this.seen.delete(ordersTable); }
  remove() { return this.db.delete(ordersTable); }
  removeTx() { return this.tx.delete(ordersTable); }
}
export function untypedHandle(deps) { return deps.db.delete(ordersTable); }
export function factoryHandle() { return getDb().delete(ordersTable); }
export function contextHandle(ctx) { return ctx.db.delete(ordersTable); }
export function objectHandle(obj) { return obj.db.delete(ordersTable); }
"""
    texts = {"src/schema.ts": SCHEMA, "src/orders.ts": query}
    assert _sites(texts) == [
        ("delete", "orders", "src/orders.ts", 9, "model"),
        ("delete", "orders", "src/orders.ts", 10, "model"),
        ("delete", "orders", "src/orders.ts", 12, "model"),
        ("delete", "orders", "src/orders.ts", 13, "model"),
        ("delete", "orders", "src/orders.ts", 14, "model"),
        ("delete", "orders", "src/orders.ts", 15, "model"),
    ]
