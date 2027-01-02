"""A decorator that runs as the class loads keeps an unused class for review.

Through the whole analysis: the load-time check leaves decorators to the rule on
unknown marks, so only the two together show what a reader is told.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.pipeline.incremental import build_repo_graph

_REGISTRY = "export function on(name: string) {\n  return (target: any, key?: any) => {};\n}\n"


def _audit_hook(root: Path, member: str):
    files = {
        "package.json": '{"name": "app", "private": true}\n',
        "tsconfig.json": "{}\n",
        "src/index.ts": "import { used } from './hooks';\nconsole.log(used(1));\n",
        "src/registry.ts": _REGISTRY,
        "src/hooks.ts": (
            "import { on } from './registry';\n\n"
            "export function used(x: number): number {\n  return x;\n}\n\n"
            f"export class AuditHook {{\n{member}}}\n"
        ),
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
    ).analyze({"min_confidence": 0.0})
    (finding,) = [f for f in report.findings if f.symbol_name == "AuditHook"]
    return finding


_MEMBERS = {
    "method": "run(): void {}\n",
    "field": "name = 'audit';\n",
    "static method": "static run(): void {}\n",
    "static field": "static label = 'audit';\n",
}


@pytest.mark.parametrize("kind", _MEMBERS)
@pytest.mark.parametrize("gap", ["\n  ", " "])
def test_a_class_with_a_decorated_member_is_for_review(tmp_path, kind, gap):
    finding = _audit_hook(tmp_path, f"  @on('audit'){gap}{_MEMBERS[kind]}")

    assert finding.safe_to_delete is False


@pytest.mark.parametrize("kind", _MEMBERS)
def test_the_same_class_without_a_decorator_is_safe(tmp_path, kind):
    assert _audit_hook(tmp_path, f"  {_MEMBERS[kind]}").safe_to_delete is True
