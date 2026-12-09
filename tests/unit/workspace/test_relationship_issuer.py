"""A statement only one ORM relationship's own load sends names that relationship.

A lazy load (``project.versions`` read in a loop: the N+1 shape) comes from no
code line, so no function can be named for it. When every candidate site is a
relationship's load and exactly one relationship's key filter and columns are
the statement's, the join names the relationship (``issuer="relationship"``),
never a function; anything the reader could not read leaves it ambiguous.
The statements below are what SQLAlchemy 2.0 sends for a plain lazy load, as
``pg_stat_statements`` stores them.
"""

from __future__ import annotations

from repowise.core.evidence.statement_join import (
    SiteRelationship,
    match_statement,
    statement_shape,
)
from repowise.core.workspace.statement_sites import attach_functions, read_python_sites

MODELS = """
import sqlalchemy as sa
from sqlalchemy.orm import declarative_base, relationship, backref

Base = declarative_base()


class Project(Base):
    __tablename__ = "projects"
    id = sa.Column(sa.Integer, primary_key=True)
    name = sa.Column(sa.String)


class Version(Base):
    __tablename__ = "versions"
    project_id = sa.Column(sa.Integer, sa.ForeignKey("projects.id"), primary_key=True)
    version = sa.Column(sa.String, primary_key=True)
    created_on = sa.Column(sa.DateTime)
    project = relationship(
        "Project", backref=backref("versions_obj", cascade="all, delete-orphan")
    )
"""

#: ``project.versions_obj``'s lazy load.
VERSIONS_LOAD = (
    "SELECT versions.project_id, versions.version, versions.created_on FROM versions "
    "WHERE $1::INTEGER = versions.project_id"
)
KEY = "app/models.py::Project::versions_obj"

VIEWS = """
from app.models import Project


def latest(db):
    for project in db.query(Project).all():
        print(project.versions_obj)


def names(db):
    return [p.name for p in db.query(Project).all()]
"""


def _spans(texts: dict[str, str]) -> dict[str, list[tuple[int, int, str]]]:
    spans: dict[str, list[tuple[int, int, str]]] = {}
    for path, text in texts.items():
        lines = text.splitlines()
        starts = [i + 1 for i, line in enumerate(lines) if line.lstrip().startswith("def ")]
        for i, start in enumerate(starts):
            end = (starts[i + 1] - 1) if i + 1 < len(starts) else len(lines)
            name = lines[start - 1].split("def ", 1)[1].split("(", 1)[0]
            spans.setdefault(path, []).append((start, end, f"{path}::{name}"))
    return spans


def _match(models: str, statement: str = VERSIONS_LOAD, views: str = VIEWS):
    texts = {"app/models.py": models, "app/views.py": views}
    sites = attach_functions(read_python_sites(texts), _spans(texts))
    return match_statement(statement_shape(statement), sites), sites


def test_a_lazy_loads_whole_where_is_one_parameter_first_equal_to_one_column() -> None:
    assert statement_shape(VERSIONS_LOAD).lazy_key == "project_id"
    for other in (
        VERSIONS_LOAD + " OR $2 = versions.project_id",
        VERSIONS_LOAD.replace("$1::INTEGER = versions.project_id", "versions.project_id = $1"),
        VERSIONS_LOAD.replace("= versions.project_id", "= lower(versions.project_id)"),
        VERSIONS_LOAD + " ORDER BY versions.version LIMIT $2",
    ):
        assert statement_shape(other).lazy_key is None, other
    # An ``order_by=``'s ORDER BY follows the key; the join compares it apart.
    ordered = statement_shape(VERSIONS_LOAD + " ORDER BY versions.version DESC")
    assert (ordered.lazy_key, ordered.lazy_order) == ("project_id", ("versions.version desc",))


def test_a_statement_with_more_than_the_key_in_its_where_is_never_the_relationships() -> None:
    match, _ = _match(MODELS, VERSIONS_LOAD + " OR $2 = versions.project_id")
    assert match.issuer != "relationship"


def test_a_lazy_load_only_one_relationship_sends_names_the_relationship() -> None:
    match, _sites = _match(MODELS)
    assert (match.issuer, match.symbol_id) == ("relationship", KEY)
    (site,) = match.sites
    # Declared where the backref names it, read from the function that reads it.
    assert (site.file_path, site.line) == (
        "app/models.py",
        MODELS.splitlines().index(
            '        "Project", backref=backref("versions_obj", cascade="all, delete-orphan")'
        )
        + 1,
    )
    assert site.symbol_id is None
    assert site.relationship is not None
    assert site.relationship.name == "Project.versions_obj"
    assert site.relationship.read_from == ("app/views.py::latest",)
    assert match.reason == "relationship"


def test_a_select_of_the_target_in_a_function_by_the_same_key_leaves_it_ambiguous() -> None:
    views = (
        VIEWS + "\n\ndef of_project(db, pid):\n    from app.models import Version\n"
        "    return db.query(Version).filter(pid == Version.project_id).all()\n"
    )
    match, _ = _match(MODELS, views=views)
    assert match.issuer == "ambiguous"
    # One with no filter, or with the column first, cannot send it: still the relationship.
    for query in ("db.query(Version).all()", "db.query(Version).filter_by(project_id=pid).all()"):
        other = (
            VIEWS + "\n\ndef other(db, pid):\n    from app.models import Version\n"
            f"    return {query}\n"
        )
        assert _match(MODELS, views=other)[0].issuer == "relationship", query


def test_the_owners_side_by_its_key_is_a_refresh_too_so_it_stays_ambiguous() -> None:
    # ``version.project``: many-to-one, the same text as a Project refresh.
    load = "SELECT projects.id, projects.name FROM projects WHERE projects.id = $1::INTEGER"
    match, _ = _match(MODELS, load)
    assert match.issuer == "ambiguous"


def test_a_statement_by_another_key_is_not_the_relationships() -> None:
    other = "SELECT versions.project_id, versions.version, versions.created_on FROM versions"
    match, _ = _match(MODELS, other + " WHERE versions.version = $1::VARCHAR")
    assert match.issuer != "relationship"


def test_two_relationships_on_one_key_stay_ambiguous() -> None:
    # A collection and a backref over the same foreign key load the same text.
    models = MODELS.replace(
        "    name = sa.Column(sa.String)\n",
        '    name = sa.Column(sa.String)\n    versions = relationship("Version", overlaps="project")\n',
    )
    match, _ = _match(models)
    assert match.issuer == "ambiguous"


def test_a_second_relationship_onto_the_table_by_another_key_drops_out() -> None:
    models = (
        MODELS
        + """

class Tag(Base):
    __tablename__ = "tags"
    name = sa.Column(sa.String, primary_key=True)
    versions = relationship("Version")
"""
    )
    models = models.replace(
        "    created_on = sa.Column(sa.DateTime)\n",
        '    created_on = sa.Column(sa.DateTime)\n    tag = sa.Column(sa.String, sa.ForeignKey("tags.name"))\n',
    )
    statement = VERSIONS_LOAD.replace(
        "versions.created_on FROM", "versions.created_on, versions.tag FROM"
    )
    match, _ = _match(models, statement)
    assert (match.issuer, match.symbol_id) == ("relationship", KEY)
    assert len(match.sites) == 2  # Tag.versions agrees by table and columns, not by key


UNREAD_JOINS = {
    "secondary": 'relationship("Project", secondary="links", backref="versions_obj")',
    "primaryjoin": 'relationship("Project", primaryjoin="Project.id == Version.project_id", '
    'backref="versions_obj")',
    "foreign_keys_two": 'relationship("Project", foreign_keys=[project_id, version], '
    'backref="versions_obj")',
    "backref_primaryjoin": 'relationship("Project", backref=backref("versions_obj", '
    'primaryjoin="Project.id == Version.project_id"))',
    "lazy_selectin": 'relationship("Project", backref=backref("versions_obj", lazy="selectin"))',
    "lazy_dynamic": 'relationship("Project", backref=backref("versions_obj", lazy="dynamic"))',
    "kwargs": 'relationship("Project", backref="versions_obj", **OPTIONS)',
}


def test_a_join_the_reader_does_not_read_whole_never_names() -> None:
    declared = (
        'relationship(\n        "Project", backref=backref("versions_obj", cascade="all, delete-orphan")\n'
        "    )"
    )
    for why, call in UNREAD_JOINS.items():
        match, _ = _match(MODELS.replace(declared, call))
        assert match.issuer != "relationship", why


def test_foreign_keys_naming_the_one_key_column_reads_as_that_key() -> None:
    declared = (
        'relationship(\n        "Project", backref=backref("versions_obj", cascade="all, delete-orphan")\n'
        "    )"
    )
    for spelled in ("[project_id]", '"Version.project_id"', "project_id"):
        call = f'relationship("Project", foreign_keys={spelled}, backref="versions_obj")'
        match, _ = _match(MODELS.replace(declared, call))
        assert (match.issuer, match.symbol_id) == ("relationship", KEY), spelled


def test_an_unread_foreign_key_or_class_member_never_names() -> None:
    variants = {
        "constraint": MODELS.replace(
            "    project = relationship(",
            '    __table_args__ = (sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),)\n'
            "    project = relationship(",
        ),
        "attribute_key": MODELS.replace(
            'sa.ForeignKey("projects.id")', "sa.ForeignKey(Project.id)"
        ),
        "declared_attr": MODELS.replace(
            "    name = sa.Column(sa.String)\n",
            "    name = sa.Column(sa.String)\n\n    @declared_attr\n    def extra(cls):\n"
            '        return relationship("Version")\n',
        ),
        "unknown_call": MODELS.replace(
            "    name = sa.Column(sa.String)\n",
            "    name = sa.Column(sa.String)\n    extra = make_it()\n",
        ),
        "self_reference": MODELS.replace(
            'sa.ForeignKey("projects.id")', 'sa.ForeignKey("versions.project_id")'
        ),
    }
    for why, models in variants.items():
        match, _ = _match(models)
        assert match.issuer != "relationship", why


def test_read_from_is_left_unknown_when_another_model_uses_the_name() -> None:
    models = (
        MODELS
        + """

class Mirror(Base):
    __tablename__ = "mirrors"
    id = sa.Column(sa.Integer, primary_key=True)
    versions_obj = sa.Column(sa.String)
"""
    )
    match, _sites = _match(models)
    # Still named (the key says which), but who reads ``.versions_obj`` is not known.
    assert (match.issuer, match.symbol_id) == ("relationship", KEY)
    assert match.sites[0].relationship.read_from is None


def test_a_relationship_round_trips_through_json() -> None:
    _, sites = _match(MODELS)
    for site in sites:
        if site.relationship is not None:
            assert SiteRelationship.from_json(site.relationship.as_json()) == site.relationship
    assert SiteRelationship.from_json({"key": 3}) is None


def test_read_from_is_left_unknown_when_another_class_sets_the_name_on_itself() -> None:
    views = (
        VIEWS
        + """

class Report:
    def __init__(self, versions_obj):
        self.versions_obj = versions_obj

    def text(self):
        return str(self.versions_obj)
"""
    )
    match, _ = _match(MODELS, views=views)
    assert (match.issuer, match.symbol_id) == ("relationship", KEY)
    assert match.sites[0].relationship.read_from is None


def test_a_relationship_the_reader_cannot_place_keeps_its_twin_unnamed() -> None:
    twin = "    latest = relationship({}, uselist=False, viewonly=True)\n"
    variants = {
        # A target the reader cannot resolve: its load may be the same text.
        "lambda_target": MODELS.replace(
            "    name = sa.Column(sa.String)\n",
            "    name = sa.Column(sa.String)\n" + twin.format("lambda: Version"),
        ),
        # Added after the class, as tutorials do to avoid circular imports.
        "assigned_later": MODELS + '\n\nProject.latest = relationship("Version", viewonly=True)\n',
        # A class mapped where no declarative model is read.
        "imperative": MODELS + "\n\nregistry.map_imperatively(Thing, things_table)\n",
    }
    for why, models in variants.items():
        match, _ = _match(models)
        assert match.issuer == "ambiguous", why


def test_read_from_leaves_out_class_reads_and_names_other_classes_declare() -> None:
    loader = (
        VIEWS
        + """

def eager(db):
    from sqlalchemy.orm import selectinload
    return db.query(Project).options(selectinload(Project.versions_obj)).all()
"""
    )
    match, _ = _match(MODELS, views=loader)
    # ``Project.versions_obj`` read off the class loads nothing.
    assert match.sites[0].relationship.read_from == ("app/views.py::latest",)
    for declared in (
        "class ProjectOut:\n    versions_obj: list[int] = []\n",
        "class Wrapper:\n    @property\n    def versions_obj(self):\n        return []\n",
    ):
        match, _ = _match(MODELS, views=VIEWS + "\n\n" + declared)
        assert match.sites[0].relationship.read_from is None, declared
