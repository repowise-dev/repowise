"""A one-to-many's lazy load with ``order_by=``: its ``ORDER BY`` names it too.

The statements are the text SQLAlchemy 1.4.52 and 2.0.36 both compile for
these models (identical in both), values as ``pg_stat_statements`` writes them:
``WHERE $1 = salaries.officer_id ORDER BY salaries.yr DESC``.
"""

from __future__ import annotations

import ast

import pytest

from repowise.core.evidence.statement_join import (
    SiteRelationship,
    lazy_key,
    lazy_order,
    match_statement,
    statement_shape,
)
from repowise.core.workspace.sqlalchemy_models import _order_by
from repowise.core.workspace.statement_sites import attach_functions, read_python_sites

MODELS = """
from app.db import db


class Officer(db.Model):
    __tablename__ = "officers"
    id = db.Column(db.Integer, primary_key=True)
    salaries = db.relationship("Salary", back_populates="officer", order_by="Salary.year.desc()")
    notes = db.relationship("Note", order_by="[Note.created_at.desc(), Note.id]")
    descriptions = db.relationship("Description", order_by="Description.created_at")


class Salary(db.Model):
    __tablename__ = "salaries"
    id = db.Column(db.Integer, primary_key=True)
    officer_id = db.Column(db.Integer, db.ForeignKey("officers.id"))
    year = db.Column("yr", db.Integer)
    officer = db.relationship("Officer", back_populates="salaries")


class Note(db.Model):
    __tablename__ = "notes"
    id = db.Column(db.Integer, primary_key=True)
    officer_id = db.Column(db.Integer, db.ForeignKey("officers.id"))
    created_at = db.Column(db.Integer)


class Description(db.Model):
    __tablename__ = "descriptions"
    id = db.Column(db.Integer, primary_key=True)
    officer_id = db.Column(db.Integer, db.ForeignKey("officers.id"))
    created_at = db.Column(db.Integer)
"""

M = "app/models.py"
SALARIES = (
    "SELECT salaries.id AS salaries_id, salaries.officer_id AS salaries_officer_id, salaries.yr AS "
    "salaries_yr FROM salaries WHERE $1 = salaries.officer_id ORDER BY salaries.yr DESC"
)
NOTES = (
    "SELECT notes.id AS notes_id, notes.officer_id AS notes_officer_id, notes.created_at AS "
    "notes_created_at FROM notes WHERE $1 = notes.officer_id ORDER BY notes.created_at DESC, notes.id"
)
DESCRIPTIONS = (
    "SELECT descriptions.id AS descriptions_id, descriptions.officer_id AS descriptions_officer_id, "
    "descriptions.created_at AS descriptions_created_at FROM descriptions "
    "WHERE $1 = descriptions.officer_id ORDER BY descriptions.created_at"
)


def _match(statement: str, models: str = MODELS):
    texts = {M: models, "app/db.py": "db = SQLAlchemy()\n"}
    sites = attach_functions(read_python_sites(texts), {})
    return match_statement(statement_shape(statement), sites)


def test_a_lazy_load_with_order_by_names_its_relationship() -> None:
    expected = {
        SALARIES: "Officer::salaries",
        NOTES: "Officer::notes",
        DESCRIPTIONS: "Officer::descriptions",
    }
    for statement, key in expected.items():
        match = _match(statement)
        assert (match.issuer, match.symbol_id) == ("relationship", f"{M}::{key}"), key


def test_a_load_in_another_order_or_none_is_not_named() -> None:
    for statement in (
        SALARIES.replace(" DESC", ""),
        SALARIES.replace(" ORDER BY salaries.yr DESC", ""),
        SALARIES.replace("salaries.yr DESC", "salaries.yr DESC NULLS LAST"),
        SALARIES + " LIMIT $2",
        NOTES.replace(", notes.id", ""),
    ):
        assert _match(statement).issuer != "relationship", statement


@pytest.mark.parametrize(
    "order_by",
    [
        "order_by=salary_order",  # a variable
        'order_by="Officer.id"',  # another class
        'order_by="Salary.officer"',  # an attribute that is no column
        "order_by=salaries_table.c.yr",  # a Table's column
        'order_by="func.lower(Salary.year)"',  # an expression
    ],
)
def test_an_order_by_the_reader_cannot_read_leaves_it_unnamed(order_by: str) -> None:
    models = MODELS.replace('order_by="Salary.year.desc()"', order_by)
    assert _match(SALARIES, models).issuer != "relationship"
    assert _match(SALARIES.replace(" ORDER BY salaries.yr DESC", ""), models).issuer != (
        "relationship"
    )


def test_order_by_reads_each_spelling() -> None:
    def read(source: str):
        call = ast.parse(f"relationship('B', {source})", mode="eval").body
        assert isinstance(call, ast.Call)
        return _order_by(call)

    assert read("") == ()
    assert read("order_by=False") == ()
    assert read("order_by=[]") == ()
    assert read("order_by=B.x") == (("B", "x", False),)
    assert read("order_by=B.x.desc()") == (("B", "x", True),)
    assert read("order_by=sa.desc(B.x)") == (("B", "x", True),)
    assert read("order_by=desc(B.x)") == (("B", "x", True),)
    assert read("order_by=B.x.asc()") == (("B", "x", False),)
    assert read("order_by=[B.x, B.y.desc()]") == (("B", "x", False), ("B", "y", True))
    assert read('order_by="B.x.desc(), B.y"') == (("B", "x", True), ("B", "y", False))
    assert read("order_by=lambda: B.x") == (("B", "x", False),)
    for unread in ("order_by=x", "order_by=B.x.desc(nulls=1)", 'order_by="B.x +"'):
        assert read(unread) is None, unread


def test_lazy_order_reads_a_trailing_order_by_only() -> None:
    assert lazy_order(SALARIES) == ("salaries.yr desc",)
    assert lazy_order(NOTES) == ("notes.created_at desc", "notes.id")
    assert lazy_order(DESCRIPTIONS) == ("descriptions.created_at",)
    assert lazy_order("SELECT a FROM t WHERE $1 = t.c") == ()
    assert lazy_order("SELECT a FROM (SELECT b FROM t ORDER BY t.b) AS x") == ()
    assert lazy_order("SELECT a FROM t ORDER BY t.a LIMIT $1") is None
    assert lazy_order("SELECT a FROM t ORDER BY lower(t.a)") is None
    assert lazy_key(SALARIES) == "officer_id"
    assert lazy_key(SALARIES + " LIMIT $2") is None


def test_an_order_round_trips_through_json_and_none_writes_nothing_new() -> None:
    rels = [s.relationship for s in read_python_sites({M: MODELS}) if s.relationship is not None]
    by_key = {r.key.rpartition("::")[2]: r for r in rels}
    assert by_key["salaries"].order == ("salaries.yr desc",)
    assert by_key["officer"].order == ()
    for rel in rels:
        raw = rel.as_json()
        assert SiteRelationship.from_json(raw) == rel
        assert ("order" in raw) == (rel.order != ())


def test_a_twin_whose_order_by_the_reader_cannot_read_leaves_it_unnamed() -> None:
    # ``older`` may send the same text (its order_by may be the same expression).
    twin = MODELS.replace(
        '    notes = db.relationship("Note"',
        '    older = db.relationship("Salary", order_by=salary_order, viewonly=True)\n'
        '    notes = db.relationship("Note"',
    )
    assert _match(SALARIES, twin).issuer != "relationship"


def test_a_relationship_loads_on_access_unless_something_eager_loads_it() -> None:
    def on_access(models: str, views: str = "") -> dict[str, bool]:
        texts = {M: models, "app/views.py": views}
        return {
            s.relationship.key.rpartition("::")[2]: s.relationship.on_access
            for s in read_python_sites(texts)
            if s.relationship is not None
        }

    assert on_access(MODELS)["salaries"] is True
    subquery = MODELS.replace('db.relationship("Note",', 'db.relationship("Note", lazy="subquery",')
    assert on_access(subquery)["notes"] is False
    # A subqueryload option in production code may send its subquery-eager load.
    option = "def page():\n    return Officer.query.options(subqueryload(Officer.salaries)).all()\n"
    assert on_access(MODELS, option)["salaries"] is False
    assert on_access(MODELS, option)["notes"] is True
    rel = next(s.relationship for s in read_python_sites({M: MODELS}) if s.relationship)
    assert rel.as_json().get("on_access") is True
    assert SiteRelationship.from_json(rel.as_json()) == rel


def test_a_subqueryload_under_another_name_leaves_no_relationship_on_access() -> None:
    texts = {
        M: MODELS,
        "app/views.py": "from sqlalchemy.orm import subqueryload as sq\n\n\n"
        "def page():\n    return Officer.query.options(sq(Officer.salaries)).all()\n",
    }
    rels = [s.relationship for s in read_python_sites(texts) if s.relationship is not None]
    assert rels and not any(r.on_access for r in rels)
    # A plain import of it is no other name.
    texts["app/views.py"] = "from sqlalchemy.orm import joinedload, subqueryload\n"
    assert any(s.relationship.on_access for s in read_python_sites(texts) if s.relationship)


@pytest.mark.parametrize(
    "views",
    [
        "def page():\n    return Officer.query.options(subqueryload('*')).all()\n",
        "REL = Officer.notes\n\n\ndef page():\n    return Officer.query.options(subqueryload(REL)).all()\n",
        "load = (subqueryload)\n",
        "def page():\n    return Officer.query.options(subqueryload(Officer.notes.of_type(N))).all()\n",
    ],
)
def test_a_subqueryload_that_may_name_any_relationship_leaves_none_on_access(views: str) -> None:
    texts = {M: MODELS, "app/views.py": "from sqlalchemy.orm import subqueryload\n" + views}
    rels = [s.relationship for s in read_python_sites(texts) if s.relationship is not None]
    assert rels and not any(r.on_access for r in rels)
