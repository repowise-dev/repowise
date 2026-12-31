"""A name in any script reaches the files that spell it."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.pipeline.incremental.affected import _spells, _word_pattern
from tests.unit._graph_parity import PatchedRepo, parse_in_process

_GO = {
    "go.mod": "module x\n\ngo 1.21\n",
    "p/run.go": "package p\n\nfunc Run() { %s() }\n",
    "p/name.go": "package p\n\nfunc %s() {}\n",
}
_C = {
    "a.h": "void %s(void);\n",
    "a.c": '#include "a.h"\nvoid %s(void) {}\n',
    "b.c": '#include "a.h"\nvoid run(void) { %s(); }\n',
}


def _named(files: dict[str, str], name: str, caller: str = "") -> dict[str, str]:
    """*files* with *name* declared, and still called as *caller*."""
    return {
        path: text.replace("%s", caller if caller and path in ("p/run.go", "b.c") else name)
        for path, text in files.items()
    }


# The last two hold combining marks, which cut them into several words.
@pytest.mark.parametrize("name", ["名前", "имя", "हिन्दी", "cafe\u0301"])
@pytest.mark.parametrize(("files", "caller"), [(_GO, "p/run.go"), (_C, "b.c")], ids=["go", "c"])
def test_a_name_that_comes_or_goes_updates_to_the_full_graph(
    files: dict[str, str], caller: str, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse_in_process(monkeypatch)
    with_it, without = _named(files, name), _named(files, "other", name)
    repo = PatchedRepo(tmp_path, with_it)
    for step in (without, with_it):
        plan, wrong, moved = repo.update(step)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert caller in moved


def test_a_file_name_is_found_in_any_case_of_any_script() -> None:
    stem = _word_pattern({"écran"}, fold=True)
    assert _spells("<Écran />".encode(), None, stem)
    assert not _spells("<Écrans />".encode(), None, stem)
