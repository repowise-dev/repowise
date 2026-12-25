"""A table's row names every function of the file that uses the table."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.workspace.contract_places import PLACES_KEY, rows_by_function
from repowise.core.workspace.contracts import Contract, bind_symbol_ids
from repowise.core.workspace.effects import call_effects
from repowise.core.workspace.extractors.data import DataExtractor
from repowise.server.mcp_server._enrichment import CrossRepoEnricher

from ._repo_index import make_repo_index
from .test_contract_identity import _symbol

_FILES = {
    "db.py": """\
def load():
    run("SELECT id FROM orders")
    run("SELECT name FROM orders")
def save():
    run("INSERT INTO orders (id) VALUES (1)")
def drop():
    run("DELETE FROM orders WHERE id = 1")
run("SELECT id FROM orders")
""",
    "Mapper.java": """\
interface Mapper {
@Select({"SELECT *", "FROM orders"}) List<Order> load();
@Delete({"DELETE", "FROM orders WHERE id = #{id}"}) void drop(long id);
}
""",
    "db.js": """\
const knex = require("knex")(config);
function load() { return knex("orders").select("id"); }
function list() { return knex("orders").select("name"); }
function save() { return knex("orders").insert({ id: 1 }); }
""",
    "Db.php": """\
<?php
function load() { return DB::table('orders')->get(); }
function find() { return DB::table('orders')->first(); }
function save() { DB::table('orders')->insert(['id' => 1]); }
""",
}
_LINES = {
    "db.py": {"load": (1, 3), "save": (4, 5), "drop": (6, 7)},
    "Mapper.java": {"load": (2, 2), "drop": (3, 3)},
    "db.js": {"load": (2, 2), "list": (3, 3), "save": (4, 4)},
    "Db.php": {"load": (2, 2), "find": (3, 3), "save": (4, 4)},
}


def _extract(root: Path, path: str) -> list[Contract]:
    (root / path).write_text(_FILES[path], encoding="utf-8")
    return DataExtractor().extract(root, "shop", None)


async def _bound(tmp_path: Path, path: str) -> list[Contract]:
    symbols = [_symbol(name, *span, path=path) for name, span in _LINES[path].items()]
    contracts = _extract(tmp_path, path)
    index = await make_repo_index(tmp_path, {path: symbols})
    try:
        bind_symbol_ids(contracts, index)
    finally:
        await index.close()
    return contracts


def _effects(contracts: list[Contract]) -> set[tuple[str, str, str]]:
    found = call_effects([c.to_dict() for c in contracts], [])
    return {(e.symbol_id.partition("::")[2], e.effect, e.ref) for e in found}


@pytest.mark.parametrize(
    ("path", "rows", "uses"),
    [
        ("db.py", 1, {("load", "reads"), ("save", "writes"), ("drop", "writes")}),
        ("Mapper.java", 1, {("load", "reads"), ("drop", "writes")}),
        ("db.js", 2, {("load", "reads"), ("list", "reads"), ("save", "writes")}),
        ("Db.php", 2, {("load", "reads"), ("find", "reads"), ("save", "writes")}),
    ],
)
async def test_each_function_uses_the_table_and_the_list_does_not_grow(
    tmp_path: Path, path: str, rows: int, uses: set[tuple[str, str]]
) -> None:
    contracts = await _bound(tmp_path, path)
    assert [c.contract_id for c in contracts] == ["data::orders"] * rows
    assert _effects(contracts) == {(name, effect, "data::orders") for name, effect in uses}


async def test_a_second_use_in_one_function_and_one_in_no_function_add_no_place(
    tmp_path: Path,
) -> None:
    (row,) = await _bound(tmp_path, "db.py")
    assert row.symbol_id == "db.py::load"
    assert row.meta[PLACES_KEY] == [
        {"line": 5, "verb": "insert", "symbol_id": "db.py::save"},
        {"line": 7, "verb": "delete", "symbol_id": "db.py::drop"},
    ]


@pytest.mark.parametrize(
    ("path", "comment", "select", "insert"),
    [
        ("db.py", "#", 'run("SELECT id FROM orders")', 'run("INSERT INTO orders (id) VALUES (1)")'),
        ("db.js", "//", 'knex("orders").select("id");', 'knex("orders").select("name");'),
    ],
)
def test_a_commented_out_use_is_no_place_and_hides_no_later_use(
    tmp_path: Path, path: str, comment: str, select: str, insert: str
) -> None:
    header = 'const knex = require("knex")(config);' if path == "db.js" else "import db"
    body = f"{header}\n{comment} {select}\n{insert}\n{comment} {insert}\nx = 1 {comment} {insert}\n"
    (tmp_path / path).write_text(body, encoding="utf-8")
    (row,) = DataExtractor().extract(tmp_path, "shop", None)
    assert row.line == 3
    assert PLACES_KEY not in row.meta


def test_without_an_index_no_place_is_stored(tmp_path: Path) -> None:
    contracts = _extract(tmp_path, "db.py")
    bind_symbol_ids(contracts, None)
    assert all(PLACES_KEY not in c.meta for c in contracts)


async def test_a_symbol_lookup_answers_for_every_function(tmp_path: Path) -> None:
    (row,) = await _bound(tmp_path, "db.py")
    stored = tmp_path / "contracts.json"
    stored.write_text(json.dumps({"contracts": [row.to_dict()]}), encoding="utf-8")
    enricher = CrossRepoEnricher(tmp_path / "cross_repo_edges.json", contracts_path=stored)
    (found,) = enricher.get_contracts_for_symbol("db.py::save")
    assert (found["line"], found["meta"]["verb"]) == (5, "insert")
    assert PLACES_KEY not in found["meta"]
    assert len(enricher.get_contracts_for_symbol("db.py::load")) == 1


async def test_a_stored_row_with_no_places_reads_as_before(tmp_path: Path) -> None:
    """A store written before rows had places says the same as it did."""
    (row,) = await _bound(tmp_path, "db.py")
    del row.meta[PLACES_KEY]
    old = Contract.from_dict(row.to_dict()).to_dict()
    assert list(rows_by_function(old)) == [old]
    assert [(e.symbol_id, e.effect) for e in call_effects([old], [])] == [("db.py::load", "reads")]
    stored = tmp_path / "contracts.json"
    stored.write_text(json.dumps({"contracts": [old]}), encoding="utf-8")
    enricher = CrossRepoEnricher(tmp_path / "cross_repo_edges.json", contracts_path=stored)
    assert enricher.get_contracts_for_symbol("db.py::load") == [old]


@pytest.mark.parametrize("row", [{"contract_id": "topic::orders"}, {"meta": None}])
def test_a_row_without_meta_is_itself(row: dict) -> None:
    assert list(rows_by_function(row)) == [row]
