"""A Python name an importer may read by a computed name is never safe to delete."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.pipeline.incremental import build_repo_graph

ACTIONS = "def used(x):\n    return x\n\n\ndef do_export(x):\n    return x\n"


def _found(root: Path, run: str, module: str = "shop/actions.py"):
    dotted = module.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
    files = {
        "main.py": f"from {dotted} import used\nfrom tools.run import run\n\nprint(used(1), run('x'))\n",
        "shop/__init__.py": "",
        "tools/__init__.py": "",
        "tools/run.py": run,
        module: ACTIONS,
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


def test_a_module_read_by_a_computed_name_under_an_alias(tmp_path):
    run = "import shop.actions as acts\n\n\ndef run(name):\n    return getattr(acts, f'do_{name}')(1)\n"

    (finding,) = _found(tmp_path, run)

    assert finding.safe_to_delete is False
    assert finding.confidence == 1.0
    assert "`tools/run.py` imports this module" in finding.evidence[-1]


@pytest.mark.parametrize(
    ("line", "module"),
    [
        ("from shop import actions as acts", "shop/actions.py"),
        ("from shop import (\n    actions as acts,\n)", "shop/actions.py"),
        ("import shop as acts", "shop/__init__.py"),
        ("import shop.plugins as acts", "shop/plugins/__init__.py"),
    ],
)
def test_every_way_to_import_the_module_leaves_it_out_of_safe(tmp_path, line, module):
    run = f"{line}\n\n\ndef run(name):\n    return getattr(acts, f'do_{{name}}')(1)\n"

    assert not any(f.safe_to_delete for f in _found(tmp_path, run, module))


@pytest.mark.parametrize(
    "run",
    [
        "import shop.actions as acts\n\n\ndef run(name):\n    return acts.used(name)\n",
        "from shop.actions import used\n\n\ndef run(name):\n    return getattr(used, name)\n",
    ],
)
def test_an_importer_that_cannot_reach_it_withholds_nothing(tmp_path, run):
    assert [f.safe_to_delete for f in _found(tmp_path, run)] == [True]
