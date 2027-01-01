"""A Python name is not safe to delete when an importer hands its whole module on."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.pipeline.incremental import build_repo_graph

ACTIONS = "def used(x):\n    return x\n\n\ndef do_export(x):\n    return x\n"


def _found(root: Path, run: str, at: str = "tools/run.py"):
    files = {
        "main.py": f"from shop.actions import used\nfrom {at[:-3].replace('/', '.')} import run\n\nprint(used(1), run('x'))\n",
        "shop/__init__.py": "",
        "tools/__init__.py": "",
        at: run,
        "shop/actions.py": ACTIONS,
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _parsed, sources, builder, _s, _c = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    report = DeadCodeAnalyzer(
        builder.graph(),
        {},
        parsed_files=builder._parsed_files,
        source_map=sources,
        repo_root=root,
    ).analyze()
    return [f for f in report.findings if f.symbol_name == "do_export"]


def _run(line: str, use: str) -> str:
    return f"{line}\n\n\ndef run(name):\n    return {use}\n"


@pytest.mark.parametrize(
    ("line", "use"),
    [
        ("import shop.actions as acts", "getattr(acts, f'do_{name}')(1)"),
        ("import os, shop.actions as acts", "getattr(acts, f'do_{name}')(1)"),
        ("import shop.actions as acts", "dispatch(acts, name)"),
        ("import shop.actions as acts", "attrgetter(f'do_{name}')(acts)(1)"),
        ("import shop.actions as acts", "acts.__getattribute__(f'do_{name}')(1)"),
        ("import shop.actions as acts", "acts.__dict__[f'do_{name}'](1)"),
        ("import shop.actions", "dispatch(shop.actions, name)"),
        ("from shop import actions", "dispatch(actions, name)"),
        ("import shop.actions as acts", "getattr(dispatch(acts, name), 'result')"),
        ("from ..shop import actions as acts", "dispatch(acts, name)"),
        ("import shop.actions as acts", "getattr(acts, '__dict__')[f'do_{name}'](1)"),
        ("import shop.actions as acts", "dispatch.object(acts, 'export')"),
        ("import shop.actions as acts", "getattr(acts, 'do_' 'export')(1)"),
        ("import shop.actions as acts\nprint 'old'", "getattr(acts, name)"),
        ("import shop.actions as acts", "f'{dispatch(acts, name)}'"),
        ("import shop.actions as acts", "7 // dispatch(acts, name)"),
        ("import shop.actions as acts; dispatch(acts)", "acts.used(name)"),
        ("from shop.actions import used\nfrom shop import actions", "dispatch(actions, used)"),
        ("from shop import (\n    actions as acts,\n)", "dispatch(acts, name)"),
    ],
)
def test_a_module_handed_on_keeps_its_names_for_review(tmp_path, line, use):
    (finding,) = _found(tmp_path, _run(line, use))

    assert finding.safe_to_delete is False
    assert finding.confidence == 1.0
    assert finding.evidence[-1] == (
        "`tools/run.py` may read any name of this module without writing it"
    )


@pytest.mark.parametrize(
    ("line", "use"),
    [
        ("import shop.actions as acts", "acts.used(name)"),
        ("import shop.actions as acts", "getattr(acts, 'used')(name)"),
        ("import shop.actions as acts", "acts.used(getattr(name, name))"),
        ("import shop.actions", "shop.actions.used(name)"),
        ("import shop.actions as acts", "patch.object(acts, 'used')"),
        ("import shop.actions as acts", "mock.patch.object(acts, 'used')"),
        ("import shop.actions as acts", "getattr(acts, 'usé', name)"),
        ("import shop.actions as acts", "monkeypatch.setattr(acts, 'used', name)"),
        ("import shop.actions as acts\nfrom . import actions as own", "acts.used(dispatch(own))"),
        ("from shop.actions import used", "dispatch(used, name)"),
        ("from shop.actions import used\nimport other.actions as acts", "used(dispatch(acts))"),
        ("import shop.actions as acts", "acts.used(1)  # dispatch(acts)"),
        ("import shop.actions as f", "f.used(f'{name}')"),
        ("if True:\n    import shop.actions as acts", "acts.used(name)"),
        ("from shop.actions import actions", "dispatch(actions, name)"),
    ],
)
def test_an_importer_that_writes_the_names_it_uses_withholds_nothing(tmp_path, line, use):
    assert [f.safe_to_delete for f in _found(tmp_path, _run(line, use))] == [True]


def test_one_name_for_two_modules_keeps_both_for_review(tmp_path):
    (tmp_path / "admin").mkdir()
    (tmp_path / "admin/actions.py").write_text(ACTIONS, encoding="utf-8")
    line = (
        "try:\n    import shop.actions as acts\n"
        "except ImportError:\n    import admin.actions as acts"
    )
    found = _found(tmp_path, _run(line, "dispatch(acts, name)"))

    assert {f.file_path: f.safe_to_delete for f in found} == {
        "shop/actions.py": False,
        "admin/actions.py": False,
    }


@pytest.mark.parametrize("line", ["from . import actions as acts", "from.import actions as acts"])
def test_a_module_of_the_same_package_is_followed(tmp_path, line):
    """``from . import x`` reaches the parser's list as the module ``.x``."""
    run = _run(line, "dispatch(acts, name)")
    (finding,) = _found(tmp_path, run, at="shop/run.py")

    assert finding.safe_to_delete is False
