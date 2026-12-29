"""Django QuerySets as statement sites, joined to statement texts Django compiled.

Every statement text below is what Django 6.1 sent to PostgreSQL 15 for the
QuerySet beside it, as ``pg_stat_statements`` normalised it (healthchecks'
models, compiled on a sandbox), with the table and column names shortened.
"""

from __future__ import annotations

import ast

from repowise.core.analysis.health.perf.orm_models import read_django_models
from repowise.core.evidence.statement_join import match_statement, statement_shape
from repowise.core.workspace.statement_sites import attach_functions, read_python_sites

MODELS = """
from django.db import models


class Project(models.Model):
    name = models.CharField(max_length=100)
    api_key = models.CharField(max_length=128)


class Check(models.Model):
    name = models.CharField(max_length=100)
    code = models.UUIDField(unique=True)
    project = models.ForeignKey(Project, models.CASCADE)
    status = models.CharField(max_length=6)


class Ping(models.Model):
    n = models.IntegerField(null=True)
    owner = models.ForeignKey(Check, models.CASCADE)
    created = models.DateTimeField()


class Channel(models.Model):
    project = models.ForeignKey(Project, models.CASCADE)
    checks = models.ManyToManyField(Check)
"""

_CHECK_COLS = '"api_check"."id", "api_check"."name", "api_check"."code", "api_check"."project_id", "api_check"."status"'
_PING_COLS = '"api_ping"."id", "api_ping"."n", "api_ping"."owner_id", "api_ping"."created"'
ITERATE = f'SELECT {_CHECK_COLS} FROM "api_check" WHERE "api_check"."project_id" = $1'
ITERATE_TWO = f'SELECT {_CHECK_COLS} FROM "api_check" WHERE ("api_check"."project_id" = $1 AND "api_check"."status" = $2)'
GET_CODE = f'SELECT {_CHECK_COLS} FROM "api_check" WHERE "api_check"."code" = $1::uuid LIMIT $2'
GET_PK = f'SELECT {_CHECK_COLS} FROM "api_check" WHERE "api_check"."id" = $1 LIMIT $2'
COUNT = 'SELECT COUNT(*) AS "__count" FROM "api_check" WHERE "api_check"."project_id" = $1'
COUNT_TWO = 'SELECT COUNT(*) AS "__count" FROM "api_check" WHERE ("api_check"."project_id" = $1 AND "api_check"."status" = $2)'
EXISTS = 'SELECT $1 AS "a" FROM "api_check" WHERE ("api_check"."project_id" = $2 AND "api_check"."status" = $3) LIMIT $4'
VALUES = 'SELECT "api_check"."id" AS "id", "api_check"."name" AS "name" FROM "api_check" WHERE ("api_check"."project_id" = $1 AND "api_check"."status" = $2)'
PINGS_OF = f'SELECT {_PING_COLS} FROM "api_ping" WHERE "api_ping"."owner_id" = $1'
PINGS_OF_N = f'SELECT {_PING_COLS} FROM "api_ping" WHERE ("api_ping"."owner_id" = $1 AND "api_ping"."n" = $2)'
LIST_ALL = f'SELECT {_CHECK_COLS} FROM "api_check"'


def _spans(texts: dict[str, str]) -> dict[str, list[tuple[int, int, str]]]:
    out: dict[str, list[tuple[int, int, str]]] = {}
    for path, text in texts.items():
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.setdefault(path, []).append(
                    (node.lineno, node.end_lineno or node.lineno, f"{path}::{node.name}")
                )
    return out


def _sites(views: str, **more: str):
    texts = {"api/models.py": MODELS, "api/views.py": views, **more}
    return attach_functions(read_python_sites(texts), _spans(texts))


def _issuer(views: str, statement: str, **more: str) -> tuple[str | None, str | None]:
    match = match_statement(statement_shape(statement), _sites(views, **more))
    return match.issuer, match.symbol_id


VIEW = """
from api.models import Check, Ping


def dashboard(request, project):
    q = Check.objects.filter(project=project)
    if request.GET.get("status"):
        q = q.filter(status=request.GET["status"])
    return render(request, "x.html", {"n": len(list(q))})


def counts(project):
    return Check.objects.filter(project=project, status="up").count()
"""


def test_a_queryset_names_the_function_that_evaluates_it() -> None:
    assert _issuer(VIEW, ITERATE_TWO) == ("function", "api/views.py::dashboard")
    assert _issuer(VIEW, COUNT_TWO) == ("function", "api/views.py::counts")


def test_a_filter_on_the_foreign_key_alone_stays_open_to_the_reverse_manager() -> None:
    # ``project.check_set.all`` or ``.count`` in a template sends the same text.
    assert _issuer(VIEW, ITERATE)[0] == "ambiguous"
    assert _issuer(VIEW.replace(', status="up"', ""), COUNT)[0] == "ambiguous"


def test_a_load_by_primary_key_is_never_named() -> None:
    view = (
        "from api.models import Check\n\n\ndef one(pk):\n    return Check.objects.get(id=pk).name\n"
    )
    assert _issuer(view, GET_PK)[0] == "ambiguous"


def test_get_exists_values_and_shortcuts() -> None:
    view = """
from django.shortcuts import get_object_or_404
from api.models import Check


def by_code(code):
    return get_object_or_404(Check, code=code).name


def any_checks(project):
    return Check.objects.filter(project=project, status="up").exists()


def names(project):
    return [r["name"] for r in Check.objects.filter(project=project, status="up").values("id", "name")]
"""
    assert _issuer(view, GET_CODE) == ("function", "api/views.py::by_code")
    assert _issuer(view, EXISTS) == ("function", "api/views.py::any_checks")
    assert _issuer(view, VALUES) == ("function", "api/views.py::names")


def test_a_queryset_that_leaves_its_function_stays_open() -> None:
    view = """
from api.models import Check


def page(request, project):
    checks = Check.objects.filter(project=project, status="up")
    return render(request, "x.html", {"checks": checks})


def helper(project):
    return Check.objects.filter(project=project, status="up")
"""
    assert _issuer(view, ITERATE_TWO)[0] == "ambiguous"


def test_a_model_handed_to_unknown_code_stays_open() -> None:
    view = """
from api.models import Check


def everything():
    return list(Check.objects.all())


def export():
    run_export(Check)
"""
    assert _issuer(view, LIST_ALL)[0] == "ambiguous"
    alone = "from api.models import Check\n\n\ndef everything():\n    return list(Check.objects.all())\n"
    assert _issuer(alone, LIST_ALL) == ("function", "api/views.py::everything")


def test_the_admin_change_list_keeps_its_filters_open() -> None:
    view = "from api.models import Check\n\n\ndef everything():\n    return list(Check.objects.all())\n"
    admin = """
from django.contrib import admin
from api.models import Check


@admin.register(Check)
class ChecksAdmin(admin.ModelAdmin):
    list_filter = ("status",)
"""
    # The change list sends every row (no WHERE) too: never named.
    assert _issuer(view, LIST_ALL, **{"api/admin.py": admin})[0] == "ambiguous"
    # A filter the admin cannot send still names its function.
    assert _issuer(VIEW, ITERATE_TWO, **{"api/admin.py": admin}) == (
        "function",
        "api/views.py::dashboard",
    )


def test_a_reverse_foreign_key_load_names_its_relationship() -> None:
    view = """
from api.models import Check


def log(check, n):
    return list(check.ping_set.filter(n=n))
"""
    # Only the per-row load ``check.ping_set.all()`` (a template) can send this text.
    assert _issuer(view, PINGS_OF) == ("relationship", "api/models.py::Check::ping_set")
    assert _issuer(view, PINGS_OF_N) == ("function", "api/views.py::log")
    same = view + "\n\ndef all_pings(check):\n    return list(Ping.objects.filter(owner=check))\n"
    assert _issuer(same, PINGS_OF)[0] == "ambiguous"


def test_a_custom_manager_leaves_filters_open() -> None:
    models = MODELS.replace(
        "class Check(models.Model):",
        "class Live(models.Manager):\n    def get_queryset(self):\n"
        "        return super().get_queryset().filter(status='up')\n\n\n"
        "class Check(models.Model):\n    objects = Live()",
    )
    view = "from api.models import Check\n\n\ndef one(project):\n    return list(Check.objects.filter(project=project))\n"
    sites = attach_functions(
        read_python_sites({"api/models.py": models, "api/views.py": view}),
        _spans({"api/views.py": view}),
    )
    site = next(s for s in sites if s.via == "model")
    assert site.filters is not None and not site.filters.closed


def test_a_model_named_in_settings_stays_open() -> None:
    settings = 'AUTH_USER_MODEL = "api.Project"\n'
    view = "from api.models import Project\n\n\ndef keyed(key):\n    return Project.objects.get(api_key=key)\n"
    statement = 'SELECT "api_project"."id", "api_project"."name", "api_project"."api_key" FROM "api_project" WHERE "api_project"."api_key" = $1 LIMIT $2'
    assert _issuer(view, statement) == ("function", "api/views.py::keyed")
    assert _issuer(view, statement, **{"app/settings.py": settings})[0] == "ambiguous"


def test_writes_are_never_named() -> None:
    view = "from api.models import Check\n\n\ndef rename(pk):\n    Check.objects.filter(id=pk).update(name='x')\n"
    assert (
        _issuer(view, 'UPDATE "api_check" SET "name" = $1 WHERE "api_check"."id" = $2')[0]
        == "ambiguous"
    )


def test_a_form_class_is_not_a_model() -> None:
    texts = {
        "api/models.py": MODELS,
        "api/forms.py": "from django import forms\n\n\nclass F(forms.Form):\n    name = forms.CharField()\n",
    }
    models = read_django_models(texts)
    assert sorted(m.table for m in models.models.values()) == [
        "api_channel", "api_check", "api_ping", "api_project",
    ]  # fmt: skip


def test_tables_follow_db_table_app_label_abstract_and_proxy() -> None:
    texts = {
        "shop/apps.py": "from django.apps import AppConfig\n\n\nclass C(AppConfig):\n    label = 'store'\n",
        "shop/models.py": """
from django.db import models


class Stamped(models.Model):
    created = models.DateTimeField()

    class Meta:
        abstract = True


class Order(Stamped):
    total = models.IntegerField(db_column="amount")


class Line(models.Model):
    order = models.ForeignKey(Order, models.CASCADE, related_name="lines")

    class Meta:
        db_table = "order_lines"


class Big(Order):
    class Meta:
        proxy = True


class Special(Order):
    extra = models.TextField()
""",
    }
    models = {m.name: m for m in read_django_models(texts).models.values()}
    assert models["Order"].table == "store_order"
    assert models["Order"].columns == ("id", "created", "amount") and models["Order"].complete
    assert models["Line"].table == "order_lines"
    assert models["Big"].table == "store_order"
    assert not models["Special"].complete  # multi-table: its selects join the parent
    assert "Stamped" not in models


def test_a_table_named_by_a_setting_is_not_read() -> None:
    texts = {
        "wiki/models.py": """
from django.conf import settings
from django.db import models


class Article(models.Model):
    class Meta:
        app_label = settings.APP_LABEL


class Page(models.Model):
    class Meta:
        db_table = settings.PAGE_TABLE
"""
    }
    models = {m.name: m for m in read_django_models(texts).models.values()}
    assert models["Article"].table is None
    assert models["Page"].table is None


def test_a_data_migration_issues_no_sites() -> None:
    # It runs once, at deploy, on historical models (a ceiling, documented).
    migration = """
def forwards(apps, schema_editor):
    Check = apps.get_model("api", "Check")
    for check in Check.objects.filter(status="up"):
        check.save()
"""
    sites = read_python_sites({"api/models.py": MODELS, "api/migrations/0002_fill.py": migration})
    assert not [s for s in sites if s.file_path.endswith("0002_fill.py")]


def test_a_repo_without_django_models_gets_no_django_sites() -> None:
    texts = {"app/db.py": "def f(c):\n    c.execute('SELECT a FROM t WHERE b = %s', (1,))\n"}
    assert all(s.via == "sql" for s in read_python_sites(texts))


BY_STATUS = f'SELECT {_CHECK_COLS} FROM "api_check" WHERE "api_check"."status" = $1'


def test_a_queryset_that_may_be_the_value_of_an_or_is_not_sent_there() -> None:
    view = (
        "from api.models import Check\n\n\n"
        "def pick(flag):\n    return flag or Check.objects.filter(status='up')\n"
    )
    assert _issuer(view, BY_STATUS)[0] != "function"
    tested = view.replace("return flag or", "if flag or").replace(
        "'up')\n", "'up'):\n        return 1\n"
    )
    assert _issuer(tested, BY_STATUS) == ("function", "api/views.py::pick")


def test_an_iterator_sends_where_it_is_consumed() -> None:
    returned = (
        "from api.models import Check\n\n\n"
        "def rows():\n    return Check.objects.filter(status='up').iterator()\n"
    )
    assert _issuer(returned, BY_STATUS)[0] != "function"
    looped = returned.replace("return Check", "for c in Check").replace(
        ".iterator()\n", ".iterator():\n        print(c)\n"
    )
    assert _issuer(looped, BY_STATUS) == ("function", "api/views.py::rows")


def test_a_relation_name_on_an_unknown_value_stays_open_until_django_shows() -> None:
    view = (
        "from api.models import Check\n\n\n"
        "def plain(w):\n    return list(w.checks.filter(status='up'))\n\n\n"
        "def django(w):\n    return list(w.checks.values_list('code'))\n"
    )
    sites = [s for s in _sites(view) if s.file_path == "api/views.py"]
    assert {s.via for s in sites if s.line == 5} == {"open"}
    assert {s.via for s in sites if s.line == 9} == {"model"}


def test_a_foreign_key_to_another_field_keeps_lookups_on_it_unnamed() -> None:
    models = MODELS + (
        "\n\nclass Token(models.Model):\n"
        "    check = models.ForeignKey(Check, models.CASCADE, to_field='code')\n"
    )
    view = "from api.models import Check\n\n\ndef one(code):\n    return Check.objects.get(code=code)\n"
    texts = {"api/models.py": models, "api/views.py": view}
    sites = attach_functions(read_python_sites(texts), _spans(texts))
    assert match_statement(statement_shape(GET_CODE), sites).issuer != "function"
    assert _issuer(view, GET_CODE) == ("function", "api/views.py::one")


def test_get_list_or_404_sends_its_lookups() -> None:
    view = (
        "from django.shortcuts import get_list_or_404\n"
        "from api.models import Check\n\n\n"
        "def up():\n    return get_list_or_404(Check, status='up')\n"
    )
    assert _issuer(view, BY_STATUS) == ("function", "api/views.py::up")
    assert _issuer(view, LIST_ALL)[0] != "function"


def test_a_comment_naming_django_does_not_make_a_model() -> None:
    other = (
        "# django migration notes\nfrom app.db import Model\n\n\n"
        "class Event(Model):\n    name = Column(String)\n"
    )
    assert read_django_models({"app/models.py": other}).models == {}


def test_a_file_importing_django_can_move_the_sites(tmp_path) -> None:
    from repowise.core.workspace.statement_sites import _touches

    (tmp_path / "shop").mkdir()
    (tmp_path / "shop/apps.py").write_text(
        "from django.apps import AppConfig\n\n\nclass Shop(AppConfig):\n    label = 'market'\n"
    )
    (tmp_path / "shop/notes.py").write_text("# django is not imported here\n")
    assert _touches(tmp_path, ["shop/apps.py"], {})
    assert not _touches(tmp_path, ["shop/notes.py"], {})


NAMED = f'SELECT {_CHECK_COLS} FROM "api_check" WHERE "api_check"."name" = $1'


def test_a_method_on_a_relation_name_of_an_unknown_value_names_nothing() -> None:
    split = "class Thing:\n    def f(self, obj):\n        for x in obj.checks.split(','):\n            print(x)\n"
    assert _issuer(split, NAMED)[0] != "function"
    held = "class Registry:\n    def run(self):\n        for c in self.checks.values():\n            c()\n"
    assert {s.via for s in _sites(held) if s.file_path == "api/views.py"} <= {"open"}


def test_a_queryset_a_nested_function_reads_stays_open() -> None:
    view = (
        "from api.models import Ping\n\n\ndef f(c, n):\n"
        "    qs = Ping.objects.filter(owner=c, n=n)\n\n"
        "    def inner():\n        return list(qs)\n\n    return inner\n\n\n"
        "def g(c, n):\n    return list(Ping.objects.filter(owner=c, n=n))\n"
    )
    assert _issuer(view, PINGS_OF_N)[0] == "ambiguous"


def test_a_child_model_instance_reads_its_parents_relations() -> None:
    models = MODELS + "\n\nclass SubCheck(Check):\n    extra = models.IntegerField()\n"
    view = (
        "from api.models import SubCheck, Ping\n\n\ndef f(pk, n):\n"
        "    c = SubCheck.objects.get(pk=pk)\n    return list(c.ping_set.filter(n=n))\n\n\n"
        "def g(c, n):\n    return list(Ping.objects.filter(owner=c, n=n))\n"
    )
    assert _issuer(view, PINGS_OF_N, **{"api/models.py": models})[0] == "ambiguous"


def test_a_proxy_with_its_own_manager_leaves_filters_open() -> None:
    models = MODELS + (
        "\n\nclass UpCheck(Check):\n    objects = UpManager()\n\n"
        "    class Meta:\n        proxy = True\n"
    )
    view = (
        "from api.models import Check, UpCheck\n\n\ndef f(p):\n"
        "    return list(UpCheck.objects.filter(project=p))\n\n\n"
        "def h(p):\n    return list(Check.objects.filter(project=p, status='up'))\n"
    )
    assert _issuer(view, ITERATE_TWO, **{"api/models.py": models})[0] == "ambiguous"


def test_in_bulk_sends_the_queryset_it_is_given() -> None:
    view = (
        "from api.models import Check, Ping\n\n\ndef f(c, n):\n"
        "    return Check.objects.in_bulk(Ping.objects.filter(owner=c, n=n).values_list('owner_id', flat=True))\n\n\n"
        "def g(c, n):\n    return list(Ping.objects.filter(owner=c, n=n).values_list('owner_id', flat=True))\n"
    )
    shape = statement_shape(PINGS_OF_N.replace(_PING_COLS, '"api_ping"."owner_id"'))
    assert match_statement(shape, _sites(view)).issuer != "function"


def test_odd_shapes_do_not_stop_the_read() -> None:
    chained = "from api.models import Check\n\n\ndef f(img):\n    w, h = size = img.size\n    return size\n"
    assert _sites(chained)
    one = (
        "from django.db import models\nfrom lib import B\n\n\nclass A(B, models.Model):\n"
        "    x = models.IntegerField()\n\n    class Meta:\n        abstract = True\n"
    )
    two = (
        "from django.db import models\nfrom lib import A\n\n\nclass B(A, models.Model):\n"
        "    y = models.IntegerField()\n\n    class Meta:\n        abstract = True\n\n\n"
        "class C(B):\n    pass\n"
    )
    assert read_django_models({"x/models.py": one, "y/models.py": two}).models


def test_an_iterator_wrapped_but_not_advanced_names_nothing() -> None:
    view = (
        "from api.models import Check\n\n\n"
        "def rows():\n    return iter(Check.objects.filter(status='up').iterator())\n"
    )
    assert _issuer(view, BY_STATUS)[0] != "function"


def test_a_method_on_an_or_is_not_followed() -> None:
    view = (
        "from api.models import Check\n\n\ndef f(flag, p):\n"
        "    return list((flag or Check.objects.filter(status='up')).filter(project=p))\n\n\n"
        "def g(p):\n    return list(Check.objects.filter(status='up', project=p))\n"
    )
    assert _issuer(view, ITERATE_TWO)[0] == "ambiguous"


def test_a_known_instance_reads_only_its_own_relations() -> None:
    models = MODELS + "\n\nclass Other(models.Model):\n    label = models.CharField(max_length=9)\n"
    view = (
        "from api.models import Other\n\n\ndef f(pk, n):\n"
        "    return list(Other.objects.get(pk=pk).ping_set.filter(n=n))\n"
    )
    sites = _sites(view, **{"api/models.py": models})
    assert not [s for s in sites if s.file_path == "api/views.py" and s.name == "api_ping"]


def test_the_default_manager_name_picks_the_default() -> None:
    models = MODELS.replace(
        "    status = models.CharField(max_length=6)\n",
        "    status = models.CharField(max_length=6)\n    preview = models.Manager()\n"
        "    objects = UpManager()\n\n    class Meta:\n        default_manager_name = 'objects'\n",
    )
    found = read_django_models({"api/models.py": models}).models["api/models.py::Check"]
    assert next(iter(found.managers)) == "objects" and found.managers["objects"]


def test_in_bulk_filters_its_field() -> None:
    view = (
        "from api.models import Check\n\n\n"
        "def f(codes):\n    return Check.objects.in_bulk(codes, field_name='code')\n"
    )
    site = next(s for s in _sites(view) if s.file_path == "api/views.py")
    assert site.filters is not None and site.filters.required == frozenset({"code"})


def test_more_odd_shapes_do_not_stop_the_read(tmp_path) -> None:
    from repowise.core.workspace.statement_sites import _touches

    assert _sites(
        "from api.models import Check\n\n\ndef f(o):\n    () = size = o.t()\n    return size\n"
    )
    aliased = MODELS.replace(
        "from django.db import models", "import os, django.db.models as models"
    )
    assert read_django_models({"api/models.py": aliased}).models
    assert _touches(tmp_path, ["shop/apps.py"], {})


def test_an_import_inside_a_function_is_read_however_its_name_is_spelled() -> None:
    # Python reads the full-width letter as ``C`` (NFKC): the tree says ``C`` in both places.
    for bound, used in (("C", "C"), ("\uff23", "C"), ("C", "\uff23")):
        view = (
            f"def f(p):\n    if p:\n        from api.models import Check as {bound}\n\n"
            f"        return list({used}.objects.filter(project=p))\n\n\n"
            "def g(p):\n    return list(C.objects.all())\n"
        )
        lines = [s.line for s in _sites(view) if s.file_path == "api/views.py"]
        assert lines == [5]  # ``g`` binds no ``C``
