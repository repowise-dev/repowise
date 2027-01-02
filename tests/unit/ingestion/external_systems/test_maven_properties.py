"""References between the properties of a pom, however they lead."""

from __future__ import annotations

import time

import pytest

from repowise.core.ingestion.external_systems.maven_model import _resolve, _resolve_properties

#: CPU seconds. Milliseconds are enough; a tree read in full has ten billion ends.
_LIMIT = 5
_WIDE = {f"p{i}": f"${{p{i + 1}}}" * 10 for i in range(10)}


@pytest.mark.parametrize(
    ("properties", "asked"),
    [
        ({"x": "${x}${x}${x}"}, "${x}"),
        ({"a": "${b}${b}", "b": "${a}${a}"}, "${a}"),
        ({**_WIDE, "p10": "ab"}, "${p0}"),
        ({f"q{i}": f"${{q{i + 1}}}" for i in range(5000)}, "${q0}"),
        ({"long": "a" * 100_000}, "g-${long}"),
    ],
)
def test_references_that_blow_up_stay_unresolved(properties: dict[str, str], asked: str) -> None:
    began = time.process_time()
    for held in (properties, _resolve_properties(properties)):
        made = _resolve(asked, held)
        assert "${" in made and len(made) <= 5000
    assert time.process_time() - began < _LIMIT


def test_a_wide_tree_that_stays_empty_is_read_once_each() -> None:
    began = time.process_time()
    assert _resolve("a${p0}", {**_WIDE, "p10": ""}) == "a"
    assert time.process_time() - began < _LIMIT


def test_ordinary_references_are_followed() -> None:
    held = _resolve_properties({"v": "${major}.2", "major": "1", "u": "${v}-${v}", "m": "${who}"})
    assert held == {"v": "1.2", "major": "1", "u": "1.2-1.2", "m": "${who}"}
    assert _resolve("${u}/${none}", held) == "1.2-1.2/${none}"
