"""Scopes: what a manifest, a package ``__init__.py`` or an asset runs instead of every test."""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from repowise.core.analysis.selection_scopes import (
    ECOSYSTEMS,
    MAX_NAMERS,
    needs_namers,
    trigger_scopes,
)
from repowise.core.analysis.test_selection import (
    SHARED_TEST_DATA_REASON,
    SelectionInput,
    TestSelectionConfig,
    file_namers,
    full_run_reason,
    select_tests,
)

_NONE = TestSelectionConfig()
_TRACKED = (
    "package.json",
    "pyproject.toml",
    "web/package.json",
    "web/src/app.ts",
    "web/src/app.test.ts",
    "web/src/styles/layout.css",
    "web/e2e/login.spec.ts",
    "svc/go.mod",
    "svc/main.go",
    "svc/main_test.go",
    "src/pkg/__init__.py",
    "src/pkg/core.py",
    "src/pkg/sub/deep.py",
    "src/other.py",
    "tests/test_core.py",
    "tests/fixtures/package.json",
    "crate/Cargo.toml",
    "assets/logo.svg",
)
_TESTS = ["web/src/app.test.ts", "web/e2e/login.spec.ts", "svc/main_test.go", "tests/test_core.py"]


def _scopes(paths, namers=None, config=_NONE):
    return trigger_scopes(paths, _TRACKED, namers or {}, config)


def _tiers(*rows, importers=None):
    inferred = [{"source_file": s, "test_file": t, "via": "import-graph"} for s, t in rows]
    return {"covered": {}, "inferred": inferred, "unknown": [], "helper_importers": importers or {}}


def _select(paths, tiers=None, namers=None, **kwargs):
    kwargs.setdefault("known_tests", _TESTS)
    inp = SelectionInput(paths, (), tiers or _tiers(), _NONE, scopes=_scopes(paths, namers), **kwargs)
    return select_tests(inp)


def test_every_ecosystem_file_is_also_a_full_run_trigger() -> None:
    """A file no scope covers (in a test tree, say) must still run everything."""
    for _, _, _, globs in ECOSYSTEMS:
        for glob in globs:
            sample = glob.replace("**/", "").replace("**", "x.txt").replace("*", "x")
            for path in (sample, f"deep/dir/{sample}"):
                assert full_run_reason(path), path


@pytest.mark.parametrize(
    ("path", "root", "suffix", "reach"),
    [
        ("web/package.json", "web", ".ts", ("web/src/app.ts",)),
        ("web/package-lock.json", "web", ".ts", ("web/src/app.ts",)),
        ("package.json", ".", ".ts", ()),
        ("web/tsconfig.json", ".", ".ts", ()),
        ("pnpm-workspace.yaml", ".", ".ts", ()),
        (".nvmrc", ".", ".js", ()),
        ("uv.lock", ".", ".py", ()),
        ("services/api/pyproject.toml", ".", ".py", ()),
        (".python-version", ".", ".py", ()),
        ("requirements/base.txt", ".", ".py", ()),
        ("services/api/deps/constraints-3.txt", ".", ".py", ()),
        ("requirements-dev.in", ".", ".py", ()),
        ("services/api/requirements/test.in", ".", ".py", ()),
        ("svc/go.sum", "svc", ".go", ("svc/main.go",)),
        ("go.work", ".", ".go", ()),
        ("Gemfile.lock", ".", ".rb", ()),
        ("app/build.gradle.kts", ".", ".kt", ()),
    ],
)
def test_a_manifest_or_lockfile_scopes_to_its_ecosystem(path, root, suffix, reach) -> None:
    scope = _scopes([path])[path]
    assert (scope.basis, scope.root, scope.reach) == ("ecosystem", root, reach)
    assert suffix in scope.suffixes


@pytest.mark.parametrize(
    "path",
    [
        "crate/Cargo.toml",
        "Cargo.lock",
        "Makefile",
        "Dockerfile",
        ".tool-versions",
        ".github/workflows/ci.yml",
        "tests/data/pyproject.toml",
        "__init__.py",
        # Tool configuration, not an asset any code reads.
        ".env",
        ".editorconfig",
        "web/.eslintrc.json",
        "renovate.json",
        "ruff.toml",
        "web/config.toml",
        "scripts/release.sh",
        "web/deps/pins.txt",
    ],
)
def test_what_can_change_any_test_keeps_its_full_run(path) -> None:
    assert path not in _scopes([path], {path: ["web/src/app.ts"]})


@pytest.mark.parametrize("path", ["web/src/data/users.json", "web/src/queries/find.scm"])
def test_a_data_or_query_file_nothing_names_keeps_its_full_run(path) -> None:
    """A test anywhere may glob it, so its package's tests are not enough."""
    assert _scopes([path]) == {}
    assert _scopes([path], {path: ["web/src/app.ts"]})[path].basis == "named-by"


def test_a_configured_full_run_trigger_is_never_scoped() -> None:
    config = TestSelectionConfig(full_run_on=("web/package.json",))
    assert _scopes(["web/package.json"], config=config) == {}
    assert not needs_namers("web/package.json", config)


def test_only_scopable_files_ask_who_names_them() -> None:
    asked = ["web/package.json", "docs/guide.md", "web/src/styles/layout.css", "a/b.json"]
    assert all(needs_namers(p, _NONE) for p in asked)
    for path in ["src/a.py", ".env", "Makefile", "renovate.json", "tests/data/x.json"]:
        assert not needs_namers(path, _NONE), path


def test_a_production_package_init_scopes_to_the_modules_under_it() -> None:
    scope = _scopes(["src/pkg/__init__.py"])["src/pkg/__init__.py"]
    assert (scope.basis, scope.root) == ("package-importers", "src/pkg")
    assert scope.reach == ("src/pkg/__init__.py", "src/pkg/core.py", "src/pkg/sub/deep.py")


def test_an_asset_runs_what_names_it_or_its_package() -> None:
    css = "web/src/styles/layout.css"
    named = _scopes([css], {css: ["web/src/app.ts"]})[css]
    assert (named.basis, named.root, named.namers) == ("named-by", None, ("web/src/app.ts",))
    # A name written only outside the package may be another file's.
    elsewhere = _scopes([css], {css: ["src/other.py"]})[css]
    assert (elsewhere.basis, elsewhere.root) == ("owner-package", "web")
    assert elsewhere.namers == ("src/other.py",) and elsewhere.reach == ("web/src/app.ts",)
    owned = _scopes([css])[css]
    assert (owned.basis, owned.root, owned.suffixes) == ("owner-package", "web", ())
    # The repository root is no package; a doc no code names needs nothing.
    assert _scopes(["assets/logo.svg", "docs/guide.md"]) == {}
    changelog = _scopes(["CHANGELOG.md"], {"CHANGELOG.md": ["scripts/lanes.mjs"]})
    assert changelog["CHANGELOG.md"].namers == ("scripts/lanes.mjs",)
    # A doctest glob makes the doc a test.
    assert _scopes(["README.md"], {"README.md": ["pytest.ini"]}) == {}


def test_prose_no_code_names_and_no_package_holds_needs_no_tests() -> None:
    prose = ["site/content/guide.md", "UserGuide.md", ".github/CONTRIBUTING.md", "a/b.rst"]
    sel = _select([*prose, "src/banner.txt", "site/error.html"])
    assert sel.skipped_files == tuple(sorted(prose))
    assert all(sel.basis[p] == "no-tests-needed" for p in prose)
    # Data and templates still fail closed: they are read by convention or a glob.
    assert sel.run_all
    assert sel.reasons[0].startswith("site/error.html: no coverage")
    assert sel.reasons[1].startswith("src/banner.txt: no coverage")
    # Prose beside code in a single-package layout may be loaded by a directory
    # walk (a prompt), so it fails closed too.
    prompt = _select(["src/pkg/prompts/review.md"])
    assert prompt.run_all and not prompt.skipped_files
    # Named prose, and prose inside a package, keep their scope.
    assert _scopes(["site/a.md"], {"site/a.md": ["src/other.py"]})["site/a.md"].basis == "named-by"
    assert _scopes(["web/notes.md"])["web/notes.md"].basis == "owner-package"


def test_site_mdx_and_a_migration_no_code_names_need_no_tests() -> None:
    skipped = ["content/docs/cli/health.mdx", "migrations/001_initial_schema.sql"]
    sel = _select(skipped)
    assert not sel.run_all
    assert sel.skipped_files == tuple(sorted(skipped))
    # A migration beside code (a runner embedding its directory) and one a
    # file names keep their rules.
    assert _select(["src/migrations/001_init.sql"]).run_all
    named = _scopes(["migrations/002.sql"], {"migrations/002.sql": ["src/other.py"]})
    assert named["migrations/002.sql"].namers == ("src/other.py",)


def test_a_query_file_runs_the_tests_of_the_spec_naming_it() -> None:
    query = "src/pkg/queries/python.scm"
    scope = _scopes([query], {query: ["src/pkg/specs/python.py"]})[query]
    assert (scope.basis, scope.namers) == ("named-by", ("src/pkg/specs/python.py",))


def test_a_file_named_by_too_many_files_runs_everything() -> None:
    namers = [f"src/m{i}.py" for i in range(MAX_NAMERS + 1)]
    for path in ["web/src/styles/layout.css", "web/package.json"]:
        sel = _select([path], namers={path: namers})
        assert sel.run_all
        assert sel.reasons[0] == (
            f"{path} changed: {MAX_NAMERS + 1} non-test files name it, more than the "
            f"{MAX_NAMERS} worth tracing."
        )
    # Tests naming it are selected as they stand and do not count.
    tests = [f"tests/test_m{i}.py" for i in range(MAX_NAMERS + 1)]
    assert _scopes(["web/package.json"], {"web/package.json": tests})["web/package.json"].run_all is None


def test_namers_an_ecosystem_scope_already_runs_do_not_count() -> None:
    """A root manifest runs every JS test, so JS code naming it adds nothing to trace."""
    js = [f"web/src/m{i}.ts" for i in range(MAX_NAMERS + 5)]
    scope = _scopes(["package.json"], {"package.json": [*js, "tests/test_versions.py"]})
    assert scope["package.json"].run_all is None
    assert scope["package.json"].namers == ("tests/test_versions.py",)
    # Under a nested manifest, only its own directory is held.
    nested = _scopes(["web/package.json"], {"web/package.json": ["web/src/app.ts", "ui/x.ts"]})
    assert nested["web/package.json"].namers == ("ui/x.ts",)
    helper = _scopes(["web/package.json"], {"web/package.json": ["web/test/helpers/fake.ts"]})
    assert helper["web/package.json"].namers == ("web/test/helpers/fake.ts",)


def test_file_namers_lists_every_file_naming_one() -> None:
    sources = [
        ("web/src/app.ts", 'import "./styles/layout.css";\n'),
        ("src/other.py", 'CSS = "layout.css"\n'),
        ("pyproject.toml", 'x = "layout.css"\n'),
        ("web/src/more.ts", '"layout.css"\n'),
    ]
    files = ["web/src/styles/layout.css", "other/layout.css"]
    # An asset may be included by another asset, so its name alone names it.
    assert file_namers(files, sources)["other/layout.css"] == [
        "src/other.py",
        "web/src/app.ts",
        "web/src/more.ts",
    ]
    # A manifest is named only where a written directory can lead to it.
    manifests = ["web/package.json", "other/package.json"]
    code = [("web/src/app.ts", "open('./web/package.json')"), ("x.py", 'P = "package.json"')]
    exact = file_namers(manifests, code, lambda f: f.endswith("package.json"))
    assert exact == {
        "web/package.json": ["web/src/app.ts", "x.py"],
        "other/package.json": ["x.py"],
    }


def test_a_doc_under_docs_is_named_by_its_path_not_its_name() -> None:
    sources = [
        # A scanner's "README.md" is the analysed repository's, not this doc.
        ("src/scan.py", 'WELL_KNOWN = ("README.md", "CHANGELOG.md")\n'),
        ("src/digest.py", 'DOCS = ("docs/README.md",)\n'),
        ("src/rel.py", 'GUIDE = "../docs/README.md"\n'),
        # A link to a hosted copy reads no file.
        ("src/link.ts", 'const HREF = "https://github.com/o/r/blob/main/docs/README.md"\n'),
        # A fixture tree's README is another file.
        ("tests/test_tree.py", '(tmp_path / "README.md").write_text("x")\n'),
        ("tests/test_docs.py", 'ROOT / "docs" / "README.md"\n'),
        ("tests/test_guide.py", 'read("docs/README.md")\n'),
    ]
    assert file_namers(["docs/README.md", "README.md"], sources) == {
        # The digest reads the analysed repository's docs/README.md; only
        # tests, and code writing a path relative to itself, name this one.
        "docs/README.md": ["src/rel.py", "tests/test_docs.py", "tests/test_guide.py"],
        "README.md": [
            "src/digest.py",
            "src/link.ts",
            "src/rel.py",
            "src/scan.py",
            "tests/test_docs.py",
            "tests/test_guide.py",
            "tests/test_tree.py",
        ],
    }


def test_a_mention_in_a_comment_or_docstring_names_nothing() -> None:
    sources = [
        ("src/hub.py", '"""Reasoning in docs/support.md."""\n# see rules.scm\nX = 1\n'),
        ("src/hub.go", "// see docs/support.md\n/* and rules.scm */\nvar x = 1\n"),
        ("src/spec.py", 'def f():\n    """Loads a query."""\n    return "rules.scm"\n'),
        ("src/read.ts", 'readFileSync("docs/support.md") // the guide\n'),
        # A "/*" in a string opens no comment, and a "#" line is code outside Python.
        ("src/glob.ts", "const a = '/*'\nimport('./rules.scm')\nconst b = '**/*.ts'\n"),
        ("src/lib.rs", '#![doc = include_str!("../docs/support.md")]\n'),
    ]
    assert file_namers(["docs/support.md", "q/rules.scm"], sources) == {
        # A root-relative read may be another repository's file; the include
        # relative to its own file is this one.
        "docs/support.md": ["src/lib.rs"],
        "q/rules.scm": ["src/glob.ts", "src/spec.py"],
    }


def test_a_js_package_manifest_runs_its_tests_and_those_reaching_its_code() -> None:
    sel = _select(["web/package.json"], _tiers(("web/src/app.ts", "tests/test_core.py")))
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("web/src/app.test.ts", "web/e2e/login.spec.ts", "tests/test_core.py")
    assert sel.basis == {"web/package.json": "ecosystem"}
    assert sel.why["web/e2e/login.spec.ts"].startswith("web/package.json changed (ecosystem: ")
    assert sel.reasons[0].startswith("web/package.json changed: it can change the JavaScript")


def test_a_test_reading_a_manifest_as_data_runs_with_its_ecosystem() -> None:
    reader = "tests/test_versions.py"
    sel = _select(["package.json"], _tiers((reader, reader)), namers={"package.json": [reader]})
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("web/src/app.test.ts", "web/e2e/login.spec.ts", reader)


def test_a_python_lockfile_runs_only_python_tests_and_needs_no_graph() -> None:
    sel = _select(["uv.lock"], index_available=False)
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("tests/test_core.py",)


def test_a_scope_with_no_test_runs_everything() -> None:
    sel = _select(["svc/go.mod"], known_tests=[])
    assert sel.run_all
    assert sel.reasons[0].startswith("svc/go.mod changed: it can change the Go tests under svc/")
    assert sel.reasons[0].endswith("and no such test is known.")


def test_a_namer_no_test_reaches_runs_everything() -> None:
    css = "web/src/styles/layout.css"
    sel = _select([css], namers={css: ["web/src/app.ts"]})
    assert sel.run_all
    assert sel.reasons[0] == f"{css} is named by web/src/app.ts, and no test is known to reach it."
    reached = _select(
        [css], _tiers(("web/src/app.ts", "web/src/app.test.ts")), namers={css: ["web/src/app.ts"]}
    )
    assert not reached.run_all and reached.test_files == ("web/src/app.test.ts",)
    assert reached.basis == {css: "named-by"}


def test_a_changed_package_init_runs_the_tests_that_import_the_package_itself() -> None:
    """``import pkg`` reaches only ``__init__.py``; its rows come from the change's own walk."""
    tiers = _tiers(
        ("src/pkg/__init__.py", "tests/test_imports_pkg.py"),
        ("src/pkg/core.py", "tests/test_core.py"),
    )
    sel = _select(["src/pkg/__init__.py"], tiers)
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("tests/test_imports_pkg.py", "tests/test_core.py")


def test_a_route_through_an_unimported_helper_still_runs_everything() -> None:
    sel = _select(["src/pkg/__init__.py"], _tiers(("src/pkg/core.py", "tests/helpers.py")))
    assert sel.run_all
    assert sel.reasons[0].startswith(
        "src/pkg/__init__.py changed; src/pkg/core.py is reached through the test helper"
    )


def test_a_route_shared_by_files_is_decided_once() -> None:
    css, svg = "web/src/styles/layout.css", "web/src/styles/icon.svg"
    tiers = _tiers(("web/src/app.ts", "tests/helpers.py"))
    sel = _select([css, svg], tiers, namers={css: ["web/src/app.ts"], svg: ["web/src/app.ts"]})
    helper = [r for r in sel.reasons if "tests/helpers.py" in r]
    assert len(helper) == 2 and {r.split()[0] for r in helper} == {css, svg}


def test_a_scope_that_walks_the_graph_needs_the_index() -> None:
    sel = _select(["web/package.json"], index_available=False)
    assert sel.run_all and sel.reasons[0].startswith("No index")


def test_unplaced_tests_run_with_a_scoped_selection() -> None:
    sel = _select(["uv.lock"], unplaced_tests=["tests/test_cli.py"])
    assert sel.test_files == ("tests/test_core.py", "tests/test_cli.py")


def test_scope_paths_are_posix() -> None:
    assert all(PurePosixPath(p).as_posix() == p for p in _TRACKED)


def _namer_checkout(tmp_path):
    """A git checkout where one changed name sits inside another (``a.md`` in ``data.md``)."""
    import subprocess

    from repowise.core.analysis.changed_lines import ChangeSet, FileDiff
    from repowise.core.analysis.test_collection import read_checkout

    files = {
        "web/package.json": "{}",
        "web/src/app.ts": "import pkg from '../package.json'\n",
        "web/src/app.test.ts": "readFileSync('package.json')\n",
        "tools/build.py": "print('web/package.json', 'README.md')\n",
        "tools/data.py": "open('../docs/data.md')\n",
        "tools/upper.py": "open('WEB/PACKAGE.JSON')\n",
        "docs/a.md": "# a\n",
        "docs/data.md": "# data\n",
        "src/mod.py": "x = 1\n",
        "pytest.ini": "[pytest]\naddopts = --doctest-glob=*.md\n",
        "README.md": "readme\n",
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    changed = ("web/package.json", "README.md", "docs/a.md", "docs/data.md")
    change = ChangeSet(
        files={p: FileDiff(path=p) for p in changed},
        deleted=set(),
        label="t",
        base=None,
        head=None,
    )
    return change, read_checkout(tmp_path)


def test_plan_scopes_names_the_same_files_from_git_grep_as_from_reading_them(tmp_path) -> None:
    """The grep only skips reading files that hold no changed name; nested names still count."""
    from dataclasses import replace

    from repowise.core.analysis.test_collection import plan_scopes

    change, checkout = _namer_checkout(tmp_path)
    assert checkout.holding is not None
    grepped = plan_scopes(change, _NONE, checkout)
    assert grepped == plan_scopes(change, _NONE, replace(checkout, holding=None))
    # The name is matched ignoring case, in the grep and in the read alike.
    assert grepped.namers["web/package.json"] == [
        "tools/build.py",
        "tools/upper.py",
        "web/src/app.test.ts",
        "web/src/app.ts",
    ]
    # "data.md" holds "a.md", but a doc under docs/ is named only by a written
    # path that can mean it, so only the doctest glob names docs/a.md.
    assert grepped.namers["docs/a.md"] == ["pytest.ini"]
    assert grepped.namers["docs/data.md"][-1] == "tools/data.py"


def test_a_grep_that_cannot_answer_falls_back_to_reading_every_file(
    tmp_path, monkeypatch
) -> None:
    from dataclasses import replace

    from repowise.core.analysis import test_collection
    from repowise.core.analysis.doc_drift import suggest

    change, checkout = _namer_checkout(tmp_path)
    read = test_collection.plan_scopes(change, _NONE, replace(checkout, holding=None))
    monkeypatch.setattr(suggest, "git_run", lambda *_a, **_k: None)  # timed out
    assert test_collection.plan_scopes(change, _NONE, checkout) == read


def test_a_blob_read_that_stops_early_does_not_read_as_unmoved(tmp_path) -> None:
    """A path left out of a blob read counts as unread only where the file exists."""
    import subprocess

    from repowise.core.analysis.test_collection import _unread

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "kept.py").write_text("import os\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    old = git("rev-parse", "HEAD")
    (tmp_path / "added.py").write_text("import sys\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "two")
    new = git("rev-parse", "HEAD")

    specs = [(old, "kept.py"), (new, "kept.py"), (old, "added.py"), (new, "added.py")]
    whole = {(old, "kept.py"): b"x", (new, "kept.py"): b"x", (new, "added.py"): b"y"}
    assert _unread(tmp_path, specs, whole) == set()  # added.py is absent at old
    assert _unread(tmp_path, specs, {(old, "kept.py"): b"x"}) == {"kept.py", "added.py"}
    assert _unread(tmp_path, specs, None) == set()  # nothing read: the caller fails closed


def test_a_gap_reads_what_each_rewired_file_may_newly_reach(tmp_path) -> None:
    """Rewired gap files get their gained imports resolved at the base; added files are named."""
    import subprocess

    from repowise.core.analysis.changed_lines import change_set
    from repowise.core.analysis.test_collection import _rewired_gap

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(files: dict[str, str]) -> str:
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "c")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    indexed = commit({"src/a.py": "X = 1\n", "src/b.py": "import os\n", "src/y.py": "Y = 1\n"})
    # The gap: b.py gains an import; a file is added. Then the change edits a.py.
    commit({"src/b.py": "import os\nfrom src import y\n", "src/new.py": "N = 1\n"})
    commit({"src/a.py": "X = 2\n"})
    change = change_set(str(tmp_path), "HEAD~1..HEAD")
    out = {"indexed_commit": indexed}
    files = {"src/a.py", "src/b.py", "src/y.py"}
    _, rewired, rewirings, added = _rewired_gap(tmp_path, change, _NONE, files, out, None)
    assert sorted(out["index_gap"]) == ["src/b.py", "src/new.py"]
    assert rewired == ["src/b.py"] and added == {"src/new.py"}
    assert rewirings["src/b.py"].imports == {"src/y.py"}
    # Without the indexed files nothing is worked out, and every rewired file stays.
    assert _rewired_gap(tmp_path, change, _NONE, None, out, None)[2] == {}


def test_read_checkout_with_a_head_answers_exists_for_that_commit(tmp_path) -> None:
    """A change read from another worktree's branch: its tests exist at its head, not on disk."""
    import subprocess

    from repowise.core.analysis.test_collection import read_checkout

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
            cwd=tmp_path, check=True, capture_output=True, text=True,
        ).stdout.strip()  # fmt: skip

    git("init", "-q", "-b", "main")
    (tmp_path / "test_a.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "seed")
    head = git("rev-parse", "HEAD")
    git("rm", "-q", "test_a.py")
    git("commit", "-q", "-m", "served branch drops it")

    assert not read_checkout(tmp_path).exists("test_a.py")
    at_head = read_checkout(tmp_path, head)
    assert at_head.exists("test_a.py")
    assert not at_head.exists("test_b.py")


def test_read_checkout_exists_answers_a_deleted_tracked_file_from_git(tmp_path) -> None:
    """Tracked files are answered from git's listing, a deletion on disk included."""
    import subprocess

    from repowise.core.analysis.test_collection import read_checkout

    for name in ("test_kept.py", "test_gone.py"):
        (tmp_path / name).write_text("def test_x():\n    pass\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    (tmp_path / "test_gone.py").unlink()
    (tmp_path / "test_new.py").write_text("", encoding="utf-8")

    checkout = read_checkout(tmp_path)
    assert checkout.exists("test_kept.py")
    assert not checkout.exists("test_gone.py")
    assert checkout.exists("test_new.py")  # untracked: read from disk
    assert not checkout.exists("test_never.py")


def test_an_empty_untracked_code_file_needs_no_tests(tmp_path) -> None:
    """Nothing can run a new file with no content; an empty package init still matters."""
    import subprocess

    from repowise.core.analysis.changed_lines import ChangeSet, FileDiff
    from repowise.core.analysis.test_collection import plan_scopes, read_checkout

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    for name, text in (("empty.py", ""), ("blank.py", "\n  \n"), ("__init__.py", "")):
        (tmp_path / "pkg" / name).write_text(text, encoding="utf-8")
    (tmp_path / "pkg" / "mod.py").write_text("", encoding="utf-8")  # tracked: keeps its rule
    changed = ("pkg/empty.py", "pkg/blank.py", "pkg/__init__.py", "pkg/mod.py")

    def change(head):
        files = {p: FileDiff(path=p) for p in changed}
        return ChangeSet(files=files, deleted=set(), label="t", base=None, head=head)

    checkout = read_checkout(tmp_path)
    scopes = plan_scopes(change(None), _NONE, checkout).scopes
    assert {p for p, s in scopes.items() if s.needs_no_tests} == {"pkg/empty.py", "pkg/blank.py"}
    # A committed change is not read from the working tree.
    committed = plan_scopes(change("abc"), _NONE, checkout).scopes
    assert not any(s.needs_no_tests for s in committed.values())

    only = {"pkg/empty.py": scopes["pkg/empty.py"]}
    sel = select_tests(SelectionInput(list(only), (), _tiers(), _NONE, scopes=only))
    assert not sel.run_all
    assert "1 changed file(s) are new and empty: no tests needed." in sel.reasons


def _new_file_plan(tracked, added, edits=None):
    """``plan_scopes`` for a committed change adding *added* and editing *edits* (added lines)."""
    from repowise.core.analysis.changed_lines import ChangeSet, FileDiff
    from repowise.core.analysis.test_collection import Checkout, plan_scopes
    from repowise.core.pytest_roots import read_pytest_roots

    edits = edits or {}
    files = {p: FileDiff(path=p, added=["x = 1"]) for p in added}
    files.update({p: FileDiff(path=p, added=list(lines)) for p, lines in edits.items()})
    checkout = Checkout(
        sorted({*tracked, *added}), [], read_pytest_roots([]), lambda _p: "", lambda _p: True
    )
    change = ChangeSet(files, set(), "t", "b", "h", set(added))
    return plan_scopes(change, _NONE, checkout)


def _select_new(changed, plan, *rows, known):
    inp = SelectionInput(changed, (), _tiers(*rows), _NONE, scopes=plan.scopes, known_tests=known)
    return select_tests(inp)


def test_a_new_file_named_by_a_changed_file_runs_that_files_tests() -> None:
    """The changed module importing the new one stands for it: no full run."""
    from repowise.core.analysis.selection_scopes import NEW_FILE

    new, app = "src/feature/newmod.py", "src/app.py"
    tracked = [app, "tests/test_app.py", "tests/test_other.py"]
    plan = _new_file_plan(tracked, [new], {app: ["from src.feature import newmod"]})
    scope = plan.scopes[new]
    assert scope.basis == NEW_FILE and not scope.run_all
    assert scope.routes == (new, app)
    known = ["tests/test_app.py", "tests/test_other.py"]
    sel = _select_new([new, app], plan, (app, "tests/test_app.py"), known=known)
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("tests/test_app.py",)
    assert sel.basis[new] == NEW_FILE
    assert any("is new in this change, named by src/app.py" in r for r in sel.reasons)
    # A chain of added modules reaches the changed file at its top.
    helper = "src/feature/deep/helper.py"
    edits = {app: ["from src.feature import newmod"], new: ["from .deep import helper"]}
    chained = _new_file_plan(tracked, [new, helper], edits)
    assert chained.scopes[helper].routes == (helper, app, new)
    # A comment, or the word used as a plain name, loads nothing.
    edits = {app: ["# newmod comes later", "newmod = 1", "x = 1  # import newmod"]}
    assert _new_file_plan(tracked, [new], edits).scopes[new].run_all
    web = "web/src/main.ts"
    edits = {web: ["const x = 1 // import newmod", "/* from 'newmod' */"]}
    assert _new_file_plan([*tracked, web], [new], edits).scopes[new].run_all
    # A stem naming its directory is named by the directory, never by the stem.
    index = "web/widgets/index.ts"
    other = {web: ['import x from "../other/index"']}
    assert _new_file_plan([web], [index], other).scopes[index].run_all
    named = {web: ['import w from "./widgets"']}
    assert _new_file_plan([web], [index], named).scopes[index].routes == (index, web)


def test_a_new_file_beside_code_with_tests_runs_the_tests_reaching_its_siblings() -> None:
    """A directory-loaded file (a plugin) runs what reaches the code beside it, walked as one route."""
    new, old = "src/plugins/fresh.py", "src/plugins/existing.py"
    plan = _new_file_plan([old, "src/plugins/README.md", "tests/test_plugins.py"], [new])
    scope = plan.scopes[new]
    assert not scope.run_all
    assert scope.routes == (new, "src/plugins/*")
    assert plan.groups["src/plugins/*"] == (old,)
    assert "src/plugins/*" in plan.routes
    known = ["tests/test_plugins.py", "tests/test_core.py"]
    sel = _select_new([new], plan, ("src/plugins/*", "tests/test_plugins.py"), known=known)
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("tests/test_plugins.py",)
    assert any("beside 1 existing code file(s) in src/plugins/" in r for r in sel.reasons)


def test_a_new_file_nothing_names_and_nothing_sits_beside_runs_everything() -> None:
    """No namer and no sibling: no test can be known to load it."""
    new = "src/lonely/thing.py"
    plan = _new_file_plan(["src/app.py", "tests/test_app.py"], [new])
    assert plan.scopes[new].run_all
    sel = _select_new([new], plan, known=["tests/test_app.py"])
    assert sel.run_all
    assert sel.reasons[0] == (
        f"{new} changed: it is new in this change, no changed file names it and no "
        "existing code sits beside it."
    )
    # Siblings no test reaches leave its tests unknown too.
    beside = _new_file_plan(["src/lonely/other.py", "tests/test_app.py"], [new])
    sel = _select_new([new], beside, known=["tests/test_app.py"])
    assert sel.run_all
    assert "and no such test is known" in sel.reasons[0]


def test_a_new_migration_runs_the_tests_reaching_the_migrations_beside_it() -> None:
    """Alembic loads versions by directory; no file names a new one by its file name."""
    versions = "alembic/versions"
    new = f"{versions}/0042_add_column.py"
    old = (f"{versions}/0040_init.py", f"{versions}/0041_users.py")
    plan = _new_file_plan([*old, "alembic/env.py", "tests/test_migrations.py"], [new])
    assert not plan.scopes[new].run_all
    assert plan.groups[f"{versions}/*"] == old
    known = ["tests/test_migrations.py", "tests/test_core.py"]
    sel = _select_new([new], plan, (f"{versions}/*", "tests/test_migrations.py"), known=known)
    assert not sel.run_all, sel.reasons
    assert sel.test_files == ("tests/test_migrations.py",)


def test_new_test_code_and_files_another_scope_takes_keep_their_rules() -> None:
    """A new test runs itself, a new package init has its package scope, build config runs all."""
    from repowise.core.analysis.selection_scopes import NEW_FILE

    added = ["tests/test_new.py", "src/pkg/newsub/__init__.py", "Makefile", "src/pkg/new.py"]
    # Code a tool loads by its file name, which no import names, can change any test.
    added += ["src/pkg/playwright.config.ts", "src/pkg/jest.setup.js", "src/pkg/setupTests.ts"]
    plan = _new_file_plan(["src/pkg/__init__.py", "src/pkg/core.py"], added)
    assert {p for p, s in plan.scopes.items() if s.basis == NEW_FILE} == {"src/pkg/new.py"}
    assert plan.scopes["src/pkg/newsub/__init__.py"].basis == "package-importers"


def test_change_set_and_plan_scopes_find_a_committed_new_file(tmp_path) -> None:
    """Over git: the commit's added file gets the new-file scope, named by its importer."""
    import subprocess

    from repowise.core.analysis.changed_lines import change_set
    from repowise.core.analysis.selection_scopes import NEW_FILE
    from repowise.core.analysis.test_collection import plan_scopes, read_checkout

    def git(*args):
        who = ["-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run(["git", *who, *args], cwd=tmp_path, check=True, capture_output=True)

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "core.py").write_text("x = 1\n", encoding="utf-8")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "base")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "fresh.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (tmp_path / "pkg" / "core.py").write_text("from lib import fresh\nx = 1\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "add")

    change = change_set(str(tmp_path), "HEAD~1..HEAD")
    assert change.added == {"lib/fresh.py"}
    scope = plan_scopes(change, _NONE, read_checkout(tmp_path)).scopes["lib/fresh.py"]
    assert scope.basis == NEW_FILE
    assert scope.routes == ("lib/fresh.py", "pkg/core.py")


def test_an_owner_package_scope_routes_through_one_package_walk(tmp_path) -> None:
    """The package's code is walked as one ``<package>/`` route, not a route per file."""
    import subprocess

    from repowise.core.analysis.changed_lines import ChangeSet, FileDiff
    from repowise.core.analysis.test_collection import plan_scopes, read_checkout

    for path in ("web/package.json", "web/src/app.ts", "web/src/util.ts"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("{}\n" if path.endswith(".json") else "x\n", "utf-8")
    css = "web/src/styles/layout.css"
    (tmp_path / css).parent.mkdir(parents=True)
    (tmp_path / css).write_text("a {}\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    # A changed module in the package is looked up as itself, by its lines, not in the walk.
    files = {p: FileDiff(path=p) for p in (css, "web/src/util.ts")}
    change = ChangeSet(files=files, deleted=set(), label="t", base=None, head="h")
    plan = plan_scopes(change, _NONE, read_checkout(tmp_path))
    assert plan.scopes[css].basis == "owner-package"
    assert plan.scopes[css].routes == ("web/",)
    assert plan.routes == ["web/"]
    assert plan.groups == {"web/": ("web/src/app.ts",)}


def test_a_setup_module_has_no_ecosystem_scope_away_from_a_project_root() -> None:
    """``setup.py`` inside a package is code: the graph decides, not the Python ecosystem."""
    from repowise.core.analysis.selection_scopes import keeps_full_run
    from repowise.core.analysis.test_selection import project_dirs

    dirs = project_dirs(_TRACKED)
    module, packaging = "src/pkg/setup.py", "setup.py"
    scopes = trigger_scopes([module, packaging], _TRACKED, {}, _NONE, dirs)
    assert module not in scopes
    assert scopes[packaging].basis == "ecosystem"
    assert not needs_namers(module, _NONE, dirs)
    assert not keeps_full_run(module, _NONE, dirs)
    # Without the checkout's files the name decides.
    assert _scopes([module])[module].basis == "ecosystem"


def test_plan_scopes_counts_a_manifest_the_change_adds_as_a_project_root() -> None:
    """A change adding ``libs/new/pyproject.toml`` makes the ``setup.py`` beside it packaging."""
    from repowise.core.analysis.changed_lines import ChangeSet, FileDiff
    from repowise.core.analysis.test_collection import Checkout, plan_scopes
    from repowise.core.pytest_roots import read_pytest_roots

    tracked = ["pyproject.toml", "src/pkg/__init__.py", "src/pkg/setup.py", "libs/new/setup.py"]
    checkout = Checkout(tracked, [], read_pytest_roots([]), lambda _p: "", lambda _p: True)

    def plan(*changed):
        files = {p: FileDiff(path=p) for p in changed}
        change = ChangeSet(files=files, deleted=set(), label="t", base=None, head=None)
        return plan_scopes(change, _NONE, checkout)

    assert plan("src/pkg/setup.py").scopes == {}
    assert plan("libs/new/setup.py").scopes == {}
    added = plan("libs/new/setup.py", "libs/new/pyproject.toml")
    assert added.scopes["libs/new/setup.py"].basis == "ecosystem"
    assert "libs/new" in added.project_dirs


@pytest.mark.parametrize(
    "path",
    [
        "tests/fixtures/package.json",
        "tests/fixtures/app/Cargo.toml",
        "tests/fixtures/stacks/maven/pom.xml",
        "pkg/testdata/go.mod",
    ],
)
def test_a_manifest_in_a_test_data_tree_runs_the_tests_reading_it(path) -> None:
    """No build of this repo reads it: it is test data, like any file beside it."""
    reader = "tests/test_core.py"
    assert full_run_reason(path) == SHARED_TEST_DATA_REASON
    assert _scopes([path], {path: [reader]})[path].basis == "fixture-readers"
    # A manifest at the root or in a sub-project is still this repo's.
    assert full_run_reason("package.json") != SHARED_TEST_DATA_REASON
    assert full_run_reason("crate/Cargo.toml") == "dependencies can change any test"


def test_build_code_in_a_test_data_tree_keeps_its_rule() -> None:
    path = "tests/fixtures/app/build.gradle.kts"
    assert full_run_reason(path) == "build or test configuration can change any test"


def test_go_embed_names_the_markdown_it_compiles() -> None:
    """A ``//go:embed`` of Markdown is a reader, so editing only that file is not skipped (#9079)."""
    from types import SimpleNamespace

    from repowise.core.analysis.test_collection import Checkout, plan_scopes
    from repowise.core.pytest_roots import read_pytest_roots

    files = {
        "go.mod": "module banner\n",
        "banner.go": (
            'package banner\n\nimport _ "embed"\n\n'
            "//go:embed docs/help.md\nvar help string\n\n"
            "func Help() string { return help }\n"
        ),
        "banner_test.go": (
            'package banner\n\nimport "testing"\n\n'
            'func TestHelp(t *testing.T) {\n    if Help() != "hello" { t.Fatal("unexpected") }\n}\n'
        ),
        "docs/help.md": "hello",
        "docs/unreferenced.md": "other",
        "other/docs/help.md": "elsewhere",
        "pkg/banner.go": (
            'package pkg\n\nimport _ "embed"\n\n//go:embed docs/help.md\nvar help string\n'
        ),
    }
    checkout = Checkout(sorted(files), [], read_pytest_roots([]), files.get, files.__contains__)
    change = SimpleNamespace(
        files=["docs/help.md"], deleted=[], added=[], head="HEAD", label="base"
    )
    plan = plan_scopes(change, _NONE, checkout)
    assert plan.namers["docs/help.md"] == ["banner.go"]
    assert plan.scopes["docs/help.md"].basis == "named-by"
    assert plan.scopes["docs/help.md"].namers == ("banner.go",)

    reached = _select(
        ["docs/help.md"],
        _tiers(("banner.go", "banner_test.go")),
        namers={"docs/help.md": ["banner.go"]},
        known_tests=["banner_test.go"],
    )
    assert not reached.run_all, reached.reasons
    assert reached.test_files == ("banner_test.go",)
    assert reached.basis == {"docs/help.md": "named-by"}

    unread = SimpleNamespace(
        files=["docs/unreferenced.md"], deleted=[], added=[], head="HEAD", label="base"
    )
    assert "docs/unreferenced.md" not in plan_scopes(unread, _NONE, checkout).namers
    skipped = _select(["docs/unreferenced.md"])
    assert skipped.basis["docs/unreferenced.md"] == "no-tests-needed"


def test_go_embed_directive_is_not_an_ordinary_comment() -> None:
    """A real ``//go:embed`` names the file; a comment, a string, or another directory does not."""
    sources = [
        ("banner.go", "//go:embed docs/help.md extra.md\nvar help string\n"),
        ("quoted.go", '//go:embed "docs/help.md"\nvar help string\n'),
        ("spaces.go", '//go:embed "docs/with spaces.md"\nvar help string\n'),
        ("glob.go", "//go:embed docs/*\nvar f embed.FS\n"),
        ("dir.go", "//go:embed docs\nvar f embed.FS\n"),
        ("indent.go", "\t//go:embed docs/help.md\nvar help string\n"),
        ("comment.go", "// see docs/help.md\nvar x = 1\n"),
        ("spaced.go", "// go:embed docs/help.md\nvar x = 1\n"),
        ("string.go", 'var s = "//go:embed docs/help.md"\n'),
        ("block.go", "/*\n//go:embed docs/help.md\n*/\nvar x = 1\n"),
        ("raw.go", "var s = `\n//go:embed docs/help.md\n`\n"),
        ("trail.go", "var x = 1 //go:embed docs/help.md\n"),
        ("pkg/banner.go", "//go:embed docs/help.md\nvar help string\n"),
    ]
    named = file_namers(["docs/help.md", "docs/with spaces.md"], sources)
    assert named["docs/help.md"] == [
        "banner.go",
        "dir.go",
        "glob.go",
        "indent.go",
        "quoted.go",
    ]
    assert named["docs/with spaces.md"] == ["dir.go", "glob.go", "spaces.go"]
