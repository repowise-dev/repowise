"""Relationship loads through mixins, joined-eager targets, subquery-eager loads
and many-to-many lazy loads.

The models are OpenOversight's shape (a ``declared_attr`` mixin on every model,
a ``lazy="joined"`` address, ``secondary=`` collections with ``lazy="subquery"``).
The statements are the text SQLAlchemy 1.4.52 and 2.0.36 both compile for these
models (identical in both), with values as ``pg_stat_statements`` writes them.
"""

from __future__ import annotations

from repowise.core.evidence.statement_join import (
    eager_join,
    lazy_through,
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

#: ``incident.officers`` lazily (its subquery-eager load did not run): the target first.
INCIDENT_OFFICERS_LAZY = (
    f"SELECT {_OFFICER} FROM officers, officer_incidents WHERE $1 = officer_incidents.incident_id "
    "AND officers.id = officer_incidents.officer_id"
)
#: ``link.incidents`` (a backref through ``incident_links``), no ``order_by``.
LINK_INCIDENTS_LAZY = (
    f"SELECT {_INCIDENT}, {_LOCATION} FROM incident_links, incidents LEFT OUTER JOIN locations "
    "AS locations_1 ON locations_1.id = incidents.address_id WHERE $1 = incident_links.link_id "
    "AND incidents.id = incident_links.incident_id"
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


def test_a_many_to_many_lazy_load_names_its_relationship() -> None:
    # Either table first, the target's joined address riding along, its order_by last.
    match = _match(OFFICER_INCIDENTS_LAZY)
    assert (match.issuer, match.symbol_id) == ("relationship", f"{M}::Officer::incidents")
    expected = {
        INCIDENT_OFFICERS_LAZY: "Incident::officers",
        LINK_INCIDENTS_LAZY: "Link::incidents",
    }
    for statement, key in expected.items():
        match = _match(statement)
        assert (match.issuer, match.symbol_id) == ("relationship", f"{M}::{key}"), key


def test_a_many_to_many_lazy_load_in_another_order_is_not_named() -> None:
    for order in ("", " ORDER BY incidents.date", " ORDER BY incidents.date DESC, incidents.id"):
        statement = OFFICER_INCIDENTS_LAZY.replace(" ORDER BY incidents.date DESC", order)
        assert _match(statement).issuer != "relationship", order


def test_a_many_to_many_text_code_could_build_is_never_the_relationships() -> None:
    # The column first is a query's own filter, not the loader's parameter.
    built = INCIDENT_OFFICERS_LAZY.replace(
        "WHERE $1 = officer_incidents.incident_id", "WHERE officer_incidents.incident_id = $1"
    )
    assert lazy_through(built) is None
    assert _match(built).issuer != "relationship"
    # Literal SQL on either table, or a statement whose table only run time knows.
    literal = (
        VIEWS + "\n\ndef raw():\n    return db.session.execute(text('SELECT id FROM officers'))\n"
    )
    assert _match(INCIDENT_OFFICERS_LAZY, views=literal).issuer != "relationship"
    # A write whose model the code does not name is no select: it leaves the load named.
    runtime = VIEWS + "\n\ndef add(row):\n    db.session.add(row)\n"
    assert _match(INCIDENT_OFFICERS_LAZY, views=runtime).issuer == "relationship"


def test_code_that_names_the_association_table_leaves_its_many_to_many_unnamed() -> None:
    # ``bindparam(...) == officer_incidents.c.incident_id`` writes the parameter first.
    for code in (
        "from app.models import Officer, officer_incidents\n\n\ndef by_incident(i):\n"
        "    return Officer.query.filter(\n"
        "        bindparam('i', i) == officer_incidents.c.incident_id,\n"
        "        Officer.id == officer_incidents.c.officer_id,\n    ).all()\n",
        "from sqlalchemy.orm import with_parent\n\n\ndef of(o):\n"
        "    return Incident.query.filter(with_parent(o, Officer.incidents)).all()\n",
    ):
        assert _match(INCIDENT_OFFICERS_LAZY, views=VIEWS + "\n" + code).issuer != "relationship"
    # A test that names it sends no production statement.
    texts = {
        "app/models.py": MODELS,
        "app/db.py": "db = SQLAlchemy()\n",
        "tests/test_models.py": "from app.models import officer_incidents\n",
    }
    sites = attach_functions(read_python_sites(texts), {})
    match = match_statement(statement_shape(INCIDENT_OFFICERS_LAZY), sites)
    assert match.symbol_id == f"{M}::Incident::officers"


def test_a_twin_many_to_many_whose_order_by_is_unread_leaves_it_unnamed() -> None:
    twin = MODELS.replace(
        '    notes = db.relationship("Note", lazy="subquery")\n',
        '    notes = db.relationship("Note", lazy="subquery")\n'
        '    staff = db.relationship("Officer", secondary=officer_incidents, order_by=o, viewonly=True)\n',
    )
    assert _match(INCIDENT_OFFICERS_LAZY, twin).issuer != "relationship"


def test_a_scheduled_job_on_either_table_leaves_a_many_to_many_unnamed() -> None:
    from repowise.core.evidence.statement_join import StatementSite

    texts = {"app/models.py": MODELS, "app/db.py": "db = SQLAlchemy()\n"}
    sites = attach_functions(read_python_sites(texts), {})
    job = StatementSite("db/cron.sql", 1, "sql", "table", "officers", "select", "schedule")
    shape = statement_shape(INCIDENT_OFFICERS_LAZY)
    assert match_statement(shape, sites).symbol_id == f"{M}::Incident::officers"
    assert match_statement(shape, [*sites, job]).issuer != "relationship"


def test_a_second_many_to_many_through_the_same_columns_leaves_it_unnamed() -> None:
    twin = MODELS.replace(
        '    notes = db.relationship("Note", lazy="subquery")\n',
        '    notes = db.relationship("Note", lazy="subquery")\n'
        '    staff = db.relationship("Officer", secondary=officer_incidents, viewonly=True)\n',
    )
    assert _match(INCIDENT_OFFICERS_LAZY, twin).issuer != "relationship"
    # The other direction through the same table is another join: still named.
    assert _match(OFFICER_INCIDENTS_LAZY, twin).symbol_id == f"{M}::Officer::incidents"


def test_lazy_through_reads_the_loader_text_and_nothing_else() -> None:
    assert lazy_through(INCIDENT_OFFICERS_LAZY) == (
        "officers",
        "officer_incidents",
        "incident_id",
        "officer_id",
    )
    assert lazy_through(OFFICER_INCIDENTS_LAZY) == (
        "incidents",
        "officer_incidents",
        "officer_id",
        "incident_id",
    )
    for other in (
        # An aliased association table, a third table, another condition, a LIMIT.
        "SELECT a FROM officers, officer_incidents AS s WHERE $1 = s.incident_id AND officers.id = s.officer_id",
        "SELECT a FROM officers, officer_incidents, x WHERE $1 = officer_incidents.incident_id "
        "AND officers.id = officer_incidents.officer_id",
        "SELECT a FROM officers, officer_incidents, x AS y WHERE $1 = officer_incidents.incident_id "
        "AND officers.id = officer_incidents.officer_id",
        "SELECT a FROM officers, officer_incidents WHERE $1 = officer_incidents.incident_id "
        "AND officers.id = officer_incidents.officer_id AND officers.x = $2",
        "SELECT a FROM officers, officer_incidents WHERE $1 = officer_incidents.incident_id "
        "AND officers.id = officer_incidents.officer_id ORDER BY officers.id LIMIT $2",
        "SELECT a FROM officers JOIN officer_incidents ON officers.id = officer_incidents.officer_id "
        "WHERE $1 = officer_incidents.incident_id",
    ):
        assert lazy_through(other) is None, other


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


def test_a_subquery_eager_load_names_the_lazy_load_that_set_it_off() -> None:
    from repowise.core.evidence.template_loads import one_to_many_loads, set_off_loads

    texts = {"app/models.py": MODELS, "app/views.py": VIEWS, "app/db.py": "db = SQLAlchemy()\n"}
    sites = read_python_sites(texts)
    parents = one_to_many_loads((s.name, s.relationship) for s in sites if s.relationship)
    assert parents[("incidents", "department_id")] == f"{M}::Department::incidents"
    for text in (OFFICERS, LINKS, NOTES):
        assert statement_shape(text).eager_parent == ("incidents", "department_id")
    # The subquery a query the code builds (column first) names no lazy load.
    assert statement_shape(OFFICER_INCIDENTS).eager_parent is None
    assert statement_shape(NESTED_LINKS).eager_parent is None
    assert statement_shape(DEPARTMENT_INCIDENTS).eager_parent is None

    rows = [
        ("db", f"{M}::Incident::officers", OFFICERS, 0.18),
        ("db", f"{M}::Incident::links", LINKS, 0.08),
        ("db", f"{M}::Incident::notes", NOTES, None),  # a window with no time says nothing
        ("db", f"{M}::Officer::incidents", OFFICER_INCIDENTS, 0.3),
        ("db", f"{M}::Department::incidents", DEPARTMENT_INCIDENTS, 0.07),
        # The same subquery in a statement cut short is not read.
        ("db", f"{M}::Incident::links", LINKS[:900] + "...", 0.5),
    ]
    found = set_off_loads(rows, parents)
    assert found.keys() == {("db", f"{M}::Department::incidents")}
    names, share = found[("db", f"{M}::Department::incidents")]
    assert names == ("Incident.officers", "Incident.links") and round(share, 2) == 0.26
