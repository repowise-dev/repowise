"""Unit tests for ``lazy_load_in_loop``.

Multi-file fixtures: models live in one file, the loop in another, mirroring
the cross-file model index the detector needs. ``parsed_files`` always lists
every fixture file; ``walked`` lists only the file being scored (as on an
incremental update).
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path

import pytest

from repowise.core.analysis.health.complexity import FileComplexity
from repowise.core.analysis.health.perf.lazy_load import collect_lazy_loads
from repowise.core.analysis.health.perf.orm_models import build_model_index

_KIND = "lazy_load_in_loop"


def _require_python() -> None:
    try:
        from repowise.core.ingestion.parser import _get_language
    except Exception:
        pytest.skip("tree-sitter language pack missing for python")
    if _get_language("python") is None:
        pytest.skip("tree-sitter language pack missing for python")


@dataclass
class _FileInfo:
    path: str
    abs_path: str
    language: str


@dataclass
class _ParsedFile:
    file_info: _FileInfo


def _write(tmp_path: Path, name: str, src: str) -> _ParsedFile:
    p = tmp_path / name
    p.write_text(textwrap.dedent(src), encoding="utf-8")
    return _ParsedFile(_FileInfo(path=name, abs_path=str(p), language="python"))


def _hits(tmp_path: Path, models_src: str, loop_src: str) -> list:
    _require_python()
    models_pf = _write(tmp_path, "models.py", models_src)
    loop_pf = _write(tmp_path, "loop.py", loop_src)
    fcx = FileComplexity(functions=[], classes=[])
    collect_lazy_loads([(loop_pf, fcx)], [models_pf, loop_pf])
    return [h for h in fcx.perf_hits if h.kind == _KIND]


# -- SQLAlchemy positives ---------------------------------------------------


def test_sa_query_filter_all(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        import sqlite3

        def f(session):
            for i in session.query(Incident).filter(Incident.id > 1).all():
                print(i.owner.name)
        """,
    )
    assert len(hits) == 1
    assert hits[0].function == "f"
    assert hits[0].detail == "db"
    assert hits[0].path == ("Incident.owner", "selectinload(Incident.owner)", "sqlalchemy")
    assert hits[0].loop is not None
    assert hits[0].loop.magnitude == "grows_with_data"


def test_sa_flask_query_filter_by(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Users:
            __tablename__ = "userss"
            profile = relationship("Profile")
        """,
        """
        def f():
            for u in Users.query.filter_by(active=True):
                print(u.profile.bio)
        """,
    )
    assert len(hits) == 1
    assert hits[0].path == ("Users.profile", "selectinload(Users.profile)", "sqlalchemy")


def test_sa_select_via_scalars(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Build:
            __tablename__ = "builds"
            repo = relationship("Repo")
        """,
        """
        def f(session):
            stmt = select(Build).where(Build.id > 1)
            for b in session.scalars(stmt):
                print(b.repo.name)
        """,
    )
    assert len(hits) == 1
    assert hits[0].path == ("Build.repo", "selectinload(Build.repo)", "sqlalchemy")


def test_sa_execute_scalars(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Build:
            __tablename__ = "builds"
            repo = relationship("Repo")
        """,
        """
        def f(session):
            for b in session.execute(select(Build)).scalars():
                print(b.repo.name)
        """,
    )
    assert len(hits) == 1


def test_sa_mapped_relationship(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Team:
            __tablename__ = "teams"
            members: Mapped[list["Member"]] = relationship()
        """,
        """
        def f(session):
            for t in session.query(Team).all():
                print(t.members)
        """,
    )
    assert len(hits) == 1
    assert hits[0].path == ("Team.members", "selectinload(Team.members)", "sqlalchemy")


def test_sa_declared_attr_on_mixin(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class OwnerMixin:
            @declared_attr
            def owner(cls):
                return relationship("User")

        class Incident(OwnerMixin, Base):
            __tablename__ = "incidents"
        """,
        """
        def f(session):
            for i in session.query(Incident).all():
                print(i.owner.name)
        """,
    )
    assert len(hits) == 1
    assert hits[0].path == ("Incident.owner", "selectinload(Incident.owner)", "sqlalchemy")


def test_sa_backref(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Parent:
            __tablename__ = "parents"
            children = relationship("Child", backref="parent")

        class Child:
            __tablename__ = "children"
        """,
        """
        def f(session):
            for c in session.query(Child).all():
                print(c.parent.name)
        """,
    )
    assert len(hits) == 1
    assert hits[0].path == ("Child.parent", "selectinload(Child.parent)", "sqlalchemy")


def test_sa_lazy_dynamic(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Team:
            __tablename__ = "teams"
            members = relationship("Member", lazy="dynamic")
        """,
        """
        def f(session):
            for t in session.query(Team).all():
                print(t.members)
        """,
    )
    assert len(hits) == 1


def test_sa_list_comprehension(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        def f(session):
            return [i.owner.name for i in session.query(Incident).all()]
        """,
    )
    assert len(hits) == 1
    assert hits[0].loop is None


def test_sa_enumerate(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        def f(session):
            for idx, i in enumerate(session.query(Incident).all()):
                print(idx, i.owner.name)
        """,
    )
    assert len(hits) == 1


# -- SQLAlchemy negatives ----------------------------------------------------


@pytest.mark.parametrize("mode", ["joined", "selectin", "raise"])
def test_sa_eager_lazy_mode_no_hit(tmp_path: Path, mode: str):
    hits = _hits(
        tmp_path,
        f"""
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User", lazy="{mode}")
        """,
        """
        def f(session):
            for i in session.query(Incident).all():
                print(i.owner.name)
        """,
    )
    assert hits == []


def test_sa_options_joinedload_on_producer(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        def f(session):
            for i in session.query(Incident).options(joinedload(Incident.owner)).all():
                print(i.owner.name)
        """,
    )
    assert hits == []


def test_sa_options_selectinload_on_refinement(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        def f(session):
            qs = session.query(Incident)
            qs = qs.options(selectinload("owner"))
            for i in qs.all():
                print(i.owner.name)
        """,
    )
    assert hits == []


def test_sa_options_on_statement_behind_scalars(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        def f(session):
            stmt = select(Incident).options(joinedload(Incident.owner))
            rows = session.scalars(stmt).all()
            for i in rows:
                print(i.owner.name)
        """,
    )
    assert hits == []


def test_sa_column_named_like_relationship_elsewhere(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            pass

        class Event:
            __tablename__ = "events"
            owner = relationship("User")
        """,
        """
        def f(session):
            for e in session.query(Incident).all():
                print(e.owner)
        """,
    )
    assert hits == []


def test_sa_with_entities_no_hit(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        def f(session):
            for i in session.query(Incident).with_entities(Incident.id).all():
                print(i.owner)
        """,
    )
    assert hits == []


def test_sa_rows_as_parameter_no_hit(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        def f(rows):
            for i in rows:
                print(i.owner.name)
        """,
    )
    assert hits == []


def test_sa_async_def_no_hit(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        async def f(session):
            for i in session.query(Incident).all():
                print(i.owner.name)
        """,
    )
    assert hits == []


def test_sa_constant_loop_no_hit(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        def f(session):
            incidents = session.query(Incident).all()
            for i in [incidents]:
                print(i.owner)
        """,
    )
    assert hits == []


def test_sa_write_target_no_hit(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
        """
        def f(session, x):
            for i in session.query(Incident).all():
                i.owner = x
        """,
    )
    assert hits == []


@pytest.mark.parametrize(("source", "found"), [("a", ["team"]), ("b", [])])
def test_two_classes_of_one_name_keep_their_own_relationships(
    tmp_path: Path, source: str, found: list[str]
):
    """Two ``Incident`` classes in two files: the loop's import says which one
    it reads, and that class's relationships decide."""
    _require_python()
    a = _write(
        tmp_path,
        "a.py",
        """
        class Incident:
            __tablename__ = "incidents"
            team = relationship("Team")
        """,
    )
    b = _write(
        tmp_path,
        "b.py",
        """
        class Incident:
            __tablename__ = "old_incidents"
            team = relationship("Team", lazy="joined")
        """,
    )
    loop = _write(
        tmp_path,
        "loop.py",
        f"""
        from {source} import Incident

        def f(session):
            for i in session.query(Incident).all():
                print(i.team.name)
        """,
    )
    fcx = FileComplexity(functions=[], classes=[])
    collect_lazy_loads([(loop, fcx)], [a, b, loop])
    hits = [h for h in fcx.perf_hits if h.kind == _KIND]
    assert [h.path[0].split(".")[1] for h in hits] == found


def test_two_classes_of_one_name_and_no_import_say_nothing(tmp_path: Path):
    _require_python()
    for name in ("a.py", "b.py"):
        _write(
            tmp_path,
            name,
            """
            class Incident:
                __tablename__ = "incidents"
                team = relationship("Team")
            """,
        )
    loop = _write(
        tmp_path,
        "loop.py",
        """
        def f(session):
            for i in session.query(Incident).all():
                print(i.team.name)
        """,
    )
    files = [_ParsedFile(_FileInfo(n, str(tmp_path / n), "python")) for n in ("a.py", "b.py")]
    fcx = FileComplexity(functions=[], classes=[])
    collect_lazy_loads([(loop, fcx)], [*files, loop])
    assert [h for h in fcx.perf_hits if h.kind == _KIND] == []


def test_a_mapped_base_lends_its_relationships(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident(Base):
            __tablename__ = "incidents"
            owner = relationship("User")

        class Outage(Incident):
            __tablename__ = "outages"
        """,
        """
        def f(session):
            for o in session.query(Outage).all():
                print(o.owner.name)
        """,
    )
    assert [h.path[0] for h in hits] == ["Outage.owner"]


def test_a_class_without_a_table_is_not_a_model(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            owner = relationship("User")
        """,
        """
        def f(session):
            for i in session.query(Incident).all():
                print(i.owner.name)
        """,
    )
    assert hits == []


def test_an_unsure_backref_is_not_typed(tmp_path: Path):
    """``backref`` onto a name two classes carry, which the declaring module
    does not import: the backref may be on either, so neither reports it."""
    _require_python()
    for name in ("a.py", "b.py"):
        _write(tmp_path, name, 'class Child:\n    __tablename__ = "children"\n')
    parent = _write(
        tmp_path,
        "parent.py",
        """
        class Parent:
            __tablename__ = "parents"
            children = relationship("Child", backref="parent")
        """,
    )
    loop = _write(
        tmp_path,
        "loop.py",
        """
        from a import Child

        def f(session):
            for c in session.query(Child).all():
                print(c.parent.name)
        """,
    )
    files = [_ParsedFile(_FileInfo(n, str(tmp_path / n), "python")) for n in ("a.py", "b.py")]
    fcx = FileComplexity(functions=[], classes=[])
    collect_lazy_loads([(loop, fcx)], [*files, parent, loop])
    assert [h for h in fcx.perf_hits if h.kind == _KIND] == []


# -- Django positives ---------------------------------------------------------


def test_django_objects_filter(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        """
        import sqlite3

        def f():
            for i in Issue.objects.filter(open=True).all():
                print(i.project.name)
        """,
    )
    assert len(hits) == 1
    assert hits[0].path == ("Issue.project", 'select_related("project")', "django")
    assert hits[0].loop.magnitude == "grows_with_data"


def test_django_reverse_default_related_name(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)

        class Project(models.Model):
            pass
        """,
        """
        import sqlite3

        def f():
            for p in Project.objects.all():
                print(p.issue_set.count())
        """,
    )
    assert len(hits) == 1
    assert hits[0].path == ("Project.issue_set", 'prefetch_related("issue_set")', "django")


def test_django_related_name(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project, related_name="issues")

        class Project(models.Model):
            pass
        """,
        """
        def f():
            for p in Project.objects.all():
                print(p.issues.count())
        """,
    )
    assert len(hits) == 1
    assert hits[0].path == ("Project.issues", 'prefetch_related("issues")', "django")


def test_django_m2m_all(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            tags = models.ManyToManyField(Tag)
        """,
        """
        def f():
            for i in Issue.objects.all():
                print(i.tags.all())
        """,
    )
    assert len(hits) == 1
    assert hits[0].path == ("Issue.tags", 'prefetch_related("tags")', "django")


def test_django_refinement(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        """
        def f():
            qs = Issue.objects.filter(open=True)
            qs = qs.filter(assigned=True)
            for i in qs:
                print(i.project.name)
        """,
    )
    assert len(hits) == 1


# -- Django negatives ----------------------------------------------------------


def test_django_select_related_no_args(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        """
        def f():
            for i in Issue.objects.select_related().all():
                print(i.project.name)
        """,
    )
    assert hits == []


def test_django_select_related_named(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        """
        def f():
            for i in Issue.objects.select_related("project"):
                print(i.project.name)
        """,
    )
    assert hits == []


def test_django_prefetch_related_prefetch_object(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            tags = models.ManyToManyField(Tag)
        """,
        """
        def f():
            for i in Issue.objects.prefetch_related(Prefetch("tags")):
                print(i.tags.all())
        """,
    )
    assert hits == []


def test_django_values_no_hit(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        """
        def f():
            for i in Issue.objects.values("id"):
                print(i.project)
        """,
    )
    assert hits == []


def test_django_fk_id_no_hit(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        """
        def f():
            for i in Issue.objects.all():
                print(i.project_id)
        """,
    )
    assert hits == []


def test_django_related_name_plus_no_reverse(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project, related_name="+")

        class Project(models.Model):
            pass
        """,
        """
        def f():
            for p in Project.objects.all():
                print(p.issue_set.count())
        """,
    )
    assert hits == []


# -- shape --------------------------------------------------------------------


def test_one_hit_per_loop_with_two_lazy_accesses(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
            team = relationship("Team")
        """,
        """
        def f(session):
            for i in session.query(Incident).all():
                print(i.owner.name, i.team.name)
        """,
    )
    assert len(hits) == 1


# -- model index: byte prefilter ----------------------------------------------


def test_model_index_only_built_from_prefiltered_files(tmp_path: Path):
    _require_python()
    with_orm = _write(
        tmp_path,
        "with_orm.py",
        """
        from django.db import models

        class Incident(models.Model):
            owner = models.ForeignKey("User", on_delete=models.CASCADE)
        """,
    )
    without_orm = _write(
        tmp_path,
        "without_orm.py",
        """
        class Plain:
            name = "x"
        """,
    )
    index = build_model_index([with_orm, without_orm], lambda p: Path(p).read_bytes())
    assert "Incident" in index.models
    assert "Plain" not in index.models


def test_django_manager_write_no_hit(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        from django.db import models

        class Tag(models.Model):
            pass

        class Rule(models.Model):
            tags = models.ManyToManyField(Tag)
        """,
        """
        def f(tag):
            for r in Rule.objects.filter(active=True):
                r.tags.add(tag)
            for r in Rule.objects.all():
                r.tags.all().update(name="x")
        """,
    )
    assert hits == []


# -- review fixes --------------------------------------------------------------


def test_sa_option_from_a_helper_hides_the_load(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Order:
            __tablename__ = "orders"
            items = relationship("Item")
        """,
        """
        def f(session):
            for o in session.query(Order).options(eager_items()).all():
                print(o.items)
            for o in session.query(Order).options(load_only("id")).all():
                print(o.items)
        """,
    )
    assert [h.line for h in hits] == [6]


def test_django_splat_select_related_hides_the_load(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        from django.db import models

        class Order(models.Model):
            customer = models.ForeignKey("Customer", on_delete=models.CASCADE)
        """,
        """
        def f(fields):
            for o in Order.objects.select_related(*fields):
                print(o.customer)
        """,
    )
    assert hits == []


def test_django_eager_custom_manager_is_not_typed(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        from django.db import models

        class OrderManager(models.Manager):
            def get_queryset(self):
                return super().get_queryset().select_related("customer")

        class Order(models.Model):
            customer = models.ForeignKey("Customer", on_delete=models.CASCADE)
            objects = OrderManager()

        class RushOrder(Order):
            pass

        class Invoice(models.Model):
            customer = models.ForeignKey("Customer", on_delete=models.CASCADE)
            objects = PlainQuerySet.as_manager()
        """,
        """
        def f():
            for o in Order.objects.all():
                print(o.customer)
            for o in RushOrder.objects.all():
                print(o.customer)
            for i in Invoice.objects.all():
                print(i.customer)
        """,
    )
    assert [h.path[0] for h in hits] == ["Invoice.customer"]


def test_model_index_keeps_one_name_in_two_orms_apart(tmp_path: Path):
    _require_python()
    a = _write(
        tmp_path,
        "a.py",
        'class Item:\n    __tablename__ = "items"\n    variants = relationship("Variant")\n',
    )
    b = _write(
        tmp_path,
        "b.py",
        'from django.db import models\n\nclass Item(models.Model):\n'
        '    variants = models.ManyToManyField("Variant")\n',
    )
    index = build_model_index([a, b], lambda p: Path(p).read_bytes())
    assert {r.orm for r in index.relations["Item"].values()} == {"django"}
    assert {r.orm for r in index.sqlalchemy_relations("a.py::Item").values()} == {"sqlalchemy"}


def test_loop_target_rebound_by_inner_for_no_hit(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        class Order:
            __tablename__ = "orders"
            items = relationship("Item")
            parts = relationship("Part")
        """,
        """
        def f(session):
            for o in session.query(Order).all():
                for o in o.parts:
                    pass
                print(o.items)
        """,
    )
    assert hits == []


def test_fix_is_advisory_and_not_batchable():
    from repowise.core.analysis.health.perf.actionability import BATCHABLE_MARKERS, assess_fix

    fix = assess_fix(_KIND, (_KIND,), "db", [{}], cross_function=False).fix
    assert (fix.strategy, fix.safety) == ("eager_load_relationship", "advisory")
    assert _KIND not in BATCHABLE_MARKERS


# -- Django: how the per-row read queries, and one-row parents ------------------

_DJANGO_ORDER_MODELS = """
    # django
    class Event(models.Model):
        order = models.ForeignKey(Order, related_name="events")

    class Order(models.Model):
        pass
    """


@pytest.mark.parametrize(
    "read",
    [
        'o.events.filter(kind="x").first()',
        'o.events.exclude(kind="x").count()',
        'o.events.all().order_by("pk")',
        # A keyword or attribute spelled like the row is not a read of the row.
        "o.events.filter(o=other.o)",
    ],
)
def test_django_refined_manager_read_says_prefetch_with_to_attr(tmp_path: Path, read: str):
    hits = _hits(
        tmp_path,
        _DJANGO_ORDER_MODELS,
        f"""
        def f(other):
            for o in Order.objects.all():
                print({read})
        """,
    )
    assert len(hits) == 1
    subject, fix, _orm = hits[0].path
    assert subject == "Order.events"
    assert fix.startswith('prefetch_related(Prefetch("events", queryset=')
    assert 'to_attr="<name>"' in fix and fix.endswith("then read that list in the loop")


def test_django_manager_read_filtered_by_the_row_itself_no_hit(tmp_path: Path):
    # Each row filters by its own value: no one eager load replaces the queries.
    hits = _hits(
        tmp_path,
        _DJANGO_ORDER_MODELS,
        """
        def f():
            for o in Order.objects.all():
                print(o.events.filter(created__gte=o.created).count())
        """,
    )
    assert hits == []


@pytest.mark.parametrize("piece", [":1", "0:1", "0 : 1"])
def test_django_one_row_slice_no_hit(tmp_path: Path, piece: str):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        f"""
        def f():
            for i in Issue.objects.all()[{piece}]:
                print(i.project.name)
        """,
    )
    assert hits == []


def test_django_slice_of_many_rows_still_hits(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        """
        def f():
            for i in Issue.objects.all()[:20]:
                print(i.project.name)
        """,
    )
    assert len(hits) == 1


@pytest.mark.parametrize(
    "loop",
    [
        # The parent is one row from ``get``: its related rows are one query.
        "order = Order.objects.get(pk=1)\n    for e in order.events.all():\n        print(e.order.id)",
        # A page of a paginator is not typed to the model.
        "for o in Paginator(Order.objects.all(), 10).page(2):\n        print(o.events.count())",
    ],
    ids=["parent_from_get", "paginate"],
)
def test_django_untyped_parent_no_hit(tmp_path: Path, loop: str):
    hits = _hits(tmp_path, _DJANGO_ORDER_MODELS, f"def f():\n    {loop}\n")
    assert hits == []


def test_django_get_per_row_says_take_the_row_from_the_list(tmp_path: Path):
    hits = _hits(
        tmp_path,
        _DJANGO_ORDER_MODELS,
        """
        def f():
            for o in Order.objects.all():
                print(o.events.get(kind="x"))
        """,
    )
    assert len(hits) == 1
    fix = hits[0].path[1]
    assert "queryset=<a filter with the get() arguments>" in fix
    assert fix.endswith("then take the row from that list in the loop")


@pytest.mark.parametrize(
    "body",
    [
        # An alias of the row's value is still the row.
        "cutoff = o.created\n        print(o.events.filter(created__gte=cutoff).count())",
        # No prefetch serves values rows or iterator().
        'print(list(o.events.filter(kind="x").values("id")))',
        "print(list(o.events.values_list(\"id\")))",
        "print(list(o.events.iterator()))",
    ],
    ids=["alias", "values", "values_list", "manager_iterator"],
)
def test_django_manager_read_no_prefetch_serves_no_hit(tmp_path: Path, body: str):
    hits = _hits(
        tmp_path,
        _DJANGO_ORDER_MODELS,
        f"""
        def f():
            for o in Order.objects.all():
                {body}
        """,
    )
    assert hits == []


@pytest.mark.parametrize(
    "producer",
    [
        "Issue.objects.all()[4:5]",
        "Issue.objects.filter(pk=pk)",
        "Issue.objects.filter(id=pk)",
        "Issue.objects.filter(pk__exact=pk)",
        'Issue.objects.only("title")',
        'Issue.objects.defer("title")',
    ],
)
def test_django_one_row_or_unsafe_parent_no_hit(tmp_path: Path, producer: str):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        f"""
        def f(pk):
            for i in {producer}:
                print(i.project.name)
        """,
    )
    assert hits == []


def test_django_iterator_with_chunk_size_still_hits(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        """
        def f():
            for i in Issue.objects.all().iterator(chunk_size=500):
                print(i.project.name)
        """,
    )
    assert len(hits) == 1


@pytest.mark.parametrize(
    ("producer", "read", "hit"),
    [
        # select_related works with iterator(); prefetch_related needs a chunk_size.
        ("Order.objects.iterator()", "o.events.count()", False),
        ("Order.objects.iterator(chunk_size=500)", "o.events.count()", True),
        # A deferred column does not stop a prefetch of the rows' reverse key.
        ('Order.objects.only("id")', "o.events.count()", True),
    ],
)
def test_django_unsafe_parent_depends_on_the_eager_load(
    tmp_path: Path, producer: str, read: str, hit: bool
):
    hits = _hits(
        tmp_path,
        _DJANGO_ORDER_MODELS,
        f"""
        def f():
            for o in {producer}:
                print({read})
        """,
    )
    assert bool(hits) is hit


def test_django_foreign_key_read_on_iterator_rows_still_hits(tmp_path: Path):
    hits = _hits(
        tmp_path,
        """
        # django
        class Issue(models.Model):
            project = models.ForeignKey(Project)
        """,
        """
        def f():
            for i in Issue.objects.filter(open=True).iterator():
                print(i.project.name)
        """,
    )
    assert len(hits) == 1


def test_sa_model_imported_under_another_name_no_hit(tmp_path: Path):
    """``selectinload(Incident.owner)`` would not run where only ``Ticket`` is bound."""
    _require_python()
    models = _write(
        tmp_path,
        "models.py",
        """
        class Incident:
            __tablename__ = "incidents"
            owner = relationship("User")
        """,
    )
    loop = _write(
        tmp_path,
        "loop.py",
        """
        from models import Incident as Ticket

        def f(session):
            for t in session.query(Ticket).all():
                print(t.owner.name)
        """,
    )
    fcx = FileComplexity(functions=[], classes=[])
    collect_lazy_loads([(loop, fcx)], [models, loop])
    assert [h for h in fcx.perf_hits if h.kind == _KIND] == []
