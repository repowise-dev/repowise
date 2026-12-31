"""A test nobody edited is judged again when the helper that asserts for it moves."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from repowise.core.analysis.health import neighbours
from repowise.core.pipeline.incremental import graph
from tests.integration.test_update_moved_bars import _UPDATE, _does_not_parse, _Repo, _shown

_CHECK = "def check(value):\n    assert value == 1\n"
_SILENT = "def check(value):\n    return value\n"
_CHECK_TS = "export function checkOne(value: number) {\n  expect(value).toBe(1);\n}\n"
_BASE = {
    "app/__init__.py": "",
    "app/size.py": "def size(value):\n    return len(value)\n",
    "tests/__init__.py": "",
    "tests/helpers.py": _CHECK,
    # One more call on the way to the assert.
    "tests/steps.py": "from tests.helpers import check\n\n\ndef step(value):\n    check(value)\n",
    "tests/test_near.py": (
        "from app.size import size\nfrom tests.helpers import check\n\n\n"
        "def test_near():\n    check(size('a'))\n"
    ),
    "tests/test_far.py": (
        "from app.size import size\nfrom tests.steps import step\n\n\n"
        "def test_far():\n    step(size('a'))\n"
    ),
    "tests/test_silent.py": "from app.size import size\n\n\ndef test_silent():\n    size('a')\n",
    # A case here is a callback without a symbol of its own.
    "web/__tests__/helpers.ts": _CHECK_TS,
    "web/__tests__/size.test.ts": (
        "import { checkOne } from './helpers';\n\n"
        "it('has one', () => {\n  const value = 'a'.length;\n  checkOne(value);\n});\n"
    ),
}
_ALWAYS = "tests/test_silent.py"
_NEAR, _FAR, _TS = "tests/test_near.py", "tests/test_far.py", "web/__tests__/size.test.ts"


def _assertion_free(store: Path) -> set[str]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        rows = db.execute(
            "SELECT file_path FROM health_findings WHERE status = 'open' "
            "AND biomarker_type = 'assertion_free_test'"
        )
        return {path for (path,) in rows}


def _step(repo: _Repo, files: dict[str, str | None]) -> set[str]:
    different, _ = repo.follow(files)
    assert not different, _shown(different)
    return _assertion_free(repo.path / ".repowise")


def test_tests_follow_the_helper_that_asserts_for_them(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    assert _assertion_free(repo.init()) == {_ALWAYS}

    # The helpers stop asserting, then assert again.
    silent = {
        "tests/helpers.py": _SILENT,
        "web/__tests__/helpers.ts": _CHECK_TS.replace("expect(value).toBe(1)", "return value"),
    }
    assert _step(repo, silent) == {_ALWAYS, _NEAR, _FAR, _TS}
    assert _step(repo, {path: _BASE[path] for path in silent}) == {_ALWAYS}


def test_tests_follow_the_calls_on_the_way(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()

    steps = "tests/steps.py"
    assert _step(repo, {steps: "def step(value):\n    return value\n"}) == {_ALWAYS, _FAR}
    assert _step(repo, {steps: _BASE[steps]}) == {_ALWAYS}
    # The file stays, the function in it goes.
    helpers = "tests/helpers.py"
    assert _step(repo, {helpers: "OTHER = 1\n"}) == {_ALWAYS, _NEAR, _FAR}
    assert _step(repo, {helpers: _CHECK}) == {_ALWAYS}
    # The graph that is left names neither the helper nor the calls to it.
    assert _step(repo, {helpers: None}) == {_ALWAYS, _NEAR, _FAR}


def test_every_test_is_judged_when_the_graph_cannot_be_compared(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    monkeypatch.setattr(graph, "_graph_delta", lambda *_a, **_k: graph.Unknown(graph.FAILED))
    assert _step(repo, {"tests/helpers.py": _SILENT}) == {_ALWAYS, _NEAR, _FAR}


def test_a_helper_that_still_asserts_leaves_the_tests_that_pass_alone(tmp_path, monkeypatch) -> None:
    """Only a helper that asserts nothing now can have taken their oracle away."""
    repo = _Repo(tmp_path, monkeypatch)
    helpers, more = "tests/helpers.py", "tests/test_more.py"
    text = _CHECK + "\n\ndef note(value):\n    return value\n"
    calls_both = _BASE[_NEAR].replace("import check", "import check, note")
    calls_both = calls_both.replace("test_near", "test_more") + "    note(1)\n"
    repo.commit({**_BASE, helpers: text, more: calls_both})
    repo.init()
    judged: set[str] = set()
    walk = neighbours._walk_with_oracles

    def seen(*args):
        found = walk(*args)
        judged.update(found)
        return found

    monkeypatch.setattr(neighbours, "_walk_with_oracles", seen)
    assert _step(repo, {helpers: "# Shared checks.\n" + text}) == {_ALWAYS}
    assert judged == {more}


def test_a_helper_file_that_is_no_test_file_any_more_asserts_for_nobody(
    tmp_path, monkeypatch
) -> None:
    """The runner collects by path, and a file there is a test while it has a case."""
    case = "\nit('checks', () => {\n  checkOne(1);\n});\n"
    test = _BASE[_TS].replace("./helpers", "./check")
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(
        {
            "package.json": '{"name": "web", "devDependencies": {"vitest": "2.0.0"}}\n',
            "vitest.config.ts": (
                "import { defineConfig } from 'vitest/config';\n\n"
                "export default defineConfig({ test: { include: ['src/**/*.ts'] } });\n"
            ),
            "src/check.ts": _CHECK_TS + case,
            "src/size.test.ts": test,
        }
    )
    assert _assertion_free(repo.init()) == set()
    assert _step(repo, {"src/check.ts": _CHECK_TS}) == {"src/size.test.ts"}
    assert _step(repo, {"src/check.ts": _CHECK_TS + case}) == set()


def test_a_file_that_is_no_test_any_more_has_no_finding(tmp_path, monkeypatch) -> None:
    config = "import {{ defineConfig }} from 'vitest/config';\n\nexport default defineConfig({{ test: {{ include: ['{}'] }} }});\n"
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(
        {
            "package.json": '{"name": "web", "devDependencies": {"vitest": "2.0.0"}}\n',
            "vitest.config.ts": config.format("src/**/*.ts"),
            "src/check.ts": _CHECK_TS + "\nit('is silent', () => {\n  const a = 1;\n  String(a);\n});\n",
            "src/size.test.ts": _BASE[_TS].replace("./helpers", "./check"),
        }
    )
    assert _assertion_free(repo.init()) == {"src/check.ts"}
    assert _step(repo, {"vitest.config.ts": config.format("src/**/*.test.ts")}) == {
        "src/size.test.ts"
    }


def test_calls_that_went_before_the_commit_are_followed_after_it(tmp_path, monkeypatch) -> None:
    """``update --working-tree`` stores the graph and judges no file."""
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    repo.write({"tests/helpers.py": "OTHER = 1\n"})
    repo.run(repo.path, (*_UPDATE, "--working-tree"))
    assert _step(repo, {}) == {_ALWAYS, _NEAR, _FAR}


def test_a_helper_that_did_not_parse_once_starts_no_finding(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    steps = "tests/steps.py"
    repo.commit(_BASE)
    repo.init()
    with monkeypatch.context() as patched:
        _does_not_parse(patched, "tests/helpers.py")
        repo.commit({steps: _BASE[steps] + "\n\nOTHER = 1\n"})
        assert _assertion_free(repo.run(repo.path, _UPDATE)) == {_ALWAYS}
        # Nor a second time, when no snapshot of a whole graph is left.
        repo.commit({"app/more.py": "A = 0\n"})
        assert _assertion_free(repo.run(repo.path, _UPDATE)) == {_ALWAYS}
    assert _step(repo, {"app/more.py": "A = 1\n"}) == {_ALWAYS}


@pytest.mark.parametrize(
    ("edit", "silent"),
    [
        pytest.param({"tests/helpers.py": _SILENT}, {_ALWAYS, _NEAR, _FAR}, id="goes-silent"),
        pytest.param({_NEAR: _BASE[_NEAR] + "\n\nOTHER = 1\n"}, {_ALWAYS}, id="its-caller-edited"),
    ],
)
def test_the_update_after_a_helper_did_not_parse_puts_the_tests_right(
    tmp_path, monkeypatch, edit, silent
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    with monkeypatch.context() as patched:
        _does_not_parse(patched, "tests/helpers.py")
        repo.commit(edit)
        repo.run(repo.path, _UPDATE)
    assert _step(repo, {"app/more.py": "A = 1\n"}) == silent
