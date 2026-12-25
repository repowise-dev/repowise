"""Edge cases of reading a program start from source: where a name guess must
survive, and where a mention must not become a start."""

from __future__ import annotations

import json
from pathlib import Path

from repowise.core.entry_candidacy import declared_program_start, shell_launched_paths
from repowise.core.ingestion.framework_edges.android_manifest import _is_flutter_host
from repowise.core.ingestion.traverser import _parse_gitmodules
from repowise.core.persistence.crud.repository import keep_analysis_ran


def test_a_go_main_indented_is_still_a_main():
    text = "package main\n\n  func main() { run() }\n"
    assert declared_program_start("go", "main.go", text, whole=True, named=True)


def test_a_java_main_the_pattern_misses_keeps_its_name():
    text = "class Main { public static void main(java.lang.String[] a) {} }"
    assert declared_program_start("java", "Main.java", text, whole=True, named=True) is None
    text = "class Main { void main() {} }"  # Java 21 instance main
    assert declared_program_start("java", "Main.java", text, whole=True, named=True) is None


def test_a_python_module_defining_its_runners_target_keeps_its_name():
    asgi = "async def app(scope, receive, send):\n    pass\n"
    assert declared_program_start("python", "app.py", asgi, whole=True, named=True) is None
    schema = "class Server:\n    url: str\n"
    assert declared_program_start("python", "server.py", schema, whole=True, named=True) is False


def test_type_variables_do_not_make_a_librarys_app_module_a_start():
    library = (
        "import typing as t\nfrom typing import ParamSpec\n\n"
        "T = t.TypeVar('T', bound=t.Callable[..., t.Any])\nP = ParamSpec('P')\n\n\n"
        "class Flask:\n    def run(self):\n        pass\n"
    )
    assert declared_program_start("python", "app.py", library, whole=True, named=True) is False
    served = "from fastapi import FastAPI\n\napp = FastAPI()\n"
    assert declared_program_start("python", "app.py", served, whole=True, named=True) is None


def test_rust_targets_off_the_bin_layout_keep_their_names():
    for path in ("cmd/main.rs", "examples/main.rs", "build.rs", "benches/run.rs"):
        assert declared_program_start("rust", path, None, whole=False, named=True) is None
    assert (
        declared_program_start("rust", "sim/src/server.rs", None, whole=False, named=True) is False
    )


def test_shell_mentions_are_not_launches():
    text = (
        "ruff check tools/schema.py\n"
        "pytest tests/test_x.py\n"
        "python setup.py sdist\n"
        "echo ./notes.py\n"
    )
    assert shell_launched_paths("run.sh", text) == set()
    # One line, several commands: the ``cd`` moves the one after it.
    assert shell_launched_paths("run.sh", "cd sub && python daemon.py\n") == {"sub/daemon.py"}
    # ``cd "$DIR"`` is the script's own directory by the usual idiom, never
    # the directory a plain ``cd`` moved to before it.
    text = 'cd tools\ncd "$DIR"\ncd app && ./main.py\n'
    assert shell_launched_paths("bin/run.sh", text) == {"bin/app/main.py", "app/main.py"}


def test_only_the_launched_class_decides_a_flutter_host(tmp_path: Path):
    src = tmp_path / "MainActivity.kt"
    src.write_text("class MainActivity : Activity()\nclass Embedded : FlutterActivity()\n")
    assert not _is_flutter_host(src, "com/acme/MainActivity")
    src.write_text("public class MainActivity extends FlutterFragmentActivity {}\n")
    assert _is_flutter_host(src, "com/acme/MainActivity")


def test_gitmodules_urls_lose_credentials_and_one_bad_url_costs_nothing(tmp_path: Path):
    (tmp_path / ".gitmodules").write_text(
        '[submodule "a"]\n\tpath = vendor/a\n'
        "\turl = https://user:tok@example.org/My%20Team/a.git?private_token=x\n"
        '[submodule "b"]\n\tpath = b\n\turl = "git@example.org:o/b.git"\n'
    )
    assert _parse_gitmodules(tmp_path) == {
        "vendor/a": "https://example.org/My%20Team/a.git",
        "b": "git@example.org:o/b.git",
    }


def test_a_settings_save_never_restores_a_cleared_submodule_list():
    stale = {"exclude_patterns": [], "unindexed_submodules": [{"path": "old", "url": ""}]}
    assert keep_analysis_ran("{}", stale) == {"exclude_patterns": []}
    current = json.dumps({"unindexed_submodules": [{"path": "new", "url": ""}]})
    assert keep_analysis_ran(current, stale)["unindexed_submodules"] == [{"path": "new", "url": ""}]
