"""Production error fixtures: every file parses and has a ground truth row.

The fixtures are real Sentry events and OTLP JSON exports captured from real apps
(see tests/fixtures/evidence/errors/README.md); the error readers and their joins
are tested against them in their own modules.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2] / "fixtures" / "evidence" / "errors"
DATA = sorted(p for p in ROOT.rglob("*") if p.suffix in (".json", ".jsonl"))


@pytest.mark.parametrize("path", DATA, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_fixture_parses(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        assert [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        assert json.loads(text)


def test_every_fixture_has_ground_truth() -> None:
    rows = json.loads((ROOT / "ground_truth.json").read_text(encoding="utf-8"))
    labelled = {row["file"] for row in rows}
    # The index's symbols for the Kotlin and .NET apps are inputs to their tests, not captures.
    inputs = {"ground_truth.json", "index_symbols_kotlin.json", "index_symbols_dotnet.json"}
    fixtures = {p.relative_to(ROOT).as_posix() for p in DATA} - inputs
    assert labelled == fixtures
    assert all(row["commit"] and row["fault"] and row["case"] and "raised_in" in row for row in rows)
    keys = [(row["file"], row["fault"]) for row in rows]
    assert len(keys) == len(set(keys))


def test_mapped_bundle_is_present() -> None:
    bundle = ROOT / "negative" / "n5_bundle"
    source_map = json.loads((bundle / "server.min.js.map").read_text(encoding="utf-8"))
    assert source_map["mappings"] and source_map["sources"]
    assert (bundle / "server.min.js").read_text(encoding="utf-8").strip()
