"""Django loads an installed app's convention modules by name.

From healthchecks: ``hc/*/admin.py``, ``hc/front/models.py``, ``apps.py``,
``management/commands/*.py`` and ``templatetags/*.py`` have no importer, so
each was reported as an unreachable file, and the ``AppConfig`` classes and
the admin ``Media`` inner classes as unused exports.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.dynamic_hints import HintRegistry
from repowise.core.ingestion.dynamic_hints.django import DjangoDynamicHints

_ADMIN = """from django.contrib import admin
from .models import Item, Order


@admin.register(Item)
class ItemAdmin(admin.ModelAdmin):
    class Media:
        css = {"all": ("item.css",)}


class OrderAdmin(admin.ModelAdmin):
    pass


admin.site.register(Order, OrderAdmin)


class UnregisteredAdmin(admin.ModelAdmin):
    pass


def dead_helper():
    return 1
"""

_APPS = """from django.apps import AppConfig


class ShopConfig(AppConfig):
    name = "proj.shop"


def unused_in_apps():
    return 2
"""

_APP_FILES = {
    "__init__.py": "",
    "admin.py": _ADMIN,
    "apps.py": _APPS,
    "models.py": "class Item:\n    pass\n\n\nclass Order:\n    pass\n",
    "signals.py": "def on_save():\n    return 3\n",
    "views.py": "def index():\n    return 4\n",
    "templatetags/__init__.py": "",
    "templatetags/extras.py": "X = 1\n",
    "templatetags/nested/deep.py": "Y = 1\n",
    "management/__init__.py": "",
    "management/commands/__init__.py": "",
    "management/commands/prune.py": "class Command:\n    pass\n",
    "management/commands/_shared.py": "Z = 1\n",
}


def _write(root: Path, rel: str, text: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _project(root: Path, settings: str, settings_path: str = "proj/settings.py") -> None:
    _write(root, "proj/__init__.py")
    for rel, text in _APP_FILES.items():
        _write(root, f"proj/shop/{rel}", text)
    _write(root, settings_path, settings)


def _edges(root: Path, source: str = "proj/settings.py") -> dict[str, tuple[str, tuple[str, ...]]]:
    return {
        e.target: (e.edge_type, e.imported_names)
        for e in DjangoDynamicHints().extract(root)
        if e.source == source
    }


_SHOP_EDGES = {
    "proj/shop/__init__.py": ("dynamic_imports", ()),
    "proj/shop/admin.py": ("dynamic_uses", ("ItemAdmin", "Media", "OrderAdmin")),
    "proj/shop/apps.py": ("dynamic_uses", ("ShopConfig",)),
    "proj/shop/models.py": ("dynamic_imports", ()),
    "proj/shop/templatetags/extras.py": ("dynamic_imports", ()),
    "proj/shop/management/commands/prune.py": ("dynamic_imports", ()),
}


def test_installed_app_convention_modules_get_edges(tmp_path: Path) -> None:
    _project(tmp_path, 'INSTALLED_APPS = ("django.contrib.admin", "proj.shop")\n')
    # No edge to signals, views, a nested templatetags module, a ``_`` command.
    assert _edges(tmp_path) == _SHOP_EDGES


def test_extended_and_summed_settings_are_read(tmp_path: Path) -> None:
    _project(tmp_path, 'BASE = ["django.contrib.admin"]\nINSTALLED_APPS = BASE + ["proj.shop"]\n')
    assert _edges(tmp_path) == _SHOP_EDGES
    _write(tmp_path, "proj/settings.py", 'INSTALLED_APPS = []\nINSTALLED_APPS += ["proj.shop"]\n')
    assert _edges(tmp_path) == _SHOP_EDGES


def test_split_settings_link_from_each_file_that_installs_the_app(tmp_path: Path) -> None:
    _project(tmp_path, 'INSTALLED_APPS = ["proj.shop"]\n', "proj/settings/base.py")
    _write(tmp_path, "proj/settings/__init__.py")
    _write(tmp_path, "proj/settings/dev.py", "DEBUG = True\n")
    assert _edges(tmp_path, "proj/settings/base.py") == _SHOP_EDGES
    assert _edges(tmp_path, "proj/settings/dev.py") == {}


def test_an_app_config_path_names_the_app_package(tmp_path: Path) -> None:
    _project(tmp_path, 'INSTALLED_APPS = ["proj.shop.apps.ShopConfig"]\n')
    assert "proj/shop/admin.py" in _edges(tmp_path)


def test_an_apps_package_config_path_names_the_app_package(tmp_path: Path) -> None:
    _project(tmp_path, 'INSTALLED_APPS = ["proj.shop.apps.ShopConfig"]\n')
    (tmp_path / "proj/shop/apps.py").unlink()
    _write(tmp_path, "proj/shop/apps/__init__.py", _APPS)
    _write(tmp_path, "proj/shop/apps/admin.py", "")
    edges = _edges(tmp_path)
    assert "proj/shop/admin.py" in edges
    assert "proj/shop/apps/admin.py" not in edges


def test_an_app_not_installed_gets_no_edges(tmp_path: Path) -> None:
    _project(tmp_path, 'INSTALLED_APPS = ["django.contrib.admin"]\n')
    assert _edges(tmp_path) == {}


def test_a_repo_without_django_settings_gets_no_edges(tmp_path: Path) -> None:
    for rel, text in _APP_FILES.items():
        _write(tmp_path, f"shop/{rel}", text)
    assert DjangoDynamicHints().extract(tmp_path) == []


def _dead_code(repo: Path) -> set[tuple[DeadCodeKind, str, str | None]]:
    builder = GraphBuilder(repo_path=repo)
    parser = ASTParser()
    paths = []
    for fi in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
        paths.append(fi.path)
    builder.build()
    builder.add_dynamic_edges(HintRegistry().extract_all(repo, file_paths=paths))
    report = DeadCodeAnalyzer(builder.graph(), git_meta_map={}).analyze(
        {"detect_zombie_packages": False, "min_confidence": 0.0}
    )
    return {(f.kind, f.file_path, f.symbol_name) for f in report.findings}


def test_only_what_django_loads_counts_as_used(tmp_path: Path) -> None:
    _project(tmp_path, 'INSTALLED_APPS = ["proj.shop"]\n')
    found = _dead_code(tmp_path)
    unreachable = {path for kind, path, _ in found if kind is DeadCodeKind.UNREACHABLE_FILE}
    assert unreachable >= {
        "proj/shop/signals.py",
        "proj/shop/views.py",
        "proj/shop/templatetags/nested/deep.py",
        "proj/shop/management/commands/_shared.py",
    }
    assert not unreachable & {
        "proj/shop/admin.py",
        "proj/shop/apps.py",
        "proj/shop/models.py",
        "proj/shop/templatetags/extras.py",
        "proj/shop/management/commands/prune.py",
    }
    exports = {(path, name) for kind, path, name in found if kind is DeadCodeKind.UNUSED_EXPORT}
    # A dead helper beside the classes Django uses is still reported.
    assert {
        ("proj/shop/admin.py", "dead_helper"),
        ("proj/shop/admin.py", "UnregisteredAdmin"),
        ("proj/shop/apps.py", "unused_in_apps"),
    } <= exports
    assert not exports & {
        ("proj/shop/admin.py", "ItemAdmin"),
        ("proj/shop/admin.py", "Media"),
        ("proj/shop/admin.py", "OrderAdmin"),
        ("proj/shop/apps.py", "ShopConfig"),
    }


# Django loads these three settings by dotted member path: a middleware class,
# an auth backend class, a context processor function. Only the module exists
# as a file, so the whole string used to resolve to nothing and the file got
# no edge (issue #8303).
_LOADED_BY_DOTTED_PATH = {
    "app/__init__.py": "",
    "app/middleware.py": "class TimingMiddleware:\n    pass\n",
    "app/backends.py": "class EmailBackend:\n    pass\n",
    "app/context_processors.py": "def site(request):\n    return {}\n",
}

_SETTINGS = """INSTALLED_APPS = ["app"]
MIDDLEWARE = ["app.middleware.TimingMiddleware"]
AUTHENTICATION_BACKENDS = ["app.backends.EmailBackend"]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "OPTIONS": {"context_processors": ["app.context_processors.site"]},
}]
"""


def _dotted_project(root: Path, settings: str) -> None:
    for rel, text in _LOADED_BY_DOTTED_PATH.items():
        _write(root, rel, text)
    _write(root, "settings.py", settings)


def test_middleware_class_path_names_its_module(tmp_path: Path) -> None:
    _dotted_project(tmp_path, _SETTINGS)
    assert _edges(tmp_path, "settings.py")["app/middleware.py"] == (
        "dynamic_uses",
        ("TimingMiddleware",),
    )


def test_authentication_backend_class_path_names_its_module(tmp_path: Path) -> None:
    _dotted_project(tmp_path, _SETTINGS)
    assert _edges(tmp_path, "settings.py")["app/backends.py"] == (
        "dynamic_uses",
        ("EmailBackend",),
    )


def test_context_processor_path_names_its_module(tmp_path: Path) -> None:
    _dotted_project(tmp_path, _SETTINGS)
    assert _edges(tmp_path, "settings.py")["app/context_processors.py"] == (
        "dynamic_uses",
        ("site",),
    )


def test_third_party_middleware_and_context_processor_get_no_edge(tmp_path: Path) -> None:
    _dotted_project(
        tmp_path,
        'MIDDLEWARE = ["django.middleware.security.SecurityMiddleware"]\n'
        'AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.ModelBackend"]\n'
        "TEMPLATES = [{\n"
        '    "OPTIONS": {"context_processors": ["django.template.context_processors.csrf"]},\n'
        "}]\n",
    )
    assert _edges(tmp_path, "settings.py") == {}


def test_a_middleware_module_without_a_member_is_imported_not_used(tmp_path: Path) -> None:
    _write(tmp_path, "app/__init__.py")
    _write(tmp_path, "app/middleware.py", "class TimingMiddleware:\n    pass\n")
    _write(tmp_path, "settings.py", 'MIDDLEWARE = ["app.middleware"]\n')
    assert _edges(tmp_path, "settings.py")["app/middleware.py"] == ("dynamic_imports", ())


def test_a_new_context_processor_changes_what_the_settings_file_names() -> None:
    from repowise.core.ingestion.dynamic_hints.django import edge_strings

    before = edge_strings("settings.py", _SETTINGS.encode())
    after = edge_strings(
        "settings.py",
        _SETTINGS.replace(
            '"app.context_processors.site"', '"app.context_processors.site", "app.ctx.more"'
        ).encode(),
    )
    assert before != after
    assert ("TEMPLATES", ["app.context_processors.site", "app.ctx.more"]) in after


def test_a_path_that_falls_back_to_a_parent_package_stays_unresolved(tmp_path: Path) -> None:
    # ``shop`` exists, the rest of the path does not: linking shop/__init__.py
    # with a member it never held would claim a package Django never loads.
    _write(tmp_path, "shop/__init__.py")
    _write(tmp_path, "settings.py", 'AUTHENTICATION_BACKENDS = ["shop.auth.backends.EmailBackend"]\n')
    assert _edges(tmp_path, "settings.py") == {}


_SHOP_SETTINGS = """ROOT_URLCONF = "proj.urls"
INSTALLED_APPS = ["django.contrib.admin", "proj.shop.apps.ShopConfig"]
MIDDLEWARE = ["proj.middleware.TimingMiddleware"]
"""


def _full_project(root: Path, base: str = "", *, manage: bool = True) -> None:
    """A project whose settings, middleware and URLconf all name its own modules."""
    _project(root / base, _SHOP_SETTINGS)
    _write(root / base, "proj/middleware.py", "class TimingMiddleware:\n    pass\n")
    _write(root / base, "proj/urls.py", 'urlpatterns = [path("", include("proj.shop.urls"))]\n')
    _write(root / base, "proj/shop/urls.py", "urlpatterns = []\n")
    if manage:
        _write(root / base, "manage.py")


def _all_edges(root: Path, base: str = "") -> set[tuple[str, str, str, tuple[str, ...]]]:
    """Every edge written by a file under *base*, its paths relative to *base*."""
    prefix = f"{base}/" if base else ""
    found = [e for e in DjangoDynamicHints().extract(root) if e.source.startswith(prefix)]
    assert all(e.target.startswith(prefix) for e in found)
    return {
        (e.source[len(prefix) :], e.target[len(prefix) :], e.edge_type, e.imported_names)
        for e in found
    }


_PROJECT_EDGES = {
    *(("proj/settings.py", target, *kind) for target, kind in _SHOP_EDGES.items()),
    ("proj/settings.py", "proj/urls.py", "dynamic_imports", ()),
    ("proj/settings.py", "proj/middleware.py", "dynamic_uses", ("TimingMiddleware",)),
    ("proj/urls.py", "proj/shop/urls.py", "url_route", ()),
}


def test_a_project_at_the_root_links_its_own_files(tmp_path: Path) -> None:
    _full_project(tmp_path)
    assert _all_edges(tmp_path) == _PROJECT_EDGES


def test_a_project_in_a_subfolder_links_as_one_at_the_root(tmp_path: Path) -> None:
    _full_project(tmp_path, "api/src")
    # A package marker beside manage.py does not move the import root up.
    _write(tmp_path, "api/src/__init__.py")
    assert _all_edges(tmp_path, "api/src") == _PROJECT_EDGES


def test_a_subfolder_project_without_manage_py_links_from_its_package_root(tmp_path: Path) -> None:
    _full_project(tmp_path, "backend", manage=False)
    assert _all_edges(tmp_path, "backend") == _PROJECT_EDGES


def test_two_projects_with_the_same_names_link_to_their_own_files(tmp_path: Path) -> None:
    for base in ("", "api", "web"):
        _full_project(tmp_path, base)
    for base in ("api", "web"):
        assert _all_edges(tmp_path, base) == _PROJECT_EDGES
    at_root = [e for e in DjangoDynamicHints().extract(tmp_path) if e.source.startswith("proj/")]
    assert {e.target.split("/")[0] for e in at_root} == {"proj"}


def test_an_app_only_another_project_has_gets_no_edge(tmp_path: Path) -> None:
    # The installed ``billing`` is a library to ``api``, whatever the root project calls its app.
    _write(tmp_path, "manage.py")
    _write(tmp_path, "billing/__init__.py")
    _write(tmp_path, "web/manage.py")
    _write(tmp_path, "web/crm/__init__.py")
    _write(tmp_path, "api/manage.py")
    _write(tmp_path, "api/conf/settings.py", 'INSTALLED_APPS = ["billing", "crm", "web.crm"]\n')
    assert _edges(tmp_path, "api/conf/settings.py") == {}


def test_a_subfolder_project_may_name_apps_from_the_repository_root(tmp_path: Path) -> None:
    _write(tmp_path, "shared/__init__.py")
    _write(tmp_path, "api/manage.py")
    _write(tmp_path, "api/shop/__init__.py")
    _write(tmp_path, "api/conf/settings.py", 'INSTALLED_APPS = ["shared", "api.shop"]\n')
    assert set(_edges(tmp_path, "api/conf/settings.py")) == {
        "shared/__init__.py",
        "api/shop/__init__.py",
    }


def test_what_a_subfolder_project_loads_is_not_dead(tmp_path: Path) -> None:
    _full_project(tmp_path, "api/src")
    found = _dead_code(tmp_path)
    named = {(path, name) for _, path, name in found}
    assert ("api/src/proj/shop/apps.py", "ShopConfig") not in named
    assert ("api/src/proj/shop/admin.py", "ItemAdmin") not in named
    assert ("api/src/proj/shop/apps.py", "unused_in_apps") in named
    unreachable = {path for kind, path, _ in found if kind is DeadCodeKind.UNREACHABLE_FILE}
    assert not unreachable & {f"api/src/{path}" for path in _SHOP_EDGES}
    assert "api/src/proj/shop/signals.py" in unreachable
