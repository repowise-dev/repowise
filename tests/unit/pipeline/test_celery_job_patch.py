"""An update draws the edges to Celery tasks a full build draws."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from repowise.core.pipeline.incremental import build_repo_graph
from tests.unit.pipeline.test_incremental_graph_patch import (
    _assert_equals_full,
    _patched,
    _seed_rows,
    _write,
)

_FILES = {
    "queue_app.py": (
        "from celery import shared_task\n"
        "def quick_task(fn):\n    return shared_task(bind=True)(fn)\n"
        "def other_task(fn):\n    return fn\n"
    ),
    "work.py": "from queue_app import quick_task\n\n@quick_task\ndef run():\n    return 1\n",
    "views.py": (
        "from work import run\n\ndef view():\n    run.delay()\n\ndef idle():\n    return 1\n"
    ),
}


def _starts(graph_builder: Any) -> set[tuple[str, tuple[int, ...]]]:
    return {
        (source, tuple(attrs["call_lines"]))
        for source, _, attrs in graph_builder.graph().edges(data=True)
        if attrs["edge_type"] == "starts_job"
    }


@pytest.mark.parametrize(
    ("path", "before", "after", "starts"),
    [
        # A send added, moved and removed.
        (
            "views.py",
            "    return 1",
            "    run.apply_async()",
            {("views.py::view", (4,)), ("views.py::idle", (7,))},
        ),
        ("views.py", "    run.delay()", "    x = 1\n    run.delay()", {("views.py::view", (5,))}),
        ("views.py", "    run.delay()", "    run.retry()", set()),
        # The body of a task, of a file that sends nothing.
        ("work.py", "return 1", "return 2", {("views.py::view", (4,))}),
        # The task, then the decorator two files away, stops being Celery's.
        ("work.py", "@quick_task\n", "", set()),
        ("queue_app.py", "shared_task(bind=True)(fn)", "fn", set()),
    ],
)
def test_an_edit_leaves_the_edges_of_a_full_build(
    tmp_path: Path, path: str, before: str, after: str, starts: set
) -> None:
    tree = tmp_path / "repo"
    _write(tree, _FILES)
    original = build_repo_graph(tree, [], collect_sources=True)[2]
    assert _starts(original) == {("views.py::view", (4,))}
    seed = _seed_rows(original)
    text = (tree / path).read_text()
    assert before in text
    (tree / path).write_text(text.replace(before, after))

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert _starts(patched) == starts
    _assert_equals_full(tree, patched, tmp_path)


def test_a_registrar_that_queued_what_it_registers_keeps_its_edge(tmp_path: Path) -> None:
    tree = tmp_path / "repo"
    work = (
        "from celery import shared_task\nKNOWN = []\n"
        "def register(fn):\n    KNOWN.append(fn)\n    run.delay()\n    return fn\n"
        "@register\n@shared_task\ndef run():\n    return 1\n"
    )
    _write(tree, {"work.py": work})
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / "work.py").write_text(work.replace("run.delay()", "run.retry()"))

    _assert_equals_full(tree, _patched(tree, seed), tmp_path)
