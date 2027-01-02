"""What speaks against a finding: each doubt that takes one off the default list.

Every case is a small repository read by the real pipeline, beside the same
repository without the one thing that raises the doubt.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, analyzer
from repowise.core.analysis.dead_code.c_name_uses import _pasted_affixes
from repowise.core.analysis.dead_code.decorator_rules import written_marks
from repowise.core.analysis.dead_code.mentions import Mentions, any_casing
from repowise.core.analysis.dead_code.models import DeadCodeFindingData, DeadCodeReport
from repowise.core.analysis.dead_code.risk_factors import (
    LIST_FLOOR,
    RISK_CAP_CONFIDENCE,
    WEAK_DOUBT_CONFIDENCE,
)
from repowise.core.pipeline.incremental import build_repo_graph

Found = dict[tuple[str, str | None], DeadCodeFindingData]


def _analyze(root: Path, files: dict[str, str]) -> Found:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    _parsed, source_map, builder, _s, _c = build_repo_graph(
        root, [], collect_sources=True, read_only=True
    )
    report = DeadCodeAnalyzer(
        builder.graph(),
        parsed_files=builder._parsed_files,
        source_map=source_map,
        repo_root=root,
        unindexed_source_files=builder.traversal_stats.unindexed_source_files(),
        build_units=builder.build_units,
    ).analyze({"min_confidence": 0.0})
    return {(f.file_path, f.symbol_name): f for f in report.findings}


def _says(finding: DeadCodeFindingData, text: str) -> bool:
    return any(text in line for line in finding.evidence)


_APP = {"app/main.py": "from app.core import run\nrun()\n", "app/core.py": "def run(): ...\n"}
_LONE = {**_APP, "app/lonely.py": "def solitary():\n    return 1\n"}


def test_a_file_nothing_speaks_for_is_listed(tmp_path):
    found = _analyze(tmp_path, _LONE)
    assert found["app/lonely.py", None].confidence == WEAK_DOUBT_CONFIDENCE > LIST_FLOOR
    assert found["app/lonely.py", "solitary"].confidence == WEAK_DOUBT_CONFIDENCE


# -- folder ----------------------------------------------------------------------

_FOLDER_LINE = "No python file in its folder is reached"


def test_a_folder_where_nothing_is_reached_is_in_doubt_with_its_exports(tmp_path):
    found = _analyze(
        tmp_path,
        {**_APP, "jobs/first.py": "def one(): ...\n", "jobs/second.py": "def two(): ...\n"},
    )
    for path, name in (("jobs/first.py", "one"), ("jobs/second.py", "two")):
        assert found[path, None].confidence == RISK_CAP_CONFIDENCE
        assert _says(found[path, None], _FOLDER_LINE)
        assert found[path, name].confidence == RISK_CAP_CONFIDENCE
        assert _says(found[path, name], f"Its file may be in use. {_FOLDER_LINE}")


def test_a_used_file_vouches_for_its_folder(tmp_path):
    found = _analyze(tmp_path, {**_LONE, "app/forgotten.py": "def other(): ...\n"})
    for path in ("app/lonely.py", "app/forgotten.py"):
        assert found[path, None].confidence == WEAK_DOUBT_CONFIDENCE


@pytest.mark.parametrize(
    ("suffix", "text", "beside", "language"),
    [
        ("py", "def lonely_{}(): ...\n", ("__init__.py",), "python"),
        ("ts", "export const lonely_{} = 1;\n", ("env.d.ts", "a.config.ts"), "typescript"),
    ],
)
def test_a_file_that_is_only_never_judged_does_not_vouch_for_its_folder(
    tmp_path, suffix, text, beside, language
):
    files = {f"jobs/{name}.{suffix}": text.format(name) for name in ("first", "second")}
    found = _analyze(tmp_path, {**_APP, **files, **{f"jobs/{name}": "" for name in beside}})
    rows = [f for (path, _), f in found.items() if path in files]
    assert len(rows) == 4
    for row in rows:
        assert row.confidence == RISK_CAP_CONFIDENCE
        assert _says(row, f"No {language} file in its folder is reached")


@pytest.mark.parametrize("used", ["import jobs\njobs\n", "from jobs import third\nthird\n"])
def test_a_package_something_imports_vouches_for_its_folder(tmp_path, used):
    files = {f"jobs/{name}.py": f"def lonely_{name}(): ...\n" for name in ("first", "second")}
    others = {"jobs/__init__.py": "", "jobs/third.py": "x = 1\n", "app/main.py": used}
    found = _analyze(tmp_path, {**files, **others})
    assert not _says(found["jobs/first.py", None], _FOLDER_LINE)


def test_a_go_folder_is_one_package(tmp_path):
    found = _analyze(
        tmp_path,
        {
            "go.mod": "module example.com/a\n",
            "main.go": "package main\n\nfunc main() {}\n",
            "old/first.go": "package old\n\nfunc One() {}\n",
            "old/second.go": "package old\n\nfunc Two() {}\n",
        },
    )
    files = [f for (path, name), f in found.items() if path.startswith("old/") and name is None]
    assert len(files) == 2
    assert not any(_says(f, _FOLDER_LINE) for f in files)


# -- name and path ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("writer", "text"),
    [
        ("plugins.json", '{"load": ["user_avatar"]}'),
        ("web/page.html", "<user-avatar></user-avatar>"),
        ("web/list.js", 'load("./widgets/user-avatar");'),
        ("lib/kinds.rb", "KINDS = [UserAvatar]"),
        ("tests/test_it.py", "NAMES = {'USER_AVATAR'}"),
    ],
)
def test_a_name_written_in_any_casing_is_a_doubt(tmp_path, writer, text):
    found = _analyze(tmp_path, {**_APP, "app/user_avatar.py": "def solitary(): ...\n", writer: text})
    file = found["app/user_avatar.py", None]
    assert file.confidence == RISK_CAP_CONFIDENCE
    assert _says(file, f"Its name 'user_avatar' is written in {writer}")
    # The name of a file says nothing about each thing it exports.
    assert found["app/user_avatar.py", "solitary"].confidence == WEAK_DOUBT_CONFIDENCE


def test_prose_uses_no_name_but_names_a_path(tmp_path):
    prose = _analyze(tmp_path / "a", {**_LONE, "README.md": "The lonely module is old.\n"})
    assert prose["app/lonely.py", None].confidence == WEAK_DOUBT_CONFIDENCE
    path = _analyze(tmp_path / "b", {**_LONE, "README.md": "Run app/lonely.py by hand.\n"})
    assert path["app/lonely.py", None].confidence == RISK_CAP_CONFIDENCE
    assert _says(path["app/lonely.py", None], "Its path is written in README.md")
    assert _says(path["app/lonely.py", "solitary"], "Its file may be in use. Its path is written")


@pytest.mark.parametrize(
    ("writer", "text", "is_prose"),
    [
        ("NOTES.mdown", "The lonely module is old.\n", True),
        ("docs/a.adoc", "The lonely module is old.\n", True),
        ("docs/a.mdx", "# Doc\n\n<Lonely/>\n", False),
    ],
)
def test_prose_is_markdown_and_asciidoc_alone(tmp_path, writer, text, is_prose):
    file = _analyze(tmp_path, {**_LONE, writer: text})["app/lonely.py", None]
    assert _says(file, f"Its name 'lonely' is written in {writer}") is not is_prose
    assert file.confidence == (WEAK_DOUBT_CONFIDENCE if is_prose else RISK_CAP_CONFIDENCE)


@pytest.mark.parametrize("name", ["ox", "größe", "my tool"])
def test_a_file_name_the_search_cannot_find_is_in_doubt(tmp_path, name):
    found = _analyze(tmp_path, {**_APP, f"app/{name}.py": "def solitary(): ...\n"})
    file = found[f"app/{name}.py", None]
    assert file.confidence == RISK_CAP_CONFIDENCE
    assert _says(file, "Its name could not be searched for")


@pytest.mark.parametrize("order", [1, -1])
def test_a_name_without_its_suffix_names_every_file_that_has_it(order):
    files = ["a/user.avatar.ts", "b/user.avatar.js"][::order]
    mentions = Mentions({**dict.fromkeys(files, b""), "c.yaml": b"load: x/user.avatar"})
    named = {path: ["c.yaml"] for path in files}
    assert mentions.namers(set(files), loose=True) == named
    # The whole file name still tells them apart.
    mentions = Mentions({**dict.fromkeys(files, b""), "c.yaml": b"load: x/user.avatar.ts"})
    assert mentions.namers(set(files), loose=True) == {"a/user.avatar.ts": ["c.yaml"]}


@pytest.mark.parametrize("beside", ["c/user.avatar.json", "b/user.avatar.js"])
def test_another_file_with_the_same_stem_takes_no_doubt_away(tmp_path, beside):
    found = _analyze(
        tmp_path,
        {
            "src/main.ts": 'import { run } from "./core";\nrun();\n',
            "src/core.ts": "export const run = () => 1;\n",
            "a/user.avatar.ts": "export const lonelyAvatar = 1;\n",
            beside: "{}\n",
            "cfg.yaml": "load: elsewhere/user.avatar\n",
        },
    )
    for name in (None, "lonelyAvatar"):
        assert found["a/user.avatar.ts", name].confidence == RISK_CAP_CONFIDENCE
    assert _says(found["a/user.avatar.ts", None], "Its path is written in cfg.yaml")
    if beside.endswith(".js"):
        assert found[beside, None].confidence == RISK_CAP_CONFIDENCE


def test_every_spelling_of_a_name_is_one():
    spelled = {any_casing(s) for s in ("UserAvatar", "userAvatar", "user_avatar", "user-avatar")}
    assert spelled == {b"useravatar"}
    assert any_casing("café") == any_casing("ab") == any_casing("my tool") == b""


def test_names_paths_and_spellings_share_one_walk(monkeypatch):
    walks = []
    monkeypatch.setattr(
        Mentions, "_walk", lambda self, *a, _walk=Mentions._walk: walks.append(1) or _walk(self, *a)
    )
    mentions = Mentions({"a.py": b"import user_avatar  # lib/b.py", "lib/b.py": b""})
    mentions.expect([b"import"], ["lib/b.py"], [b"useravatar"])
    assert mentions.writers({b"import"}) == {b"import": {"a.py"}}
    assert mentions.namers({"lib/b.py"}) == {"lib/b.py": ["a.py"]}
    assert mentions.spellers({b"useravatar"}) == {b"useravatar": ["a.py"]}
    assert len(walks) == 1


# -- marks -----------------------------------------------------------------------


def test_a_mark_is_a_doubt_about_the_file_and_what_carries_it(tmp_path):
    source = "from app import hooks\n\n@hooks\ndef solitary(): ...\n\ndef plain_one(): ...\n"
    found = _analyze(tmp_path, {**_LONE, "app/lonely.py": source})
    assert _says(found["app/lonely.py", None], "Carries @hooks, which something may look for")
    for name in (None, "solitary", "plain_one"):
        assert found["app/lonely.py", name].confidence == RISK_CAP_CONFIDENCE


def test_a_mark_stands_when_the_parser_loses_its_class(tmp_path):
    # Not valid C#, so the class has no node to carry the mark.
    lost = '[GameRequest("/x")]\npublic class Lost {\n  void Run() { a?.B = ; }\n  int = \n}\n'
    found = _analyze(tmp_path, {"A.cs": lost, "B.cs": "class Program { static void Main() {} }\n"})
    assert _says(found["A.cs", None], "Carries [GameRequest]")


def test_a_template_event_is_no_mark(tmp_path):
    vue = '<template><b @click="go">x</b></template>\n<script>\nexport default {}\n</script>\n'
    marked = vue.replace("export default", "@Component\nexport default")
    found = _analyze(
        tmp_path,
        {
            "src/main.ts": "export const a = 1;\n",
            "src/One.vue": vue,
            "src/Two.vue": marked,
        },
    )
    assert not _says(found["src/One.vue", None], "Carries")
    assert _says(found["src/Two.vue", None], "Carries @Component")


def test_an_astro_file_carries_the_marks_of_its_front_matter():
    text = "---\n@Register()\nexport class Card {}\n---\n<b @click='go'>x</b>\n"
    assert written_marks("src/Card.astro", "astro", lambda: text) == [(2, "@Register")]


def test_a_script_block_or_front_matter_left_open_is_read_once():
    """Each took minutes when every start was tried again from every place."""
    open_block = "<script>@Register\n" + "<script>\n" * 60_000
    assert written_marks("a/Card.vue", "vue", lambda: open_block)[0] == (1, "@Register")
    open_front = "---" + "\n" * 20_000 + "@Register"
    assert written_marks("a/Card.astro", "astro", lambda: open_front) == []


# -- Cython, which is not indexed ------------------------------------------------


@pytest.mark.parametrize("suffix", ["pyx", "pxd", "pxi"])
def test_a_python_file_that_cython_imports_is_in_doubt(tmp_path, suffix):
    cython = {f"fast/loop.{suffix}": "from app.lonely import solitary\n\nsolitary()\n"}
    found = _analyze(tmp_path, {**_LONE, "app/other.py": "def unused_one(): ...\n", **cython})
    file, export = found["app/lonely.py", None], found["app/lonely.py", "solitary"]
    assert file.confidence == export.confidence == RISK_CAP_CONFIDENCE
    assert _says(file, f"Its name 'lonely' is written in fast/loop.{suffix}")
    assert _says(export, f"'solitary' is written at fast/loop.{suffix}")
    assert found["app/other.py", None].confidence == WEAK_DOUBT_CONFIDENCE


@pytest.mark.parametrize("cython", ["a/loop.pyx", "z/loop.pyx"])
@pytest.mark.parametrize("limit", ["files", "bytes"])
def test_cython_takes_no_room_from_the_other_unread_files(tmp_path, monkeypatch, cython, limit):
    """500 exports, each named in one ``.xml`` file alone: as many files as the walk keeps."""
    names = [f"lonely_{n:03}" for n in range(500)]
    texts = {f"m/{name}.xml": f'<bean class="{name}"/>' for name in names}
    if limit == "bytes":
        size = sum(map(len, texts.values()))
        monkeypatch.setattr(analyzer, "_UNINDEXED_SCAN_TOTAL_BYTES", size)
    core = "def run(): ...\n" + "".join(f"def {name}(): ...\n" for name in names)
    found = _analyze(
        tmp_path, {**_APP, "app/core.py": core, **texts, cython: "cdef int unrelated_one\n" * 99}
    )
    rows = [found["app/core.py", name] for name in names]
    assert {row.confidence for row in rows} == {RISK_CAP_CONFIDENCE}
    assert not any(row.safe_to_delete for row in rows)


def test_a_c_header_that_cython_declares_from_is_used(tmp_path):
    header = "static inline int {0}(int a) {{ return a; }}\nstatic inline int {0}_old(int a) {{ return a; }}\n"
    found = _analyze(
        tmp_path,
        {
            "include/fast_ops.h": header.format("fast_sum"),
            "include/slow_ops.h": header.format("slow_sum"),
            "lib/loop.pyx": (
                'cdef extern from "fast_ops.h":\n    int fast_sum(int a)\n\n'
                "def run(a):\n    return fast_sum(a)\n"
            ),
        },
    )
    assert ("include/fast_ops.h", "fast_sum") not in found
    assert found["include/fast_ops.h", None].confidence == RISK_CAP_CONFIDENCE
    assert _says(found["include/fast_ops.h", None], "Its path is written in lib/loop.pyx")
    for name in ("include/fast_ops.h", "fast_sum_old"), ("include/slow_ops.h", "slow_sum"):
        assert name in found


# -- languages -------------------------------------------------------------------


def test_an_export_in_a_weak_language_needs_a_look(tmp_path):
    found = _analyze(tmp_path, {"lib/a.rb": "class SolitaryThing\nend\n"})
    assert found["lib/a.rb", "SolitaryThing"].confidence == RISK_CAP_CONFIDENCE
    assert _says(found["lib/a.rb", "SolitaryThing"], "Some ruby references resolve to no")


def test_a_swift_member_that_objective_c_can_call_is_in_doubt(tmp_path):
    # Objective-C writes ``addRowWithLabel:``, so a search for the Swift name misses it.
    found = _analyze(
        tmp_path,
        {
            "App/TableHelpers.swift": (
                "import AppKit\nextension NSTableView {\n"
                "  @objc func addRow(label: String) {}\n}\n"
            ),
            "App/main.m": 'int main() { [t addRowWithLabel:@"x"]; }\n',
        },
    )
    file = found["App/TableHelpers.swift", None]
    assert file.confidence == RISK_CAP_CONFIDENCE
    assert _says(file, "Carries [@objc]")


def test_swift_init_deinit_and_typealias_are_never_judged_alone(tmp_path):
    source = (
        "public class Holder {\n  public typealias Key = Int\n  public init(a: Key) {}\n  deinit {}\n}\n"
        "public typealias Alias = String\npublic func freeOne() {}\n"
    )
    names = {name for _, name in _analyze(tmp_path, {"Sources/A.swift": source})}
    assert "freeOne" in names
    assert not names & {"init", "deinit", "Key", "Alias"}


# -- programs and macros -----------------------------------------------------------


@pytest.mark.parametrize(
    ("main", "is_program"),
    [
        ("public static void Main(string[] args)", True),
        ("static async Task<int> Main()", True),
        ("static void Main(System.String[] args)", True),
        ("static int Main(params global::System.String[] args)", True),
        ("public void Main()", False),
        ("static void MainLoop()", False),
        ("static void Main(int count)", False),
        ("/* static void Main() */ void Go()", False),
    ],
)
def test_a_csharp_file_with_a_static_main_is_a_program(tmp_path, main, is_program):
    app = f"namespace Tray {{ public static class TrayApp {{ {main} {{ }} }} }}\n"
    found = _analyze(tmp_path, {"src/TrayApp.cs": app, "src/Other.cs": "namespace O;\n"})
    assert (("src/TrayApp.cs", None) not in found) is is_program


def test_a_name_a_c_macro_builds_is_in_doubt(tmp_path):
    source = (
        "#define ADD(name) \\\n    reg(#name, &demo_api_##name)\n"
        "#define LEVEL(l) Create##l##Logger(1)\n"
        "static int demo_api_print(void) { return 1; }\n"
        "int CreateErrorLogger(int x) { return x; }\n"
        "int unrelated_call(void) { return 2; }\n"
    )
    found = _analyze(tmp_path, {"api.c": source})
    assert _says(found["api.c", "demo_api_print"], "The macro ADD in api.c may build its name")
    assert _says(found["api.c", "CreateErrorLogger"], "The macro LEVEL in api.c")
    assert not _says(found["api.c", "unrelated_call"], "macro")


def test_a_long_word_in_a_macro_body_is_read_once():
    """It took ten seconds when the word was tried again from each of its letters."""
    body = b"a" * 100_000
    source = b"#define LONG(x) " + body + b" + x /* ## */\n#define ADD(x) made_by_ ## x\n"
    assert _pasted_affixes(source) == {(b"made_by_", b""): b"ADD"}


def test_a_function_a_file_scope_macro_calls_by_its_prefix_is_in_doubt(tmp_path):
    source = (
        "G_DEFINE_TYPE (DemoThing, demo_thing, G_TYPE_OBJECT)\n"
        "static void demo_thing_init(void *t) {}\n"
        "static void demo_other(void *t) {}\n"
    )
    found = _analyze(tmp_path, {"g.c": source})
    assert _says(found["g.c", "demo_thing_init"], "The macro G_DEFINE_TYPE in its file")
    assert not _says(found["g.c", "demo_other"], "macro")


def test_a_helper_only_a_macro_body_calls_is_used(tmp_path):
    source = (
        "static void helper_log(int x) {}\n#define LOG(x) helper_log(x)\n"
        "int run(void) { LOG(1); return 0; }\n"
    )
    assert ("g.c", "helper_log") not in _analyze(tmp_path, {"g.c": source})


def test_source_that_another_language_reads_as_data_is_in_doubt(tmp_path):
    found = _analyze(
        tmp_path,
        {
            "app/main.py": 'print(open("app/stubs/library.cs").read())\n',
            "app/stubs/library.cs": "namespace System { public class Console { } }\n",
        },
    )
    line = "Its path is written in app/main.py"
    assert _says(found["app/stubs/library.cs", None], line)
    assert _says(found["app/stubs/library.cs", "Console"], f"Its file may be in use. {line}")


@pytest.mark.parametrize(("manifest", "is_data"), [("app/pyproject.toml", True), (None, False)])
def test_source_no_build_unit_compiles_is_in_doubt(tmp_path, manifest, is_data):
    files = {
        "app/pyproject.toml": '[project]\nname = "demo"\n',
        "app/main.py": "import glob\nprint(glob.glob('*'))\n",
        "app/lib/Library.kt": "package lib\n\nclass Console {\n    fun write() {}\n}\n",
    }
    if manifest is None:
        files["app/lib/build.gradle.kts"] = 'plugins { kotlin("jvm") }\n'
        files["settings.gradle.kts"] = 'include(":app:lib")\n'
    found = _analyze(tmp_path, files)
    inside = [f for (path, _name), f in found.items() if path == "app/lib/Library.kt"]
    assert inside
    for finding in inside:
        assert _says(finding, "it lies in 'demo' (python), which may read it as data") is is_data
        assert not is_data or finding.confidence <= RISK_CAP_CONFIDENCE


def test_a_name_with_a_dot_is_found_without_its_suffix(tmp_path):
    loader = {"app/main.py": 'from app.core import run\nrun("user.avatar")\n'}
    found = _analyze(tmp_path, {**_APP, **loader, "app/user.avatar.py": "def draw(): ...\n"})
    assert _says(found["app/user.avatar.py", None], "Its path is written in app/main.py")


def test_the_summary_counts_from_the_floor_of_the_list(tmp_path):
    listed = _analyze(tmp_path, _LONE)["app/lonely.py", None]
    report = DeadCodeReport.from_findings([listed])
    assert report.confidence_summary == {"high": 0, "medium": 1, "low": 0}
    listed.confidence = RISK_CAP_CONFIDENCE
    report = DeadCodeReport.from_findings([listed])
    assert report.confidence_summary == {"high": 0, "medium": 0, "low": 1}


# -- the name in its own file ----------------------------------------------------

_BESIDE = "its own file only comments on it or exports it"
_PY_CORE = {"app/main.py": "from app.core import run\nrun()\n"}


def _core(tmp_path: Path, rel: str, text: str, user: dict[str, str]) -> Found:
    return _analyze(tmp_path, {**user, rel: text})


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("app/core.py", "# lonely_one is old\ndef run(): ...\n\ndef lonely_one(): ...\n"),
        ("app/core.py", '__all__ = ["run", "lonely_one"]\ndef run(): ...\ndef lonely_one(): ...\n'),
        ("app/core.py", "def run(): ...\ndef lonely_one(): ...\n__all__ += (\n  'lonely_one',\n)\n"),
        ("src/core.ts", "export const run = 1;\nconst lonely_one = 2;\nexport { lonely_one };\n"),
        ("src/core.ts", "// lonely_one\nexport const run = 1;\nexport const lonely_one = 2;\n"),
        ("src/core.js", "const run = 1;\nconst lonely_one = 2;\nmodule.exports = { run, lonely_one };\n"),
        ("core/core.go", "package core\n\nfunc Run() {}\n\n// lonely_one is old\n\nfunc lonely_one() {}\n"),
    ],
)
def test_a_name_its_own_file_only_comments_on_or_exports_is_a_weak_doubt(tmp_path, rel, text):
    text = text.replace("lonely_one", "Lonely_one")
    user = {
        "app/core.py": _PY_CORE,
        "src/core.ts": {"src/main.ts": 'import { run } from "./core";\nconsole.log(run);\n'},
        "src/core.js": {"src/main.js": 'const { run } = require("./core");\nconsole.log(run);\n'},
        "core/core.go": {
            "go.mod": "module demo\n",
            "main.go": 'package main\n\nimport "demo/core"\n\nfunc main() { core.Run() }\n',
        },
    }[rel]
    found = _core(tmp_path, rel, text, user)[rel, "Lonely_one"]
    assert _says(found, _BESIDE)
    assert found.confidence == WEAK_DOUBT_CONFIDENCE
    assert not found.safe_to_delete


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("app/core.py", 'def run(): ...\ndef lonely_one(): ...\nHANDLERS = ["lonely_one"]\n'),
        ("app/core.py", "def run(): ...\ndef lonely_one(): ...\n__all__ = [pick('lonely_one')]\n"),
        ("src/core.ts", 'export const run = 1;\nexport const lonely_one = 2;\nadd("lonely_one");\n'),
    ],
)
def test_a_string_in_its_own_file_may_look_the_name_up(tmp_path, rel, text):
    user = (
        _PY_CORE
        if rel.endswith(".py")
        else {"src/main.ts": 'import { run } from "./core";\nconsole.log(run);\n'}
    )
    found = _core(tmp_path, rel, text, user)[rel, "lonely_one"]
    assert not _says(found, _BESIDE)
    assert found.confidence == RISK_CAP_CONFIDENCE


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("src/core.ts", "function lonely_one() {}\nexport { lonely_one as Shown };\n"),
        ("src/core.tsx", "export const lonely_one = 1;\nconst a = <a>http://{lonely_one}</a>;\n"),
        ("src/core.jsx", "export const lonely_one = 1;\nconst a = <a>/* {lonely_one} */</a>;\n"),
    ],
)
def test_a_renamed_export_and_a_name_in_jsx_text_stay_in_doubt(tmp_path, rel, text):
    user = {"src/main.ts": 'import { run } from "./core";\nconsole.log(run);\n'}
    found = _core(tmp_path, rel, "export const run = 1;\n" + text, user)[rel, "lonely_one"]
    assert not _says(found, _BESIDE)
    assert found.confidence == RISK_CAP_CONFIDENCE


def test_a_name_another_file_writes_too_stays_in_doubt(tmp_path):
    text = "# lonely_one is old\ndef run(): ...\n\ndef lonely_one(): ...\n"
    found = _core(tmp_path, "app/core.py", text, {**_PY_CORE, "README.md": "Call `lonely_one`.\n"})
    assert found["app/core.py", "lonely_one"].confidence == RISK_CAP_CONFIDENCE
