"""An updated graph equals a full build when a shell edit reaches files of other languages."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process

_BASH, _PYTHON, _NODE = "#!/bin/bash\n", "#!/usr/bin/env python3\n", "#!/usr/bin/env node\n"
_KEPT = {"x.py": "def other():\n    pass\n", "x.js": "export const other = 1;\n", "x.sh": "other() { :; }\n"}


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


@pytest.mark.parametrize(
    ("files", "tool", "becomes"),
    [
        pytest.param(
            {"run.sh": "main() { foo; }\n"},
            _BASH + "foo() { :; }\n",
            _PYTHON + "def foo():\n    pass\n",
            id="shell-to-python",
        ),
        pytest.param(
            {"lib/log.sh": "ns::f() { :; }\n", "lib/util.sh": "go() { ns::f; }\n"},
            _BASH + "ns::f() { :; }\n",
            _NODE + "export function other() {}\n",
            id="shell-to-javascript",
        ),
        pytest.param(
            {"src/widget.ts": "export function go() { start(); }\n"},
            _NODE + "export class main { start() {} }\n",
            _BASH + "other() { :; }\n",
            id="javascript-to-shell",
        ),
    ],
)
def test_a_script_that_changes_its_interpreter_updates_to_the_full_graph(
    files: dict[str, str], tool: str, becomes: str, tmp_path: Path
) -> None:
    repo = PatchedRepo(tmp_path, {**_KEPT, **files, "bin/tool": tool})
    for text in (becomes, tool):
        plan, wrong, _ = repo.update({**_KEPT, **files, "bin/tool": text})
        assert not plan.eligible
        assert "language changed" in plan.reason
        assert not wrong, "\n".join(wrong)


def test_a_function_that_makes_a_ruby_method_ambiguous_patches(tmp_path: Path) -> None:
    tree = {
        "s/a.rb": "def go\n  save!()\nend\n",
        "s/b.rb": "def save!\n  1\nend\n",
        "q.sh": "x() { :; }\n",
    }
    repo = PatchedRepo(tmp_path, tree)
    for step in ({**tree, "q.sh": "x() { :; }\nsave!() { :; }\n"}, tree):
        plan, wrong, moved = repo.update(step)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert "s/a.rb" in moved


def test_a_function_name_without_a_letter_reaches_its_callers(tmp_path: Path) -> None:
    tree = {"a.sh": "run() { ..; }\n", "k.sh": "o() { :; }\n"}
    repo = PatchedRepo(tmp_path, tree)
    for step in ({**tree, "b.sh": "..() { cd /; }\n"}, tree):
        plan, wrong, moved = repo.update(step)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert "a.sh" in moved
