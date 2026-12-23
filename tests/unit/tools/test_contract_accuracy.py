"""The grading rules and the stored data of the contract scoreboard (scripts/contract_accuracy)."""

from __future__ import annotations

import importlib.util
import json
import sys
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

BOARD = Path(__file__).resolve().parents[3] / "scripts" / "contract_accuracy"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"contract_accuracy_{name}", BOARD / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


grading = _load("grading")


def _http(line: int, name: str, role: str = "consumer", file: str = "a.py"):
    return grading.Found(file, line, "http", role, f"http::{name}")


def _verdicts(expected: list[tuple[int, str]], *contracts, kind: str = "http") -> list[str]:
    labels = [grading.Label("r", "a.py", line, kind, name, "b1") for line, name in expected]
    verdicts = grading.grade(labels, contracts)
    return [verdicts[label.key] for label in labels]


@pytest.mark.parametrize(
    ("contract", "verdict"),
    [
        (_http(10, "GET::/users/{id}"), "found"),
        (_http(300, "GET::/Users/{x}/"), "found"),
        (_http(10, "*::/users/{id}"), "wrong"),
        (_http(12, "GET::/{id}"), "wrong"),
        (_http(10, "POST::/users/{id}"), "wrong"),
        (_http(15, "GET::/{id}"), "missed"),
        (_http(10, "GET::/users/{id}", role="provider"), "missed"),
        (_http(10, "GET::/users/{id}", file="b.py"), "missed"),
    ],
)
def test_a_named_call(contract, verdict) -> None:
    assert _verdicts([(10, "GET /users/{}")], contract) == [verdict]


def test_a_call_with_no_readable_path_must_stay_unnamed() -> None:
    assert _verdicts([(10, "GET ?")]) == ["refused"]
    assert _verdicts([(10, "GET ?")], _http(11, "GET::/x")) == ["guessed"]
    assert _verdicts([(10, "GET ?")], _http(11, "GET::/")) == ["guessed"]


def test_one_http_contract_answers_one_label() -> None:
    same = [(10, "GET /x"), (40, "GET /x")]
    assert _verdicts(same, _http(41, "GET::/x")) == ["missed", "found"]
    assert _verdicts(same, _http(41, "GET::/x"), _http(10, "GET::/x")) == ["found", "found"]


def test_a_neighbours_contract_is_not_a_wrong_reading() -> None:
    close = [(10, "GET /x"), (12, "GET /y"), (13, "GET ?")]
    assert _verdicts(close, _http(12, "GET::/y")) == ["missed", "found", "refused"]


def test_a_topic_needs_its_side_and_a_table_needs_none() -> None:
    sent = grading.Found("a.py", 1, "topic", "provider", "topic::rabbitmq::orders")
    assert _verdicts([(1, "pub orders")], sent, kind="topic") == ["found"]
    assert _verdicts([(1, "sub orders")], sent, kind="topic") == ["missed"]
    assert _verdicts([(1, "pub order")], sent, kind="topic") == ["missed"]
    table = grading.Found("a.py", 1, "data", "consumer", "data::shop::orders")
    assert _verdicts([(1, "orders"), (9, "orders")], table, kind="data") == ["found", "found"]


def test_two_ends_of_one_table_on_one_line() -> None:
    ends = [grading.Found("a.py", 1, "data", r, "data::orders") for r in ("provider", "consumer")]
    assert _verdicts([(1, "orders")], *ends, kind="data") == ["found"]


def test_moves_name_the_labels_that_got_better_and_worse() -> None:
    before = {"a": "found", "b": "missed", "c": "missed", "d": "refused", "e": "wrong"}
    after = {"a": "missed", "b": "found", "c": "wrong", "d": "guessed", "e": "missed"}
    better, worse = grading.moves(before, after)
    assert better == ["b: missed -> found", "e: wrong -> missed"]
    assert worse == ["a: found -> missed", "c: missed -> wrong", "d: refused -> guessed"]
    assert grading.moves({}, {"new": "found"})[1] == ["1 labels are not in the baseline"]


def test_the_stored_files_agree() -> None:
    labels = grading.parse_labels((BOARD / "labels.txt").read_text(encoding="utf-8"))
    repos = tomllib.loads((BOARD / "repos.toml").read_text(encoding="utf-8"))
    baseline = json.loads((BOARD / "baseline.json").read_text(encoding="utf-8"))
    assert {label.repo for label in labels} <= set(repos)
    assert all(len(spec["commit"]) == 40 for spec in repos.values())
    assert len({label.key for label in labels}) == len(labels)
    assert {label.key for label in labels} == set(baseline)
