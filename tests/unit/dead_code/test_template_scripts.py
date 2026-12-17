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


def _lonely(
    root: Path,
    script: str,
    templates: dict[str, str] | None = None,
    specifier: str | None = None,
    name: str = "lonely",
) -> DeadCodeFindingData:
    """The finding on *name*, the export of *script* that no module imports.

    The module importing the other one writes *specifier* (the script's full
    file name by default, as a browser needs).
    """
    for path, text in (templates or {}).items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    sym = {"kind": "function", "visibility": "public", "decorators": [], "language": "javascript"}
    symbols = [
        {**sym, "name": n, "start_line": i, "end_line": i}
        for i, n in enumerate(("used", name), start=1)
    ]
    main = f"{Path(script).parent.as_posix()}/main.js"
    graph = _build_graph(
        {
            script: {"language": "javascript", "symbols": symbols},
            main: {"language": "javascript", "is_entry_point": True},
        },
        [(main, script, {"edge_type": "imports", "imported_names": ["used"]})],
    )
    for end in ("caller", "callee"):
        graph.add_node(f"{main}::{end}", node_type="symbol", language="javascript")
    graph.add_edge(
        f"{main}::caller", f"{main}::callee", edge_type="calls", resolution_origin="import_scoped"
    )
    specifier = specifier or f"./{Path(script).name}"
    source = f"export function used() {{}}\nexport function {name}() {{}}\n"
    report = DeadCodeAnalyzer(
        graph,
        source_map={
            script: source.encode(),
            main: f"import {{ used }} from '{specifier}'\n".encode(),
            **{p: text.encode() for p, text in (templates or {}).items() if p.endswith(".cshtml")},
        },
        repo_root=root,
        unindexed_source_files=[(path, TEMPLATE_REASON) for path in templates or {} if not path.endswith(".cshtml")],
    ).analyze({"min_confidence": 0.0})
    [finding] = [f for f in report.findings if f.symbol_name == name]
    return finding


def test_bundled_module_stays_deletion_ready(tmp_path: Path) -> None:
    finding = _lonely(tmp_path, "web/src/cart.js", {"mail/welcome.hbs": "<p>Hello</p>"})
    assert finding.safe_to_delete
    assert finding.confidence == 1.0


def test_typescript_below_a_template_folder_stays_deletion_ready(tmp_path: Path) -> None:
    assert _lonely(tmp_path, "web/src/cart.ts", {"web/shell.ejs": "<div/>"}).safe_to_delete


def test_bundled_script_beside_the_bundlers_page_template_stays_deletion_ready(
    tmp_path: Path,
) -> None:
    # ``./cart`` resolves only in a build, so index.ejs is a bundler's page.
    templates = {"index.ejs": "<div id=root></div>"}
    assert _lonely(tmp_path, "src/cart.js", templates, specifier="./cart").safe_to_delete


def test_cache_busted_import_still_names_the_file_to_a_browser(tmp_path: Path) -> None:
    templates = {"theme/page.ftl": "<p/>"}
    finding = _lonely(tmp_path, "theme/js/cart.js", templates, specifier="./cart.js?v=3")
    assert not finding.safe_to_delete


def test_theme_that_is_its_own_repository_keeps_pages_at_the_root(tmp_path: Path) -> None:
    assert not _lonely(tmp_path, "assets/js/cart.js", {"default.hbs": "<p/>"}).safe_to_delete


def test_export_name_with_a_dollar_is_found_in_a_template(tmp_path: Path) -> None:
    templates = {"views/pay.jsp": "import { pay$now } from '/client/cart.mjs'"}
    assert not _lonely(tmp_path, "client/cart.mjs", templates, name="pay$now").safe_to_delete


def test_export_a_template_names_is_withheld_wherever_the_script_is(tmp_path: Path) -> None:
    templates = {"views/pay.jsp": "<script type=module>import { lonely } from '/x.js'</script>"}
    finding = _lonely(tmp_path, "web/src/cart.ts", templates)
    assert not finding.safe_to_delete
    assert finding.confidence == 0.4
    assert any("not indexed (views/pay.jsp)" in line for line in finding.evidence)
    assert finding.reason == "'lonely' is not imported, but views/pay.jsp names it"


@pytest.mark.parametrize("template", ["theme/login/page.ftl", "theme/login/page.cshtml"])
@pytest.mark.parametrize("script", ["theme/login/cart.js", "theme/login/assets/js/cart.mjs"])
def test_script_kept_with_templates_is_withheld_when_none_names_it(
    tmp_path: Path, script: str, template: str
) -> None:
    finding = _lonely(tmp_path, script, {template: "<#import name as x>"})
    assert not finding.safe_to_delete
    assert finding.confidence == 0.4
    assert any(template in line for line in finding.evidence)
    assert "a page can load its script" in finding.reason


def test_packaged_resource_is_withheld_with_no_template_and_at_read_time(tmp_path: Path) -> None:
    script = "src/main/resources/ui/cart.js"
    finding = _lonely(tmp_path, script)
    assert not finding.safe_to_delete
    assert any("runtime-loaded web asset" in line for line in finding.evidence)
    # A row stored before the rule existed is withheld too.
    assert not effective_safe_to_delete(1.0, script, True, "unused_export")
