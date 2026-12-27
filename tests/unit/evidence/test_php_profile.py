"""PHP profile frames joined to functions/methods and Excimer speedscope conversion."""

from __future__ import annotations

import json

import pytest

from repowise.core.evidence.profile_convert import convert_profile
from repowise.core.evidence.profile_formats import profile_formats
from repowise.core.frame_resolver import ProfileFrame, resolve_frames
from repowise.core.workspace.repo_index import IndexedSymbol

ROOT = "/repo"
REL = "src/Billing/Calculator.php"


def _sym(path: str, qualified: str, start: int, end: int, kind: str = "method") -> IndexedSymbol:
    name = qualified.rsplit(".", 1)[-1]
    return IndexedSymbol(f"{path}::{name}", name, qualified, kind, "", path, start, end, "public")


CLS = _sym(REL, "src.Billing.Calculator.Calculator", 1, 30, "class")
TOTAL = _sym(REL, "src.Billing.Calculator.Calculator.total", 5, 16, "method")
TAX = _sym(REL, "src.Billing.Calculator.compute_tax", 20, 26, "function")
SYMS = {REL: [CLS, TOTAL, TAX]}


def _php(line: int, name: str) -> ProfileFrame:
    return ProfileFrame(f"{ROOT}/{REL}", line, "php", function=name)


def _one(frame: ProfileFrame):
    res = resolve_frames([frame], root=ROOT, symbols_by_file=SYMS)
    assert len(res.resolved) == 1, res.reasons
    return res.resolved[0].symbol, res.resolved[0].folded


@pytest.mark.parametrize(
    "name",
    ["Calculator::total", r"App\Billing\Calculator::total", r"\App\Billing\Calculator::total"],
)
def test_php_class_method_joins(name: str) -> None:
    assert _one(_php(8, name)) == (TOTAL, False)


@pytest.mark.parametrize("name", ["compute_tax", r"App\Billing\compute_tax"])
def test_php_bare_function_joins(name: str) -> None:
    assert _one(_php(22, name)) == (TAX, False)


@pytest.mark.parametrize(
    "name",
    ["{closure}", "Calculator::{closure}", r"App\Billing\Calculator::total::{closure}"],
)
def test_php_closure_folds_into_enclosing_method(name: str) -> None:
    assert _one(_php(10, name)) == (TOTAL, True)


def test_php_top_level_closure_and_main() -> None:
    assert _one(_php(28, "{closure}")) == (None, True)
    assert _one(_php(28, "{main}")) == (None, False)


def test_php_skip_reasons() -> None:
    res = resolve_frames(
        [
            _php(8, "Other::total"),
            _php(10, "Other::{closure}"),
            _php(22, "other_fn"),
            _php(8, ""),
            _php(28, "helper"),
        ],
        root=ROOT,
        symbols_by_file=SYMS,
    )
    assert res.reasons == (
        "second_signal_mismatch",
        "second_signal_mismatch",
        "second_signal_mismatch",
        "no_second_signal",
        "no_span",
    )


def test_excimer_speedscope_profile_converts() -> None:
    doc = {
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "excimer@1.2.0",
        "shared": {
            "frames": [
                {"name": r"App\Billing\Calculator::total", "file": f"{ROOT}/{REL}", "line": 8},
                {"name": "{closure}", "file": f"{ROOT}/{REL}", "line": 10},
                {"name": "compute_tax", "file": f"{ROOT}/{REL}", "line": 22},
            ]
        },
        "profiles": [
            {
                "type": "sampled",
                "name": "excimer",
                "unit": "seconds",
                "startValue": 0,
                "endValue": 0.03,
                "samples": [[0], [0, 1], [2]],
                "weights": [0.01, 0.01, 0.01],
            }
        ],
    }
    run = profile_formats.get("speedscope").read(json.dumps(doc).encode())
    conv = convert_profile(run, root=ROOT, symbols_by_file=SYMS, value_kind="wall")
    assert conv.skip_rate == 0.0
    by_fn = {row["function"]: row for row in conv.document["symbols"]}
    assert by_fn[TOTAL.qualified_name]["self"] == pytest.approx(0.02)
    assert by_fn[TOTAL.qualified_name]["self_samples"] == 2
    assert by_fn[TAX.qualified_name]["self"] == pytest.approx(0.01)
    assert by_fn[TAX.qualified_name]["self_samples"] == 1
