"""A script a server template can load is never deletion-ready.

Each case runs the whole analysis: an importer takes one export of the script,
so the other would otherwise stand at 1.0 and deletion-ready.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, effective_safe_to_delete
from repowise.core.analysis.dead_code.models import DeadCodeFindingData
from repowise.core.ingestion.traverser import TEMPLATE_REASON
from tests.unit.dead_code._helpers import _build_graph

_SOURCE = b"export function used() {}\nexport function lonely() {}\n"


def _lonely(
    root: Path, script: str, templates: dict[str, str] | None = None
) -> DeadCodeFindingData:
    """The finding on the export of *script* that no module imports."""
    for path, text in (templates or {}).items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    sym = {"kind": "function", "visibility": "public", "decorators": [], "language": "javascript"}
    symbols = [
        {**sym, "name": name, "start_line": i, "end_line": i}
        for i, name in enumerate(("used", "lonely"), start=1)
    ]
    main = f"{Path(script).parent.as_posix()}/main.js"
    graph = _build_graph(
        {
            script: {"language": "javascript", "symbols": symbols},
            main: {"language": "javascript", "is_entry_point": True},
        },
        [(main, script, {"edge_type": "imports", "imported_names": ["used"]})],
    )
    for name in ("caller", "callee"):
        graph.add_node(f"{main}::{name}", node_type="symbol", language="javascript")
    graph.add_edge(
        f"{main}::caller", f"{main}::callee", edge_type="calls", resolution_origin="import_scoped"
    )
    report = DeadCodeAnalyzer(
        graph,
        source_map={script: _SOURCE, main: b"import { used } from './x.js'\n"},
        repo_root=root,
        unindexed_source_files=[(path, TEMPLATE_REASON) for path in templates or {}],
    ).analyze({"min_confidence": 0.0})
    [finding] = [f for f in report.findings if f.symbol_name == "lonely"]
    return finding


def test_bundled_module_stays_deletion_ready(tmp_path: Path) -> None:
    finding = _lonely(tmp_path, "web/src/cart.js", {"mail/welcome.hbs": "<p>Hello</p>"})
    assert finding.safe_to_delete
    assert finding.confidence == 1.0


def test_typescript_below_a_template_folder_stays_deletion_ready(tmp_path: Path) -> None:
    assert _lonely(tmp_path, "web/src/cart.ts", {"web/shell.ejs": "<div/>"}).safe_to_delete


def test_export_a_template_names_is_withheld_wherever_the_script_is(tmp_path: Path) -> None:
    templates = {"views/pay.jsp": "<script type=module>import { lonely } from '/x.js'</script>"}
    finding = _lonely(tmp_path, "web/src/cart.ts", templates)
    assert not finding.safe_to_delete
    assert finding.confidence == 0.4
    assert any("not indexed (views/pay.jsp)" in line for line in finding.evidence)


@pytest.mark.parametrize("script", ["theme/login/cart.js", "theme/login/assets/js/cart.mjs"])
def test_script_kept_with_templates_is_withheld_when_none_names_it(
    tmp_path: Path, script: str
) -> None:
    finding = _lonely(tmp_path, script, {"theme/login/page.ftl": "<#import name as x>"})
    assert not finding.safe_to_delete
    assert finding.confidence == 0.4
    assert any("theme/login/page.ftl" in line for line in finding.evidence)


def test_packaged_resource_is_withheld_with_no_template_and_at_read_time(tmp_path: Path) -> None:
    script = "src/main/resources/ui/cart.js"
    finding = _lonely(tmp_path, script)
    assert not finding.safe_to_delete
    assert any("runtime-loaded web asset" in line for line in finding.evidence)
    # A row stored before the rule existed is withheld too.
    assert not effective_safe_to_delete(1.0, script, True, "unused_export")
