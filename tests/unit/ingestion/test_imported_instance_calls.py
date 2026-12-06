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
