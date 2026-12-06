"""Relationship loads through mixins, joined-eager targets and subquery-eager loads.

The models are OpenOversight's shape (a ``declared_attr`` mixin on every model,
a ``lazy="joined"`` address, ``secondary=`` collections with ``lazy="subquery"``).
The statements are the text SQLAlchemy 1.4.52 and 2.0.36 both compile for these
models (identical in both), with values as ``pg_stat_statements`` writes them.
"""

from __future__ import annotations

from repowise.core.evidence.statement_join import (
    eager_join,
    match_statement,
    statement_shape,
)
from repowise.core.workspace.statement_sites import attach_functions, read_python_sites

MODELS = """
from sqlalchemy.orm import declared_attr

from app.db import db

officer_incidents = db.Table(
    "officer_incidents",
    db.Column("officer_id", db.Integer, db.ForeignKey("officers.id"), primary_key=True),
    db.Column("incident_id", db.Integer, db.ForeignKey("incidents.id"), primary_key=True),
)
incident_links = db.Table(
    "incident_links",
    db.Column("link_id", db.Integer, db.ForeignKey("links.id"), primary_key=True),
    db.Column("incident_id", db.Integer, db.ForeignKey("incidents.id"), primary_key=True),
)


class TrackUpdates:
    @declared_attr
    def created_by(cls):
        return db.Column(db.Integer, db.ForeignKey("users.id"))

    @declared_attr
    def creator(cls):
        return db.relationship("User", foreign_keys=[cls.created_by])


class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    incidents_created = db.relationship("Incident", foreign_keys="Incident.created_by")


class Department(db.Model, TrackUpdates):
    __tablename__ = "departments"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String)


class Location(db.Model, TrackUpdates):
    __tablename__ = "locations"
    id = db.Column(db.Integer, primary_key=True)
    city = db.Column(db.String)


class Officer(db.Model, TrackUpdates):
    __tablename__ = "officers"
    id = db.Column(db.Integer, primary_key=True)
    last_name = db.Column(db.String)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"))
    department = db.relationship("Department", backref=db.backref("officers"))


class Link(db.Model, TrackUpdates):
    __tablename__ = "links"
    id = db.Column(db.Integer, primary_key=True)
    url = db.Column(db.String)


class Note(db.Model, TrackUpdates):
    __tablename__ = "notes"
    id = db.Column(db.Integer, primary_key=True)
    text = db.Column(db.String)
    incident_id = db.Column(db.Integer, db.ForeignKey("incidents.id"))


class Incident(db.Model, TrackUpdates):
    __tablename__ = "incidents"
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.String)
    address_id = db.Column(db.Integer, db.ForeignKey("locations.id"))
    address = db.relationship("Location", backref=db.backref("incidents"), lazy="joined")
    links = db.relationship(
        "Link", secondary=incident_links, lazy="subquery", backref=db.backref("incidents", lazy=True)
    )
    officers = db.relationship(
        "Officer",
        secondary=officer_incidents,
        lazy="subquery",
        backref=db.backref("incidents", order_by="Incident.date.desc()"),
    )
    notes = db.relationship("Note", lazy="subquery")
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"))
    department = db.relationship("Department", backref=db.backref("incidents"), lazy=True)
"""

VIEWS = """
from app.db import db
from app.models import Incident


def department_incidents(department_id):
    return Incident.query.filter_by(department_id=department_id).all()


def one(model, pk):
    return db.session.get(model, pk)


def every_incident():
    return Incident.query.all()
"""

M = "app/models.py"
_INCIDENT = (
    "incidents.id AS incidents_id, incidents.date AS incidents_date, incidents.address_id AS "
    "incidents_address_id, incidents.department_id AS incidents_department_id, "
    "incidents.created_by AS incidents_created_by"
)
_LOCATION = (
    "locations_1.id AS locations_1_id, locations_1.city AS locations_1_city, "
    "locations_1.created_by AS locations_1_created_by"
)
_OFFICER = (
    "officers.id AS officers_id, officers.last_name AS officers_last_name, officers.department_id "
    "AS officers_department_id, officers.created_by AS officers_created_by"
)
_LINK = "links.id AS links_id, links.url AS links_url, links.created_by AS links_created_by"
_NOTE = (
    "notes.id AS notes_id, notes.text AS notes_text, notes.incident_id AS notes_incident_id, "
    "notes.created_by AS notes_created_by"
)
_BY_DEPARTMENT = (
    "(SELECT incidents.id AS incidents_id FROM incidents WHERE $1 = incidents.department_id)"
)

#: ``department.incidents``: a lazy load whose target joins its address.
DEPARTMENT_INCIDENTS = (
    f"SELECT {_INCIDENT}, {_LOCATION} FROM incidents LEFT OUTER JOIN locations AS locations_1 "
    "ON locations_1.id = incidents.address_id WHERE $1 = incidents.department_id"
)
#: The same rows by ``Incident.query.filter_by(department_id=...)``: the column first.
FILTER_BY = DEPARTMENT_INCIDENTS.replace(
    "WHERE $1 = incidents.department_id", "WHERE incidents.department_id = $1"
)
#: The subquery-eager loads that follow ``department.incidents``.
OFFICERS = (
    f"SELECT {_OFFICER}, anon_1.incidents_id AS anon_1_incidents_id FROM {_BY_DEPARTMENT} AS anon_1 "
    "JOIN officer_incidents AS officer_incidents_1 ON anon_1.incidents_id = "
    "officer_incidents_1.incident_id JOIN officers ON officers.id = officer_incidents_1.officer_id"
)
LINKS = (
    f"SELECT {_LINK}, anon_1.incidents_id AS anon_1_incidents_id FROM {_BY_DEPARTMENT} AS anon_1 "
    "JOIN incident_links AS incident_links_1 ON anon_1.incidents_id = incident_links_1.incident_id "
    "JOIN links ON links.id = incident_links_1.link_id"
)
NOTES = (
    f"SELECT {_NOTE}, anon_1.incidents_id AS anon_1_incidents_id FROM {_BY_DEPARTMENT} AS anon_1 "
    "JOIN notes ON anon_1.incidents_id = notes.incident_id"
)
_BY_OFFICER = "(SELECT officers.id AS officers_id FROM officers WHERE officers.id = $1)"
#: ``subqueryload(Officer.incidents)``: the target's joined address and its ``order_by`` follow.
OFFICER_INCIDENTS = (
    f"SELECT {_INCIDENT}, anon_1.officers_id AS anon_1_officers_id, {_LOCATION} FROM {_BY_OFFICER} "
    "AS anon_1 JOIN officer_incidents AS officer_incidents_1 ON anon_1.officers_id = "
    "officer_incidents_1.officer_id JOIN incidents ON incidents.id = officer_incidents_1.incident_id "
    "LEFT OUTER JOIN locations AS locations_1 ON locations_1.id = incidents.address_id "
    "ORDER BY incidents.date DESC"
)
#: ... and ``Incident.links`` one level further down.
NESTED_LINKS = (
    f"SELECT {_LINK}, incidents_1.id AS incidents_1_id FROM {_BY_OFFICER} AS anon_1 "
    "JOIN officer_incidents AS officer_incidents_1 ON anon_1.officers_id = "
    "officer_incidents_1.officer_id JOIN incidents AS incidents_1 ON incidents_1.id = "
    "officer_incidents_1.incident_id JOIN incident_links AS incident_links_1 ON incidents_1.id = "
    "incident_links_1.incident_id JOIN links ON links.id = incident_links_1.link_id"
)
#: ``officer.incidents`` lazily: a many-to-many's own load filters on the association table.
OFFICER_INCIDENTS_LAZY = (
    f"SELECT {_INCIDENT}, {_LOCATION} FROM officer_incidents, incidents LEFT OUTER JOIN locations "
    "AS locations_1 ON locations_1.id = incidents.address_id WHERE $1 = officer_incidents.officer_id "
    "AND incidents.id = officer_incidents.incident_id ORDER BY incidents.date DESC"
)


def _spans(texts: dict[str, str]) -> dict[str, list[tuple[int, int, str]]]:
    spans: dict[str, list[tuple[int, int, str]]] = {}
    for path, text in texts.items():
        lines = text.splitlines()
        starts = [i + 1 for i, line in enumerate(lines) if line.startswith("def ")]
        for i, start in enumerate(starts):
            end = (starts[i + 1] - 1) if i + 1 < len(starts) else len(lines)
            name = lines[start - 1].split("def ", 1)[1].split("(", 1)[0]
            spans.setdefault(path, []).append((start, end, f"{path}::{name}"))
    return spans


def _match(statement: str, models: str = MODELS, views: str = VIEWS):
    texts = {"app/models.py": models, "app/views.py": views, "app/db.py": "db = SQLAlchemy()\n"}
    sites = attach_functions(read_python_sites(texts), _spans(texts))
    return match_statement(statement_shape(statement), sites)


def test_a_lazy_load_whose_target_joins_its_address_names_the_relationship() -> None:
    match = _match(DEPARTMENT_INCIDENTS)
    assert (match.issuer, match.symbol_id) == ("relationship", f"{M}::Department::incidents")


def test_the_same_rows_by_a_column_first_filter_are_never_the_relationships() -> None:
    # The function's site keeps its WHERE columns although the model joins its
    # address; a relationship's selectin load (``IN``) may test that column too.
    match = _match(FILTER_BY)
    assert match.issuer == "ambiguous"
    assert "app/views.py::department_incidents" in {s.symbol_id for s in match.sites}
    assert "app/views.py::every_incident" not in {s.symbol_id for s in match.sites}


def test_each_subquery_eager_load_names_its_relationship() -> None:
    expected = {
        OFFICERS: "Incident::officers",
        LINKS: "Incident::links",
        NOTES: "Incident::notes",
        OFFICER_INCIDENTS: "Officer::incidents",
        NESTED_LINKS: "Incident::links",
    }
    for statement, key in expected.items():
        match = _match(statement)
        assert (match.issuer, match.symbol_id) == ("relationship", f"{M}::{key}"), key


def test_a_many_to_many_lazy_load_is_not_named() -> None:
    assert _match(OFFICER_INCIDENTS_LAZY).issuer != "relationship"


def test_a_second_relationship_through_the_same_table_leaves_it_unnamed() -> None:
    twin = MODELS + (
        '\n\nclass Badge(db.Model):\n    __tablename__ = "badges"\n'
        "    id = db.Column(db.Integer, primary_key=True)\n"
        "Incident.watchers = None\n"
    )
    twin = twin.replace(
        '    notes = db.relationship("Note", lazy="subquery")\n',
        '    notes = db.relationship("Note", lazy="subquery")\n'
        '    staff = db.relationship("Officer", secondary=officer_incidents, viewonly=True)\n',
    )
    assert _match(OFFICERS, twin).issuer != "relationship"


def test_a_join_the_reader_cannot_read_on_the_target_leaves_it_unnamed() -> None:
    for unread in (
        "secondary=lambda: officer_incidents",
        'secondary=officer_incidents, primaryjoin="Incident.id == officer_incidents.c.incident_id"',
    ):
        models = MODELS.replace(
            '    notes = db.relationship("Note", lazy="subquery")\n',
            '    notes = db.relationship("Note", lazy="subquery")\n'
            f'    staff = db.relationship("Officer", {unread})\n',
        )
        assert _match(OFFICERS, models).issuer != "relationship", unread


def test_a_mixin_built_otherwise_leaves_every_model_unnamed() -> None:
    models = MODELS.replace(
        '        return db.Column(db.Integer, db.ForeignKey("users.id"))\n',
        '        column = db.Column(db.Integer, db.ForeignKey("users.id"))\n        return column\n',
    )
    for statement in (DEPARTMENT_INCIDENTS, OFFICERS):
        assert _match(statement, models).issuer != "relationship"


def test_eager_join_reads_the_chain_and_nothing_else() -> None:
    def tail(statement: str) -> str:
        return " AS anon_1" + statement.split(") AS anon_1", 1)[1]

    assert eager_join(tail(OFFICERS)) == (
        "through",
        "officers",
        "officer_incidents",
        "incident_id",
        "officer_id",
    )
    assert eager_join(tail(NOTES)) == ("key", "notes", "incident_id")
    assert eager_join(tail(NESTED_LINKS)) == (
        "through",
        "links",
        "incident_links",
        "incident_id",
        "link_id",
    )
    # Many-to-one (the target joined by its own key), a WHERE, an unaliased hop: none.
    assert eager_join(" AS anon_1 JOIN officers ON officers.id = anon_1.faces_officer_id") is None
    assert eager_join(" AS anon_1 JOIN notes ON anon_1.id = notes.incident_id WHERE x = 1") is None
    assert eager_join(" AS anon_1 JOIN a ON anon_1.id = a.x JOIN b ON a.id = b.a_id") is None
    assert eager_join(" AS sub JOIN notes ON sub.id = notes.incident_id") is None


def test_a_join_round_trips_through_json_and_an_unread_one_writes_nothing_new() -> None:
    from repowise.core.evidence.statement_join import SiteRelationship

    texts = {"app/models.py": MODELS, "app/db.py": "db = SQLAlchemy()\n"}
    rels = [s.relationship for s in read_python_sites(texts) if s.relationship is not None]
    assert any(r.through for r in rels) and any(r.to_one for r in rels)
    for rel in rels:
        raw = rel.as_json()
        assert SiteRelationship.from_json(raw) == rel
        assert ("through" in raw) == (rel.through is not None)
        assert ("to_one" in raw) == rel.to_one


def test_a_subquery_join_code_builds_itself_is_never_the_relationships() -> None:
    built = VIEWS + (
        "\n\ndef notes_of(d):\n    from app.models import Note\n"
        "    sub = db.session.query(Incident.id).filter(Incident.department_id == d).subquery()\n"
        "    return db.session.query(Note).select_from(sub).join(\n"
        "        Note, sub.c.incidents_id == Note.incident_id\n    ).all()\n"
    )
    # What ``notes_of`` sends: its own WHERE, column first, inside the subquery.
    sent = NOTES.replace("WHERE $1 = incidents.department_id", "WHERE incidents.department_id = $1")
    assert _match(sent, views=built).issuer != "relationship"
    # A query on incidents that could be sent wrapped (its model joins its address)
    # may be the subquery: only with no such code is it the loader's alone.
    assert _match(sent).issuer == "ambiguous"
    assert _match(sent, views="").symbol_id == f"{M}::Incident::notes"
    literal = VIEWS + f"\n\ndef raw():\n    return db.session.execute(text({OFFICERS!r}))\n"
    assert _match(OFFICERS, views=literal).issuer != "relationship"


def test_a_many_to_many_onto_a_model_not_read_whole_is_not_known() -> None:
    models = MODELS.replace(
        '    notes = db.relationship("Note", lazy="subquery")\n',
        '    notes = db.relationship("Note", lazy="subquery")\n\n    @declared_attr\n'
        '    def staff(cls):\n        if cls.__name__ == "Incident":\n'
        '            return db.relationship("Officer", secondary=officer_incidents, viewonly=True)\n'
        "        return None\n",
    )
    assert _match(OFFICERS, models).issuer != "relationship"


def test_a_string_secondary_is_the_table_of_that_name() -> None:
    # SQLAlchemy reads ``secondary="incident_links"`` as the table, not a Python name.
    swapped = MODELS.replace(
        "incident_links = db.Table(", "officer_links_table = db.Table("
    ).replace("secondary=incident_links", 'secondary="incident_links"')
    assert _match(LINKS, swapped).symbol_id == f"{M}::Incident::links"
    shadowed = swapped + '\nincident_links = db.Table("other_links", db.Column("x", db.Integer))\n'
    assert _match(LINKS, shadowed).symbol_id == f"{M}::Incident::links"


def test_a_positional_secondary_is_an_unread_join() -> None:
    models = MODELS.replace(
        '"Link", secondary=incident_links, lazy="subquery"',
        '"Link", incident_links, lazy="subquery"',
    )
    assert _match(LINKS, models).issuer != "relationship"
