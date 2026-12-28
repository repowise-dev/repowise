"""The grading and pass or fail rules of the graph accuracy gate (scripts/graph_accuracy)."""

from __future__ import annotations

import http.client
import importlib.util
import json
import re
import sys
import tomllib
import traceback
import urllib.error
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from repowise.core.ingestion.graph_fingerprint import GRAPH_SOURCES, GRAPH_SOURCES_SKIPPED

GATE = Path(__file__).resolve().parents[3] / "scripts" / "graph_accuracy"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"graph_accuracy_{name}", GATE / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


scoring = _load("scoring")


def _key(**stored: Any) -> Any:
    fields: dict[str, Any] = {
        "analysed_files": ["a.ts", "b.ts"],
        "edges": [["a.ts", 1, "b.ts", 10]],
        "judged_callers": [["a.ts", 1]],
        "unjudged": [],
        "call_sites": None,
        "callee_aliases": {},
        "caller_aliases": {},
    }
    return scoring.AnswerKey({**fields, **stored})


def _call(caller: tuple[str, int], callee: tuple[str, int], line: int = 2) -> Any:
    return scoring.CallEdge(caller, callee, "f", (line,))


def test_an_edge_is_correct_wrong_missed_or_not_judged() -> None:
    key = _key(edges=[["a.ts", 1, "b.ts", 10], ["a.ts", 1, "b.ts", 20]])
    grade = key.grade(
        [
            _call(("a.ts", 1), ("b.ts", 10)),
            _call(("a.ts", 1), ("b.ts", 30)),
            _call(("a.ts", 5), ("b.ts", 10)),  # the compiler never read this caller
            _call(("a.ts", 1), ("other.ts", 1)),  # nor this file
        ]
    )
    assert grade.correct == {("a.ts", 1, "b.ts", 10)}
    assert grade.wrong == {("a.ts", 1, "b.ts", 30)}
    assert grade.missed == {("a.ts", 1, "b.ts", 20)}
    assert grade.not_judged == {("a.ts", 5, "b.ts", 10)}
    assert grade.counts == scoring.Counts(correct=1, wrong=1, expected=2)


def test_an_edge_the_key_could_not_decide_counts_nowhere() -> None:
    edge = ["a.ts", 1, "b.ts", 10]
    grade = _key(edges=[edge], unjudged=[edge]).grade([_call(("a.ts", 1), ("b.ts", 10))])
    assert grade.counts == scoring.Counts(0, 0, 0)
    assert not grade.not_judged


@pytest.mark.parametrize("ours", [8, 10, 12])
@pytest.mark.parametrize("theirs", [8, 10, 12])
def test_lines_that_declare_one_callee_are_equal(ours: int, theirs: int) -> None:
    key = _key(
        edges=[["a.ts", 1, "b.ts", theirs]],
        callee_aliases={"b.ts": [[10, 8], [12, 8]]},
    )
    assert key.grade([_call(("a.ts", 1), ("b.ts", ours))]).counts == scoring.Counts(1, 0, 1)
    assert key.grade([_call(("a.ts", 1), ("b.ts", 9))]).counts == scoring.Counts(0, 1, 1)


def test_a_caller_is_read_as_its_class_only_where_the_key_says_so() -> None:
    from_constructor = _call(("a.ts", 3), ("b.ts", 10))
    assert _key().grade([from_constructor]).counts == scoring.Counts(0, 0, 1)
    key = _key(caller_aliases={"a.ts": [[3, 1]]})
    assert key.grade([from_constructor]).counts == scoring.Counts(1, 0, 1)


def test_a_key_that_lists_its_sites_grades_only_edges_drawn_from_them() -> None:
    key = _key(call_sites={"a.ts": [[2, "f"], [3, "g"]]})
    at_listed = _call(("a.ts", 1), ("b.ts", 30), line=2)
    at_other_name = _call(("a.ts", 1), ("b.ts", 40), line=3)
    assert key.grade([at_listed, at_other_name]).wrong == {("a.ts", 1, "b.ts", 30)}


@pytest.mark.parametrize(
    ("before", "after", "fails"),
    [
        ((5000, 50, 6000), (4998, 52, 6000), False),
        ((5000, 50, 6000), (4997, 50, 6000), True),
        ((5000, 50, 6000), (5000, 53, 6000), True),
        ((500, 5, 600), (498, 5, 600), True),  # 2 of 600 is over 0.3%
        ((500, 5, 600), (499, 6, 600), False),
        ((500, 5, 600), (550, 5, 600), False),
        ((500, 5, 600), (500, 0, 600), False),
    ],
)
def test_the_gate_fails_on_three_edges_or_a_share_of_them(
    before: tuple[int, int, int], after: tuple[int, int, int], fails: bool
) -> None:
    assert bool(scoring.regressions(scoring.Counts(*before), scoring.Counts(*after))) is fails


def test_every_pinned_repository_has_a_baseline() -> None:
    repos = tomllib.loads((GATE / "repos.toml").read_text(encoding="utf-8"))
    baseline = json.loads((GATE / "baseline.json").read_text(encoding="utf-8"))
    assert set(repos) == set(baseline["repos"])
    for spec in repos.values():
        assert re.fullmatch(r"[0-9a-f]{40}", spec["commit"])
        assert spec["url"].startswith("https://github.com/")


def test_the_graph_is_read_as_the_edges_the_key_uses(tmp_path: Path) -> None:
    (tmp_path / "util.py").write_text("\n\ndef helper():\n    pass\n", encoding="utf-8")
    (tmp_path / "app.py").write_text(
        "from util import helper\n\ndef run():\n    helper()\n", encoding="utf-8"
    )
    gate = _load("run")
    edges, _cpu = gate.call_edges(tmp_path)
    assert edges == [gate.CallEdge(("app.py", 3), ("util.py", 3), "helper", (4,))]


SECRET_URL = "https://keys.example.invalid/hidden/keys.zip?token=hidden"


@pytest.mark.parametrize(
    "error",
    [
        http.client.InvalidURL(f"no spaces: {SECRET_URL}"),
        http.client.IncompleteRead(b"hidden"),
        urllib.error.URLError(f"no host: {SECRET_URL}"),
        ValueError(f"unknown url: {SECRET_URL}"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_a_failed_download_does_not_repeat_the_url(
    error: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _load("run")

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(gate.urllib.request, "urlopen", fail)
    with pytest.raises(SystemExit) as stopped:
        gate.fetch_keys(SECRET_URL, tmp_path)
    assert "hidden" not in "".join(traceback.format_exception(stopped.value))


@pytest.mark.parametrize("source", [SECRET_URL[8:], SECRET_URL.replace("https", "http")])
def test_a_wrong_key_location_is_not_repeated(source: str, tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as stopped:
        _load("run").fetch_keys(source, tmp_path)
    assert "hidden" not in "".join(traceback.format_exception(stopped.value))


def test_edges_are_not_written_into_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    gate = _load("run")
    assert gate.in_git_checkout(tmp_path / "repo" / "out" / "after")
    monkeypatch.setattr(
        sys, "argv", ["run.py", "--keys", "k.zip", "--edges", str(tmp_path / "repo" / "out")]
    )
    with pytest.raises(SystemExit):
        gate.parse_args()


def test_the_job_runs_for_every_source_the_graph_depends_on() -> None:
    def pattern(source: str) -> str:
        is_file = "." in source.rpartition("/")[2]
        return f"packages/core/src/repowise/core/{source}{'' if is_file else '/**'}"

    path = GATE.parents[1] / ".github" / "workflows" / "graph-accuracy.yml"
    # YAML 1.1 reads the key ``on`` as true.
    triggers = yaml.safe_load(path.read_text(encoding="utf-8"))[True]
    paths = triggers["pull_request"]["paths"]
    assert paths == triggers["push"]["paths"]
    core = [p for p in paths if p.lstrip("!").startswith("packages/")]
    # ``ingestion/**`` takes in the stubs and data files the digest has to name.
    folders = tuple(f"{source}/" for source in GRAPH_SOURCES)
    assert core == [
        *(pattern(source) for source in GRAPH_SOURCES if not source.startswith(folders)),
        *(f"!{pattern(source)}" for source in GRAPH_SOURCES_SKIPPED),
    ]
