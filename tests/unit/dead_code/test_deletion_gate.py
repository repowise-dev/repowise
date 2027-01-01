"""The deletion gate withholds ``safe_to_delete`` and says why; it never grants it.

One test per reason, each on a finding that is otherwise deletion-ready, plus
the controls that keep the gate from withholding everything.
"""

from __future__ import annotations

import json
from dataclasses import replace

import networkx as nx
import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.constants import _WEAK_RESOLVER_LANGUAGES
from repowise.core.analysis.dead_code.decorator_rules import doubt_marked
from repowise.core.analysis.dead_code.deletion_gate import (
    WEAK_GUESSED_SHARE,
    apply_deletion_gate,
    deletion_verdict,
    effective_safe_to_delete,
    is_safe,
)
from repowise.core.analysis.dead_code.models import DeadCodeFindingData
from repowise.core.analysis.dead_code.ran_veto import RAN_LINE_PREFIX
from repowise.core.analysis.dead_code.risk_factors import (
    DELETABLE_KINDS,
    REVIEW_ONLY_KINDS,
    REVIEW_ONLY_REASONS,
)
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.open_calls import OpenCall, OpenCalls, stamp_open_calls
from repowise.core.pipeline.incremental import build_repo_graph
from tests.unit.dead_code._helpers import _build_graph


def _finding(path: str = "lib/util.py", **overrides) -> DeadCodeFindingData:
    fields = {
        "kind": DeadCodeKind.UNUSED_EXPORT,
        "file_path": path,
        "symbol_name": "lonely",
        "symbol_kind": "function",
        "confidence": 1.0,
        "reason": "no importers",
        "last_commit_at": None,
        "commit_count_90d": 0,
        "lines": 3,
        "evidence": ["No file imports symbol"],
        "safe_to_delete": True,
        "primary_owner": None,
        "age_days": None,
        "start_line": 1,
        "end_line": 3,
    }
    return DeadCodeFindingData(**{**fields, **overrides})


def _graph(
    path: str = "lib/util.py", language: str | None = "python", origins: tuple = ("import_scoped",)
) -> nx.DiGraph:
    """A file defining ``lonely``, called once per entry of *origins*."""
    attrs = {"node_type": "file", "symbols": [{"name": "lonely", "kind": "function"}]}
    graph = _build_graph({path: {**attrs, "language": language}})
    for i, origin in enumerate(origins):
        caller = f"app.x::f{i}"
        graph.add_node(caller, node_type="symbol", language=language)
        graph.add_edge(caller, f"{path}::lonely", edge_type="calls", resolution_origin=origin)
    return graph


def _gate(finding: DeadCodeFindingData, graph: nx.DiGraph | None = None, repo_root=None):
    graph = graph if graph is not None else _graph(finding.file_path)
    apply_deletion_gate(doubt_marked([finding], graph, repo_root), graph, repo_root)
    return finding


def _says(finding: DeadCodeFindingData, text: str) -> bool:
    return any(text in line for line in finding.evidence)


def test_ordinary_finding_stays_deletion_ready():
    finding = _gate(_finding())
    assert finding.safe_to_delete
    assert finding.evidence == ["No file imports symbol"]


@pytest.mark.parametrize(
    "path",
    ["docs/snippets/util.py", "examples/basic/util.py", "crates/grep/examples/simple.rs"],
)
def test_docs_and_tool_examples_are_never_deletion_ready(path):
    finding = _gate(_finding(path))
    assert not finding.safe_to_delete
    assert finding.confidence == 1.0
    assert _says(finding, "Documentation or example code")


def test_docs_site_snippet_tree_is_never_deletion_ready(tmp_path):
    # A Writerside topic includes snippet files by line range.
    site = tmp_path / "documentation-website" / "Writerside"
    site.mkdir(parents=True)
    (site / "writerside.cfg").write_text("<ihp/>")
    path = "documentation-website/Writerside/snippets/src/Examples.kt"
    _write(tmp_path, path, "fun lonely() {}\n")
    finding = _gate(_finding(path), _graph(path, "kotlin"), repo_root=tmp_path)
    assert not finding.safe_to_delete
    assert _says(finding, "Documentation or example code")


def _write(root, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(text.encode())


def _framework_repo(tmp_path, deps: dict[str, str]):
    (tmp_path / "mail").mkdir()
    (tmp_path / "mail" / "package.json").write_text(json.dumps({"devDependencies": deps}))
    return tmp_path


@pytest.mark.parametrize(
    ("deps", "path"),
    [
        ({"react-email": "6"}, "mail/emails/auth/welcome.tsx"),
        ({"nuxt": "3"}, "mail/components/Card.ts"),  # auto-imported by name
        ({"nuxt": "4"}, "mail/app/composables/useThing.ts"),  # Nuxt 4 srcDir
        ({"next": "14"}, "mail/src/pages/index.tsx"),
    ],
)
def test_export_a_framework_loads_by_convention_is_never_deletion_ready(tmp_path, deps, path):
    repo = _framework_repo(tmp_path, deps)
    _write(repo, path, "export const lonely = 1;\n")
    finding = _gate(_finding(path), _graph(path, "typescript"), repo_root=repo)
    assert not finding.safe_to_delete
    assert finding.confidence == 1.0
    assert _says(finding, "by convention (mail/package.json depends on")


def test_convention_path_without_the_framework_stays_deletion_ready(tmp_path):
    repo = _framework_repo(tmp_path, {"react": "18"})
    path = "mail/emails/auth/welcome.tsx"
    _write(repo, path, "export const lonely = 1;\n")
    assert _gate(_finding(path), _graph(path, "typescript"), repo_root=repo).safe_to_delete


def test_export_only_finding_is_never_deletion_ready():
    finding = _gate(_finding(export_only=True))
    assert not finding.safe_to_delete
    assert _says(finding, "remove the export, not the symbol")


@pytest.mark.parametrize(
    "kind",
    [DeadCodeKind.UNREACHABLE_FILE, DeadCodeKind.ZOMBIE_PACKAGE, DeadCodeKind.UNUSED_INTERNAL],
)
def test_review_only_kinds_are_never_deletion_ready_at_any_confidence(kind):
    """Pinned by kind, not by today's base confidence sitting under the bar."""
    finding = _gate(_finding(kind=kind, confidence=1.0))
    assert not finding.safe_to_delete
    assert _says(finding, REVIEW_ONLY_REASONS[kind])
    assert not effective_safe_to_delete(1.0, "lib/util.py", True, str(kind))


def test_language_with_partial_import_support_is_never_deletion_ready():
    finding = _gate(_finding("src/Util.scala"), _graph("src/Util.scala", "scala"))
    assert not finding.safe_to_delete
    assert _says(finding, "import support: partial")


def test_mostly_guessed_call_graph_is_never_deletion_ready():
    origins = ("global_unique",) * 6 + ("import_scoped",) * 4
    finding = _gate(_finding(), _graph(origins=origins))
    assert not finding.safe_to_delete
    assert _says(finding, "60% of python call edges")


def test_mostly_resolved_call_graph_keeps_deletion_readiness():
    origins = ("global_unique",) * 4 + ("import_scoped",) * 6
    assert WEAK_GUESSED_SHARE >= 0.4
    assert _gate(_finding(), _graph(origins=origins)).safe_to_delete


def test_language_with_no_call_edge_is_unknown_and_withheld():
    finding = _gate(_finding(), _graph(origins=()))
    assert not finding.safe_to_delete
    assert _says(finding, "No python call edge in this repository has a recorded resolution")


def test_edges_without_an_origin_do_not_count_as_resolved():
    # An older or rehydrated graph: edges exist, but none says how it was bound.
    finding = _gate(_finding(), _graph(origins=(None, None, None)))
    assert not finding.safe_to_delete
    assert _says(finding, "has a recorded resolution")


def test_unrecorded_edges_stay_out_of_the_share():
    # 2 guessed of 3 known is 67%, not 2 of 6 (33%): unknown edges are not resolved ones.
    origins = (None, None, None, "global_unique", "global_unique", "import_scoped")
    finding = _gate(_finding(), _graph(origins=origins))
    assert not finding.safe_to_delete
    assert _says(finding, "67% of python call edges")


def _with_open_call(caller: str, name: str = "lonely", candidates: tuple[str, ...] = ()):
    """The finding, gated on a graph where *caller* has one open call of *name*."""
    graph = _graph()
    graph.add_node(
        "lib/util.py::lonely", node_type="symbol", name="lonely", language="python", start_line=1
    )
    graph.add_edge("lib/util.py", "lib/util.py::lonely", edge_type="defines")
    graph.add_node("app.py", node_type="file", language="python")
    row = OpenCall(name, caller, 7, "unresolved", candidates, closed=bool(candidates))
    for path in ("lib/util.py", "app.py"):
        stamp_open_calls(graph, path, [row] if caller.startswith(path) else [])
    finding = _finding()
    apply_deletion_gate([finding], graph, None, OpenCalls(graph))
    return finding


def test_an_open_call_of_the_name_withholds_it():
    finding = _with_open_call("app.py::main")
    assert not finding.safe_to_delete
    assert _says(finding, "'lonely' at app.py:7")


@pytest.mark.parametrize(
    ("caller", "name", "candidates"),
    [
        ("app.py::main", "other", ()),
        # The call runs one of those named, whatever it is called.
        ("app.py::main", "lonely", ("lib/other.py::lonely",)),
        ("lib/util.py::lonely", "lonely", ()),
    ],
    ids=["another name", "closed on others", "its own body"],
)
def test_an_open_call_that_cannot_run_it_withholds_nothing(caller, name, candidates):
    assert _with_open_call(caller, name, candidates).safe_to_delete


@pytest.mark.parametrize("path", ["lib/util.py", "app.py"], ids=["its own file", "another file"])
def test_calls_nobody_read_withhold_what_their_file_declares(path):
    graph = _graph()
    symbol = "lib/util.py::lonely"
    graph.add_node(symbol, node_type="symbol", name="lonely", language="python", start_line=1)
    graph.add_edge("lib/util.py", symbol, edge_type="defines")
    graph.add_node("app.py", node_type="file", language="python")
    for file in ("lib/util.py", "app.py"):
        stamp_open_calls(graph, file, [])
    graph.nodes[path]["has_error"] = True
    finding = _finding()
    apply_deletion_gate([finding], graph, None, OpenCalls(graph))
    assert finding.safe_to_delete == (path == "app.py")
    assert _says(finding, "could not all be read") == (path != "app.py")


def test_open_calls_stay_out_of_the_share():
    graph = _graph(origins=("import_scoped",) * 4)
    rows = [OpenCall(f"n{i}", "lib/util.py::lonely", i, "unresolved") for i in range(6)]
    stamp_open_calls(graph, "lib/util.py", rows)
    assert _gate(_finding(), graph).safe_to_delete


@pytest.mark.parametrize("language", [None, ""])
def test_file_with_no_language_is_withheld(language):
    finding = _gate(_finding(), _graph(language=language))
    assert not finding.safe_to_delete
    assert _says(finding, "language is unknown")


def test_file_missing_from_the_graph_is_withheld():
    finding = _gate(_finding("lib/elsewhere.py"), _graph())
    assert not finding.safe_to_delete
    assert _says(finding, "language is unknown")


def test_gate_never_grants_or_rescores():
    finding = _gate(replace(_finding("docs/x.py"), safe_to_delete=False, confidence=0.9))
    assert not finding.safe_to_delete
    assert finding.confidence == 0.9
    assert finding.evidence == ["No file imports symbol"]


def test_base_reason_names_the_condition():
    finding = _gate(_finding("lib/config/util.py"))
    assert _says(finding, "Runtime-load risk (configuration)")
    finding = _gate(_finding(confidence=0.69))
    assert _says(finding, "Confidence 0.69 is below 0.70")


def test_read_time_check_shares_the_path_reasons():
    assert effective_safe_to_delete(1.0, "lib/util.py", True, "unused_export")
    assert not effective_safe_to_delete(1.0, "docs/snippets/util.py", True, "unused_export")
    assert not effective_safe_to_delete(1.0, "lib/util.py", True, "unreachable_file")
    assert not effective_safe_to_delete(0.69, "lib/util.py", True, "unused_export")


def test_the_kinds_are_split_once():
    assert set(DELETABLE_KINDS) | REVIEW_ONLY_KINDS == {str(kind) for kind in DeadCodeKind}
    assert not DELETABLE_KINDS & REVIEW_ONLY_KINDS


@pytest.mark.parametrize("kind", [None, "", "unused_import"])
def test_a_row_of_no_known_kind_is_for_review(kind):
    row = {
        "kind": kind,
        "file_path": "lib/util.py",
        "confidence": 1.0,
        "safe_to_delete": True,
        "evidence_json": "[]",
    }
    assert is_safe({**row, "kind": "unused_export"})
    assert not is_safe(row)
    assert deletion_verdict(row).reasons == ("This kind of finding is not proven by imports",)


def _verdict(**row):
    return deletion_verdict(
        {"kind": "unused_export", "file_path": "lib/util.py", "safe_to_delete": False, **row}
    )


def test_the_verdict_on_a_safe_finding_has_no_reason():
    assert deletion_verdict(_finding()) == (True, ())


def test_the_verdict_says_why_not_what_flagged_it():
    """The first evidence line flagged it; the rest, and the columns, speak against it."""
    evidence = ["No file imports symbol 'x'", "'x' is written in app.yaml"]
    verdict = _verdict(confidence=0.4, evidence_json=json.dumps(evidence))
    assert not verdict.safe
    assert verdict.reasons == ("'x' is written in app.yaml", "Confidence 0.40 is below 0.70")
    assert verdict == _verdict(confidence=0.4, evidence=evidence)


def test_a_run_and_another_repository_come_before_the_other_reasons():
    ran = f"{RAN_LINE_PREFIX}in production (x)"
    verdict = _verdict(
        confidence=0.3, evidence=["flagged", "a doubt", ran], cross_repo_note="web may use it"
    )
    assert verdict.reasons[:3] == (ran, "web may use it", "a doubt")


@pytest.mark.parametrize("evidence_json", [None, "", "not json", "{}", "[1]"])
def test_a_row_with_no_recorded_doubt_still_gets_a_reason(evidence_json):
    verdict = _verdict(confidence=1.0, evidence_json=evidence_json)
    assert verdict == (False, ("A check for a safe deletion did not pass",))


def test_every_doubt_of_an_export_is_said(tmp_path):
    """No export is held back in silence: each one not safe carries a line of its own."""
    sources = {
        "pkg/__init__.py": "",
        "pkg/old.py": "def gone_DEPRECATED():\n    return 1\n\n\ndef used():\n    return 2\n",
        "app.py": "from pkg.old import used\n\nused()\n",
    }
    for rel, text in sources.items():
        _write(tmp_path, rel, text)
    _parsed, source_map, builder, _s, _c = build_repo_graph(
        tmp_path, [], collect_sources=True, read_only=True
    )
    report = DeadCodeAnalyzer(
        builder.graph(), {}, source_map=source_map, repo_root=tmp_path
    ).analyze({"min_confidence": 0.0})
    [finding] = [f for f in report.findings if f.symbol_name == "gone_DEPRECATED"]
    assert deletion_verdict(finding).reasons[0].startswith("It is marked deprecated")


def test_analyzer_runs_the_gate():
    sym = {"kind": "function", "visibility": "public", "decorators": [], "language": "python"}
    nodes = {
        "docs/snippets/util.py": {
            "language": "python",
            "symbols": [
                {**sym, "name": "used_one", "start_line": 1, "end_line": 3},
                {**sym, "name": "lonely", "start_line": 5, "end_line": 7},
            ],
        },
        "app/main.py": {"language": "python", "is_entry_point": True},
    }
    imports = {"edge_type": "imports", "imported_names": ["used_one"]}
    report = DeadCodeAnalyzer(
        _build_graph(nodes, [("app/main.py", "docs/snippets/util.py", imports)])
    ).analyze(
        {
            "detect_unreachable_files": False,
            "detect_unused_internals": False,
            "detect_zombie_packages": False,
            "min_confidence": 0.0,
        }
    )
    [finding] = [f for f in report.findings if f.symbol_name == "lonely"]
    assert finding.confidence == pytest.approx(1.0)
    assert not finding.safe_to_delete
    assert _says(finding, "Documentation or example code")


def _gate_source(tmp_path, files: dict[str, str], path: str, name: str) -> DeadCodeFindingData:
    """The gated finding on *name* in *path*, over the parsed *files*."""
    source_map = {rel: text.encode() for rel, text in files.items()}
    for rel, text in files.items():
        _write(tmp_path, rel, text)
    parser, builder = ASTParser(), GraphBuilder(repo_path=tmp_path)
    for info in FileTraverser(tmp_path).traverse():
        builder.add_file(parser.parse_file(info, source_map[info.path]))
    graph = builder.build()
    node = graph.nodes[f"{path}::{name}"]
    finding = _finding(
        path, symbol_name=name, start_line=node["start_line"], end_line=node["end_line"]
    )
    apply_deletion_gate(doubt_marked([finding], graph, tmp_path, source_map), graph, tmp_path)
    return finding


@pytest.mark.parametrize(
    ("path", "source", "mark"),
    [
        ("a.py", '@registry.add("x")\nclass Foo:\n    pass\n', "@registry.add"),
        ("a.py", "class Foo:\n    @hook\n    def run(self): ...\n", "@hook"),
        ("a.ts", '@Component({\n  a: "x",\n})\nexport class Foo {}\n', "@Component"),
        ("a.ts", "export class Foo {\n  @Input() name = 1;\n}\n", "@Input"),
        ("a.js", 'const a = 1;\n@customElement("x-y")\nexport class Foo {}\n', "@customElement"),
        ("A.java", '@Entity @Table(name = "x")\npublic class Foo {}\n', "@Entity"),
        ("A.java", "public class Foo {\n  @Column\n  private String s;\n}\n", "@Column"),
        ("a.kt", "class Foo {\n  @get:Rule val x = 1\n}\n", "@Rule"),
        ("a.kt", "class Foo {\n  @field:[Inject Named] val x = 1\n}\n", "@["),
        ("A.cs", '[Route("a,b")]\npublic class Foo {}\n', "[Route]"),
        ("A.cs", "[Serializable, My.Web.RouteAttribute]\npublic class Foo {}\n", "[Route]"),
        ("A.cs", "[Serializable]\npublic class Foo {}\n", "[Serializable]"),
        ("A.cs", "[type: Route]\npublic class Foo {}\n", "[Route]"),
        ("A.cs", "public class Foo {\n  [Column] public int X { get; set; }\n}\n", "[Column]"),
        ("A.cs", "public class Foo {\n  [return: Bound] public int Run() => 1;\n}\n", "[Bound]"),
        ("A.java", 'class Foo {\n  @SuppressWarnings("x")@Inject Bar b;\n}\n', "@Inject"),
        ("a.py", "@_dataclass\nclass Foo:\n    pass\n", "@_dataclass"),
        ("a.rs", "#[derive(Debug, Parser)]\npub struct Foo {}\n", "[Parser]"),
        ("a.rs", "#[wasm_bindgen]\n/// Doc.\npub fn Foo() {}\n", "[wasm_bindgen]"),
        ("a.rs", "pub struct Foo {}\n#[pymethods]\nimpl Foo {\n  pub fn a(&self) {}\n}\n", "[pymethods]"),
        ("a.c", "__attribute__((constructor)) int Foo(void) { return 1; }\n", "[constructor]"),
        ("a.cpp", "class [[my::bound]] Foo {};\n", "[bound]"),
        ("a.dart", "@pragma('vm:entry-point')\nvoid Foo() {}\n", "@pragma"),
        ("a.vb", '<Export("x")>\nPublic Class Foo\nEnd Class\n', "[Export]"),
    ],
)
def test_an_unknown_mark_is_never_deletion_ready(tmp_path, path, source, mark):
    finding = _gate_source(tmp_path, {path: source}, path, "Foo")
    assert not finding.safe_to_delete
    assert _says(finding, f"Carries {mark}, which something may look for")


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("a.py", "@dataclass\nclass Foo:\n    @functools.cached_property\n    def x(self): ...\n"),
        ("a.ts", '// @Component\nexport function Foo() { return "@Input"; }\n'),
        ("a.ts", "@Component()\nexport class Other {}\nexport class Foo {}\n"),
        ("A.java", "public class Foo {\n  /** @author me */\n  @Override public void run() {}\n}\n"),
        ("a.kt", '@Suppress("unused")\n@Composable\nfun Foo() {}\n'),
        ("A.cs", '[DebuggerStepThrough, System.Obsolete("a, b")]\npublic class Foo {}\n'),
        ("a.rs", "#[derive(Debug, Clone)]\n#[inline]\npub struct Foo {}\n"),
        ("a.c", "__attribute__((__unused__)) int Foo(void) { return 1; }\n"),
    ],
)
def test_an_inert_mark_withholds_nothing(tmp_path, path, source):
    assert not _says(_gate_source(tmp_path, {path: source}, path, "Foo"), "Carries")


def test_marks_of_a_class_with_many_members_are_read_from_the_whole_class(tmp_path):
    body = "".join(f"  m{i}() {{ return {i}; }}\n" for i in range(50))
    source = f"export class Before {{}}\nexport class Foo {{\n{body}  @Input() last = 1;\n}}\n"
    source += "@Component()\nexport class After {}\n"
    assert _says(_gate_source(tmp_path, {"a.ts": source}, "a.ts", "Foo"), "Carries @Input")
    assert not _says(_gate_source(tmp_path, {"a.ts": source}, "a.ts", "Before"), "Carries")


def test_a_mark_on_another_fragment_of_a_partial_class_withholds_it(tmp_path):
    files = {
        "A.cs": "public partial class Foo {}\n",
        "B.cs": "[Route]\npublic partial class Foo {}\n",
        "C.cs": "public class Bar {}\n",
        "D.cs": "[Route]\npublic class Bar {}\n",
    }
    assert _says(_gate_source(tmp_path, files, "A.cs", "Foo"), "Carries [Route]")
    assert not _says(_gate_source(tmp_path, files, "C.cs", "Bar"), "Carries")


def test_marks_that_cannot_be_read_withhold():
    finding = _gate(_finding("lib/util.ts"), _graph("lib/util.ts", language="typescript"))
    assert not finding.safe_to_delete
    assert _says(finding, "could not be read")


@pytest.mark.parametrize("language", ["php", "ruby", "swift"])
def test_a_language_the_file_pass_holds_weak_is_never_deletion_ready(language):
    assert language in _WEAK_RESOLVER_LANGUAGES
    finding = _gate(_finding(), _graph(language=language))
    assert not finding.safe_to_delete
    assert _says(finding, f"Imports in {language} miss common live shapes")
