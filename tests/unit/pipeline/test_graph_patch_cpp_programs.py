"""A patched C++ graph asks the same about includers, mocks and programs as a fresh one."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process

_FILES = {
    "app.h": "inline void run() { hook(); }\n",
    "hooks.h": "inline void hook() {}\n",
    "api.h": "#pragma once\nvoid start();\nclass Job { public: void go(); };\n",
    "main.cpp": '#include "app.h"\n#include "api.h"\nint main() { start(); Job j; j.go(); }\n',
    "other.cpp": '#include "app.h"\nvoid other() {}\n',
    # With this one, no include that all users of a header share moves.
    "third.cpp": '#include "hooks.h"\nvoid third() {}\n',
    "tests/mock.cpp": '#include "../api.h"\nvoid start() {}\nvoid Job::go() {}\n',
    "tests/test_api.cpp": '#include "../api.h"\nvoid checks() { start(); }\n',
    **{f"fill/n{i}.cpp": f"void fill{i}() {{}}\nvoid use{i}() {{ fill{i}(); }}\n" for i in range(20)},
}
_BOTH = '#include "hooks.h"\n#include "app.h"\nvoid other() {}\n'
_BODY = '#include "api.h"\nvoid start() {}\nvoid Job::go() {}\n'


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PatchedRepo:
    parse_in_process(monkeypatch)
    return PatchedRepo(tmp_path, _FILES)


@pytest.mark.parametrize("path", ["other.cpp", "new.cpp"])
def test_a_file_that_includes_two_headers_moves_the_calls_of_one(repo: PatchedRepo, path: str) -> None:
    for files in ({**_FILES, path: _BOTH}, _FILES):
        _, wrong, moved = repo.update(files)
        assert not wrong, "\n".join(wrong)
        assert "app.h" in moved


def test_a_body_beside_a_mock_comes_and_goes(repo: PatchedRepo) -> None:
    fake = _BODY.replace("api.h", "../api.h")
    for added in (
        {"api.cpp": _BODY},
        {"api.cpp": _BODY, "two/api.cpp": fake},
        {"two/api.cpp": fake},
        {"mocks/api.cpp": fake},
        {},
    ):
        _, wrong, _ = repo.update({**_FILES, **added})
        assert not wrong, "\n".join(wrong)


def test_a_file_becomes_a_mock_with_the_one_it_is_named_after(repo: PatchedRepo) -> None:
    body = {"net_mock.cpp": '#include "wire.h"\nvoid send() {}\n'}
    files = {
        **_FILES, **body, "wire.h": "#pragma once\nvoid send();\n",
        "wire.cpp": '#include "wire.h"\nvoid sends() { send(); }\n',
    }  # fmt: skip
    for added in ({}, {"net.cpp": "int nothing;\n"}, {}):
        _, wrong, _ = repo.update({**files, **added})
        assert not wrong, "\n".join(wrong)


def test_an_include_that_moves_ahead_changes_which_macro_is_left(repo: PatchedRepo) -> None:
    files = {
        **_FILES,
        "a.h": "#pragma once\n#define work() other()\n",
        "b.h": "#pragma once\n#undef work\nvoid work();\n",
    }
    for order in ("ab", "ba", "ab"):
        text = "".join(f'#include "{name}.h"\n' for name in order) + "void works() { work(); }\n"
        _, wrong, _ = repo.update({**files, "work.cpp": text})
        assert not wrong, "\n".join(wrong)


def test_a_file_starts_to_include_the_header_it_uses_a_type_of(repo: PatchedRepo) -> None:
    files = {
        **_FILES,
        "lua.h": "#pragma once\n#define pop(L) (L)\n",
        "iterator.h": "#pragma once\nclass Iterator { int go(int L) { return pop(L); } };\n",
        "plugin.cpp": '#include "lua.h"\n#include "iterator.h"\nint some;\n',
        "path.cpp": "Iterator* first;\n",
    }
    for include in ("", '#include "iterator.h"\n', ""):
        _, wrong, _ = repo.update({**files, "path.cpp": include + "Iterator* first;\n"})
        assert not wrong, "\n".join(wrong)


def test_a_function_defined_outside_its_namespace_is_paired_again(repo: PatchedRepo) -> None:
    files = {
        **_FILES,
        "geo.h": "#pragma once\nnamespace a::geo { int area(); }\n",
        "all.h": '#pragma once\n#include "geo.h"\n',
        "geo.cpp": '#include "all.h"\nint a::geo::area() { return 1; }\n',
        "uses.cpp": '#include "geo.h"\nint uses() { return a::geo::area(); }\n',
    }
    renamed = {"geo.h": files["geo.h"].replace("a::geo", "b::geo")}
    paired = []
    for changed in (
        {}, renamed, {}, {"all.h": "#pragma once\n"}, {},
        {"geo.cpp": files["geo.cpp"].replace("all.h", "api.h")}, {},
        {"geo.cpp": "int nothing;\n"}, {}, {"tests/stub.cpp": '#include "../geo.h"\nint a::geo::area() { return 2; }\n'}, {},
        {"geo.h": files["geo.h"] + "namespace b { int area(); }\n"}, {},
    ):  # fmt: skip
        _, wrong, _ = repo.update({**files, **changed})
        assert not wrong, "\n".join(wrong)
        paired.append("defined_by" in dict(repo.full[0]["geo.h::area"]))
    assert paired == [True, False, True, False, True, False, True, False, True, True, True, False, True]


def test_a_macro_that_names_a_type_in_a_class_changes(repo: PatchedRepo) -> None:
    macro = "#pragma once\n#include <memory>\n#define POINTERS(K) typedef std::shared_ptr<{}> Ptr\n"
    files = {
        **_FILES,
        "ptr.h": macro.format("K"),
        "host.h": '#pragma once\n#include "ptr.h"\nclass Host { public: POINTERS(Host); void go(); };\n',
        "host.cpp": '#include "host.h"\n#include "api.h"\nvoid Host::go() {}\n',
        "uses.cpp": '#include "host.h"\nvoid uses(Host::Ptr h) { h->go(); }\n',
    }
    linked = []
    for changed in (
        {}, {"ptr.h": "#pragma once\n"}, {}, {"host.h": files["host.h"].replace("POINTERS(Host);", "")}, {},
        {"ptr.h": macro.format("Job")}, {},
    ):  # fmt: skip
        _, wrong, _ = repo.update({**files, **changed})
        assert not wrong, "\n".join(wrong)
        linked.append(any(edge[0] == "uses.cpp::uses" for edge in repo.full[1] if "go" in edge[1]))
    assert linked == [True, False, True, False, True, False, True]
