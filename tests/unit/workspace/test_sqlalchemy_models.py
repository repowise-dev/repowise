"""The one SQLAlchemy model reader (``workspace.sqlalchemy_models``)."""

from __future__ import annotations

import textwrap

from repowise.core.workspace.sqlalchemy_models import read_models


def _models(**files: str):
    texts = {path.replace("__", "/") + ".py": textwrap.dedent(src) for path, src in files.items()}
    models = read_models(texts)
    assert models is not None
    return models


def test_two_classes_of_one_name_are_two_models():
    models = _models(
        app__models="""
        class Offer(Base):
            __tablename__ = "offers"
            shop = relationship("Shop")
        """,
        pipeline__common="""
        class Offer(Base):
            __tablename__ = "pipeline_offers"
        """,
    )
    assert set(models.relationships_of("app/models.py::Offer")) == {"shop"}
    assert models.relationships_of("pipeline/common.py::Offer") == {}


def test_a_declared_attr_relationship_is_read_into_each_class_of_its_mixin():
    models = _models(
        app__models="""
        class OwnerMixin:
            @declared_attr
            def owner(cls) -> Mapped["User"]:
                return relationship("User", lazy="joined")

        class Incident(OwnerMixin, Base):
            __tablename__ = "incidents"
        """,
    )
    model = models.get("app/models.py::Incident")
    assert model is not None
    rel = model.relationships["owner"]
    assert (rel.target, rel.lazy, rel.scalar) == ("User", "joined", True)
    assert not model.whole  # built per class: the reader still says so


def test_a_backref_onto_an_unresolved_name_of_two_classes_is_unsure():
    models = _models(
        a="""
        class Child(Base):
            __tablename__ = "children"
        """,
        b="""
        class Child(Base):
            __tablename__ = "kids"
        """,
        parent="""
        class Parent(Base):
            __tablename__ = "parents"
            children = relationship("Child", backref="parent")
        """,
    )
    for key in ("a.py::Child", "b.py::Child"):
        assert models.get(key).relationships["parent"].unsure  # statement sites keep both
        assert "parent" not in models.relationships_of(key)


def test_a_backref_onto_an_imported_class_is_sure():
    models = _models(
        a="""
        class Child(Base):
            __tablename__ = "children"
        """,
        b="""
        class Child(Base):
            __tablename__ = "kids"
        """,
        parent="""
        from a import Child

        class Parent(Base):
            __tablename__ = "parents"
            children = relationship(Child, backref="parent")
        """,
    )
    assert "parent" in models.relationships_of("a.py::Child")
    assert "parent" not in models.get("b.py::Child").relationships


def test_a_subclass_has_its_mapped_base_relationships():
    models = _models(
        app__models="""
        class Incident(Base):
            __tablename__ = "incidents"
            owner = relationship("User")

        class Outage(Incident):
            __tablename__ = "outages"
            region = relationship("Region")
        """,
    )
    assert set(models.relationships_of("app/models.py::Outage")) == {"owner", "region"}
    assert models.get("app/models.py::Outage").relationships.keys() == {"region"}


def test_reads_of_a_relationship_name_one_model_owns():
    models = _models(
        app__models="""
        class Project(Base):
            __tablename__ = "projects"
            versions = relationship("Version")
        """,
        app__views="""
        from app.models import Project

        def names(db):
            for p in db.query(Project).all():
                print(p.versions)
            return Project.versions
        """,
    )
    rel = models.get("app/models.py::Project").relationships["versions"]
    assert models.reads_of(rel) == (("app/views.py", 6),)


def test_no_model_reads_none():
    assert read_models({"a.py": "x = 1\n"}) is None


def test_a_backref_onto_a_class_imported_from_outside_the_repo_is_unsure():
    models = _models(
        app__models="""
        class Account(Base):
            __tablename__ = "accounts"
        """,
        app__billing="""
        from vendor.models import Account

        class Invoice(Base):
            __tablename__ = "invoices"
            account = relationship(Account, backref="invoices")
        """,
    )
    assert models.get("app/models.py::Account").relationships["invoices"].unsure
    assert "invoices" not in models.relationships_of("app/models.py::Account")


def test_a_declared_attr_that_does_more_than_return_a_relationship_is_not_read():
    models = _models(
        app__models="""
        class OwnerMixin:
            @declared_attr
            def owner(cls):
                if cls.__name__ == "Incident":
                    return relationship("User")
                return None

        class Incident(OwnerMixin, Base):
            __tablename__ = "incidents"
        """,
    )
    assert models.relationships_of("app/models.py::Incident") == {}


def test_declared_tables_are_spelled_as_written():
    from repowise.core.workspace.sqlalchemy_models import declared_tables
    from repowise.core.workspace.statement_sites import _Repo

    repo = _Repo(
        {
            "m.py": textwrap.dedent(
                """
                audit = log = Table("AuditLog", metadata)

                class User(Base):
                    __tablename__ = "Users"
                """
            )
        }
    )
    assert sorted(declared_tables(repo.module("m.py"))) == [
        ("User", "Users"),
        ("audit", "AuditLog"),
        ("log", "AuditLog"),
    ]


def test_a_class_relationship_wins_over_its_mixin():
    models = _models(
        app__models="""
        class OwnerMixin:
            owner = relationship("User")

        class Incident(OwnerMixin, Base):
            __tablename__ = "incidents"
            owner = relationship("User", lazy="joined")
        """,
    )
    assert models.relationships_of("app/models.py::Incident")["owner"].lazy == "joined"


def test_a_foreign_key_passed_any_way_is_a_reference():
    models = _models(
        app__models="""
        class Item(Base):
            __tablename__ = "items"
            node_id = Column(Integer, *[ForeignKey("nodes.node_id")])
        """,
    )
    assert models.get("app/models.py::Item").fk_refs == {"nodes"}
