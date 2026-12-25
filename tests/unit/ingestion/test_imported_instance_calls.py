"""A Python method called on a module-level instance another module imports.

ansible (F-HO-AN-2): ``vars/clean.py`` calls ``connection_loader.all(...)``,
where ``plugins/loader.py`` binds ``connection_loader = PluginLoader(...)``.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import parse_file

LOADER = (
    "class PluginLoader:\n"
    "    def all(self, *a, **k):\n        return []\n"
    "    def get(self, name):\n        return name\n"
    "class Jinja2Loader(PluginLoader):\n"
    "    def all(self, *a, **k):\n        return []\n"
    "    def get(self, name):\n        return name\n"
    "class Other:\n"
    "    def get(self, name):\n        return name\n"
    "connection_loader = PluginLoader()\n"
    "filter_loader = Jinja2Loader()\n"
)


def _calls(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    builder = GraphBuilder(tmp_path)
    for path, source in files.items():
        absolute = tmp_path / path
        absolute.parent.mkdir(parents=True, exist_ok=True)
        absolute.write_text(source, encoding="utf-8")
        info = FileInfo(
            path=path,
            abs_path=str(absolute),
            language="python",
            size_bytes=len(source),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        builder.add_file(parse_file(info, source.encode()))
    graph = builder.build()
    return {
        (u, v)
        for u, v, d in graph.edges(data=True)
        if d.get("edge_type") == "calls" and u.startswith("pkg/clean")
    }


def test_an_imported_instance_reaches_its_class_method(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/loader.py": LOADER,
            "pkg/clean.py": (
                "from pkg.loader import connection_loader, filter_loader\n"
                "def clean_facts(facts):\n"
                "    for p in connection_loader.all(path_only=True):\n        pass\n"
                "    connection_loader.get('ssh')\n"
                "    filter_loader.get('x')\n"
            ),
        },
    )

    # ``all`` is named like a builtin, and is still the instance's own method;
    # each instance reaches its own class's method, never the file's last one.
    assert calls == {
        ("pkg/clean.py::clean_facts", "pkg/loader.py::PluginLoader::all"),
        ("pkg/clean.py::clean_facts", "pkg/loader.py::PluginLoader::get"),
        ("pkg/clean.py::clean_facts", "pkg/loader.py::Jinja2Loader::get"),
    }



def test_a_local_or_a_submodule_of_that_name_is_not_the_instance(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/loader.py": LOADER,
            # ``from pkg import connection_loader`` binds this submodule, not
            # the instance it also declares.
            "pkg/connection_loader.py": (
                "class Mod:\n    def all(self):\n        return []\n"
                "connection_loader = Mod()\n"
                "def all():\n    return []\n"
            ),
            "pkg/clean.py": (
                "from pkg.loader import connection_loader\n"
                "def shadowed(connection_loader):\n"
                "    connection_loader.all()\n"
            ),
            "pkg/clean_sub.py": (
                "from pkg import connection_loader\n"
                "def from_module():\n"
                "    connection_loader.all()\n"
            ),
        },
    )

    assert not any("shadowed" in caller for caller, _ in calls)
    assert ("pkg/clean_sub.py::from_module", "pkg/connection_loader.py::Mod::all") not in calls


def test_a_method_named_like_a_builtin_is_a_call_and_the_builtin_is_not() -> None:
    source = (
        "def f(x, loader):\n"
        "    loader.all()\n"
        "    x.format()\n"
        "    all([1])\n"
        "    make().filter()\n"
    )
    info = FileInfo(
        path="m.py", abs_path="m.py", language="python", size_bytes=len(source), git_hash="",
        last_modified=datetime.now(), is_test=False, is_config=False, is_api_contract=False,
        is_entry_point=False,
    )
    calls = {(c.receiver_name, c.target_name) for c in parse_file(info, source.encode()).calls}

    assert ("loader", "all") in calls and ("x", "format") in calls
    # A bare ``all(...)`` is the builtin, and nothing names the chained receiver.
    assert (None, "all") not in calls
    assert not any(target == "filter" and receiver is None for receiver, target in calls)


def test_a_parameter_named_like_an_import_is_not_the_imported_module(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/tools.py": "def run():\n    return 1\n",
            "pkg/clean.py": (
                "from pkg import tools\n"
                "def use(tools):\n"
                "    tools.run()\n"
                "def direct():\n"
                "    tools.run()\n"
            ),
        },
    )

    assert calls == {("pkg/clean.py::direct", "pkg/tools.py::run")}


def test_a_class_a_package_re_exports_owns_its_method(tmp_path: Path) -> None:
    # redash: ``from redash.models import User`` where ``models/__init__.py``
    # re-exports ``User`` and declares other classes with an ``all``.
    calls = _calls(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/models/users.py": "class User:\n    @classmethod\n    def all(cls, org):\n        return []\n",
            "pkg/models/__init__.py": (
                "from pkg.models.users import User\n"
                "class Snippet:\n    @classmethod\n    def all(cls, org):\n        return []\n"
            ),
            "pkg/clean.py": "from pkg.models import User\ndef search(org):\n    return User.all(org)\n",
        },
    )

    assert calls == {("pkg/clean.py::search", "pkg/models/users.py::User::all")}


def test_an_instance_is_the_one_its_name_holds_when_the_code_runs(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/loader.py": LOADER + "plain = Other.__new__(Other)\nbare = PluginLoader()\n",
            # The second import never runs.
            "pkg/clean.py": (
                "from pkg.loader import connection_loader as loader\n"
                "if False:\n    from pkg.loader import filter_loader as loader\n"
                "def twice():\n    loader.all()\n"
            ),
            # A function may set the module's name to None, which has no ``all``.
            "pkg/clean_global.py": (
                "from pkg.loader import connection_loader\n"
                "def swap():\n    global connection_loader\n    connection_loader = None\n"
                "def use():\n    connection_loader.all()\n"
            ),
            # ``PluginLoader`` declares no ``find``: another class's ``find`` is not it.
            "pkg/clean_missing.py": (
                "from pkg.loader import bare\n"
                "def use():\n    bare.find()\n"
            ),
            "pkg/other.py": "class Finder:\n    def find(self):\n        return 1\n",
        },
    )

    assert calls == {
        ("pkg/clean.py::twice", "pkg/loader.py::PluginLoader::all"),
        ("pkg/clean_global.py::use", "pkg/loader.py::PluginLoader::all"),
    }


def test_an_unread_instance_keeps_a_method_its_file_declares_once(tmp_path: Path) -> None:
    # ansible ``_error_factory``: ``_display`` is imported in a ``try`` and set to
    # None in its ``except``, so its type is not read; ``display.py`` declares
    # one ``warning``, which is the call's as it was before.
    calls = _calls(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/display.py": "class Display:\n    def warning(self, msg):\n        pass\n_display = Display()\n",
            "pkg/clean.py": (
                "def cause():\n"
                "    try:\n        from pkg.display import _display\n"
                "    except ImportError:\n        _display = None\n"
                "    if _display:\n        _display.warning(msg='x')\n"
            ),
        },
    )

    assert calls == {("pkg/clean.py::cause", "pkg/display.py::Display::warning")}


def test_an_instance_a_function_made_is_typed_by_what_it_returns(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/a.py": (
                "class A:\n    def get(self):\n        return 1\n"
                "def make():\n    return A()\n"
                "one = make()\ntwo = make()\n"
            ),
            "pkg/b.py": (
                "class B:\n    def get(self):\n        return 1\n"
                "shared = B()\n"
                "def reset():\n    global shared\n    shared = None\n"
            ),
            "pkg/clean.py": (
                "from pkg.a import one as loader\n"
                "if False:\n    from pkg.a import two as loader\n"
                "def twice():\n    loader.get()\n"
            ),
            "pkg/clean_global.py": "from pkg.b import shared\ndef use():\n    shared.get()\n",
        },
    )

    assert calls == {
        ("pkg/clean.py::twice", "pkg/a.py::A::get"),
        ("pkg/clean_global.py::use", "pkg/b.py::B::get"),
    }


def test_an_instance_of_a_private_class_or_a_class_alias_reaches_its_method(tmp_path: Path) -> None:
    # ansible ``cache_loader = _CacheLoader(...)``; celery ``chord = _chord``.
    calls = _calls(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/loader.py": (
                "class _CacheLoader:\n    def get(self, name):\n        return name\n"
                "class Other:\n    def get(self, name):\n        return name\n"
                "cache_loader = _CacheLoader(\n    'cache',\n)\n"
                "class _chord:\n    @classmethod\n    def from_dict(cls, d):\n        return d\n"
                "class group:\n    @classmethod\n    def from_dict(cls, d):\n        return d\n"
                "chord = _chord\n"
            ),
            "pkg/clean.py": (
                "from pkg.loader import cache_loader, chord\n"
                "def use():\n    cache_loader.get('memory')\n    chord.from_dict({})\n"
            ),
        },
    )

    assert calls == {
        ("pkg/clean.py::use", "pkg/loader.py::_CacheLoader::get"),
        ("pkg/clean.py::use", "pkg/loader.py::_chord::from_dict"),
    }


def test_a_capitalised_imported_value_reaches_its_class_or_ancestor_method(tmp_path: Path) -> None:
    # Django ``DNS_NAME = CachedDnsName()`` and ``D = Distance`` (``unit_attname`` on its base).
    calls = _calls(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/utils.py": (
                "class CachedDnsName:\n    def get_fqdn(self):\n        return 'h'\n"
                "DNS_NAME = CachedDnsName()\n"
                "class MeasureBase:\n    @classmethod\n    def unit_attname(cls, u):\n        return u\n"
                "class Distance(MeasureBase):\n    pass\n"
                "class Other:\n    def get_fqdn(self):\n        return 'o'\n"
                "D = Distance\n"
            ),
            "pkg/clean.py": (
                "from pkg.utils import DNS_NAME, D\n"
                "def use():\n    DNS_NAME.get_fqdn()\n    D.unit_attname('m')\n"
            ),
        },
    )

    assert calls == {
        ("pkg/clean.py::use", "pkg/utils.py::CachedDnsName::get_fqdn"),
        ("pkg/clean.py::use", "pkg/utils.py::MeasureBase::unit_attname"),
    }


def test_an_assignment_is_typed_by_every_value_it_may_give(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/loader.py": (
                "class _Loader:\n    def get(self):\n        return 1\n"
                "    def build(self):\n        return self\n"
                "class Other:\n    def get(self):\n        return 2\n"
                "chained = _Loader().build()\n"
                "either = _Loader() if True else Other()\n"
                "rebound = _Loader()\n"
                "if True:\n    rebound = Other()\n"
            ),
            "pkg/clean.py": (
                "from pkg.loader import chained, either, rebound\n"
                "def use():\n    chained.get()\n    either.get()\n    rebound.get()\n"
            ),
        },
    )

    assert calls == {
        ("pkg/clean.py::use", "pkg/loader.py::_Loader::get"),
        ("pkg/clean.py::use", "pkg/loader.py::Other::get"),
    }
