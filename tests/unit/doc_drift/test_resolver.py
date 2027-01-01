"""Resolution rules: four verdicts, and the anchoring rule that earns them."""

from __future__ import annotations

import pytest

from repowise.core.analysis.doc_drift import resolver
from repowise.core.analysis.doc_drift.extractor import extract
from repowise.core.analysis.doc_drift.models import DocReference, DriftKind, DriftVerdict
from repowise.core.analysis.doc_drift.resolver import (
    RepoIndex,
    anchor_host,
    join_relative,
    resolve,
)

TREE = frozenset(
    {
        "README.md",
        "Makefile",
        "package.json",
        "docs/guide.md",
        "docs/architecture/ARCHITECTURE.md",
        "src/app.py",
        "src/util/helpers.py",
        "src/util/dup.py",
        "other/dup.py",
    }
)


def _index(**kw) -> RepoIndex:
    return RepoIndex.build(
        tracked_paths=kw.get("tree", TREE),
        doc_text=kw.get("docs", {}),
        manifest_text=kw.get("manifests", {}),
    )


def _ref(target: str, kind=DriftKind.PATH, doc="docs/architecture/ARCHITECTURE.md"):
    return DocReference(kind, target, target, doc, 1, "ctx")


# ---------------------------------------------------------------------------
# Rule 1: a reference is checkable only when anchored
# ---------------------------------------------------------------------------


def test_exact_path_resolves():
    assert resolve(_index(), _ref("src/app.py")).verdict is DriftVerdict.RESOLVED


def test_directory_resolves():
    assert resolve(_index(), _ref("src/util")).verdict is DriftVerdict.RESOLVED


def test_anchored_path_with_no_candidate_is_missing():
    res = resolve(_index(), _ref("src/util/gone.py"))
    assert res.verdict is DriftVerdict.MISSING
    assert res.origin == "path_no_candidate"


@pytest.mark.parametrize(
    "target",
    ["CLAUDE.md", "config.yaml", "state.json", "login.py", "opencode.json"],
)
def test_bare_filenames_are_never_checkable(target: str):
    """Rule 1. Bare filenames are never checkable.

    These are files Repowise writes into the user's tree, or invented
    examples. Phase 1's first run flagged 639 paths at a 49% rate, nearly all
    of this family. Requiring a separator plus a real first segment took the
    class to 1.3%.
    """
    assert resolve(_index(), _ref(target)).verdict is DriftVerdict.UNCHECKABLE


@pytest.mark.parametrize(
    "target", ["routes/web.php", "vendor/thing/ext_localconf.php", "app/models/user.rb"]
)
def test_foreign_first_segment_is_uncheckable(target: str):
    """A framework the docs merely describe is not this repository."""
    res = resolve(_index(), _ref(target))
    assert res.verdict is DriftVerdict.UNCHECKABLE
    assert res.detail == "unanchored"


# ---------------------------------------------------------------------------
# Rule: a path the prose places in the reader's own project is uncheckable,
# before anchoring even runs (#2743)
# ---------------------------------------------------------------------------


def _sentence_ref(context: str, raw: str, target: str | None = None) -> DocReference:
    """A reference whose ``context`` is a full sentence, not a bare marker.

    ``_ref`` above sets ``context="ctx"``, which carries no prose for the
    reader-project check to read, so these tests build the real shape.
    """
    return DocReference(
        DriftKind.PATH, raw, target or raw, "docs/architecture/ARCHITECTURE.md", 1, context
    )


@pytest.mark.parametrize(
    "context,raw",
    [
        (
            "Add this to your project's `src/setupTests.ts`:",
            "src/setupTests.ts",
        ),
        (
            "Then add the plugin to your project's `config/app.config.ts`.",
            "config/app.config.ts",
        ),
    ],
)
def test_a_path_in_the_readers_own_project_is_uncheckable(context: str, raw: str):
    """Even though ``src``/``config`` are real top-level dirs here, these are not."""
    res = resolve(_index(), _sentence_ref(context, raw))
    assert res.verdict is DriftVerdict.UNCHECKABLE
    assert res.detail == "reader-project"


@pytest.mark.parametrize(
    "target",
    [
        ".github/copilot-instructions.md",
        ".github/instructions/foo.instructions.md",
        ".vscode/settings.json",
        ".vscode/mcp.json",
        ".cursor/rules/does-not-exist.mdc",
        ".kiro/steering/x.md",
        "AGENTS.md",
        "CLAUDE.md",
    ],
)
def test_tool_config_paths_are_uncheckable(target: str):
    """#3175: a well-known agent/editor config path is a reader-project
    reference, not drift about this repository.

    The repo here has `.github/` (and `.vscode/`, `.cursor/`) as top-level
    directories, so without the exemption the anchoring rule promoted a
    non-existent `.github/copilot-instructions.md` to a false MISSING.
    """
    tree = TREE | {
        ".github/workflows/ci.yml",
        ".vscode/launch.json",
        ".cursor/rules/x.mdc",
    }
    res = resolve(_index(tree=tree), _ref(target))
    assert res.verdict is DriftVerdict.UNCHECKABLE
    assert res.detail == "tool-config"


@pytest.mark.parametrize(
    "target",
    [
        "docs/CLAUDE.md",
        "docs/AGENTS.md",
        ".claude/CLAUDE.md",
        ".vscode/nested/mcp.json",
        ".github/deep/copilot-instructions.md",
        ".github/instructions/deep/nested/x.instructions.md",
    ],
)
def test_nested_tool_config_names_keep_the_normal_verdict(target: str):
    """A same-named file at a deeper path is an ordinary repository path: if
    it was deleted, the drift must still be reported, not swallowed as
    tool-config. Each file exemption therefore matches at its exact depth.
    """
    tree = TREE | {
        ".vscode/launch.json",
        ".claude/settings.local.json",
        ".github/workflows/ci.yml",
    }
    res = resolve(_index(tree=tree), _ref(target))
    assert res.verdict is DriftVerdict.MISSING
    assert res.detail == "no-candidate"


def test_present_tool_config_path_still_resolves():
    """#3175: a tool-config path that DOES exist resolves normally, so real
    drift on the repo's own `.github/copilot-instructions.md` is still caught.
    """
    tree = TREE | {".github/copilot-instructions.md"}
    res = resolve(_index(tree=tree), _ref(".github/copilot-instructions.md"))
    assert res.verdict is DriftVerdict.RESOLVED


def test_other_github_paths_remain_missing():
    """#3175 regression: only the named tool-config paths are exempted. A
    non-existent `.github/workflows/gone.yml` (which the issue explicitly calls
    out) must still be reported as MISSING, not swallowed as tool-config.
    """
    tree = TREE | {".github/workflows/ci.yml"}
    res = resolve(_index(tree=tree), _ref(".github/workflows/gone.yml"))
    assert res.verdict is DriftVerdict.MISSING
    assert res.detail == "no-candidate"


def test_a_missing_path_on_a_neutral_line_still_reports():
    context = "See `src/index.ts` for the entry point, and `src/gone.py` which was removed."
    res = resolve(_index(), _sentence_ref(context, "src/gone.py"))
    assert res.verdict is DriftVerdict.MISSING
    assert res.detail == "no-candidate"


def test_an_earlier_sentences_reader_project_phrase_does_not_leak_forward():
    """The check is scoped to the current sentence, not the whole line."""
    context = "This mirrors your project's layout. See `src/gone.py` for details."
    res = resolve(_index(), _sentence_ref(context, "src/gone.py"))
    assert res.verdict is DriftVerdict.MISSING


@pytest.mark.parametrize(
    "context,raw",
    [
        ("To validate a rule, run that repository's `src/validate.py`.", "src/validate.py"),
        ("The upstream repo keeps `src/check.py` for this.", "src/check.py"),
        ("In the acme/scanner repository, `src/lint.py` does the rest.", "src/lint.py"),
        ("Another project's `docs/setup.md` covers it.", "docs/setup.md"),
        ("Run `src/validate.py` in that repository.", "src/validate.py"),
        ("Copy `src/check.py` from the upstream repo.", "src/check.py"),
        ("See `src/lint.py` in the acme/scanner repo.", "src/lint.py"),
        ("In that repository, run `src/validate.py` and `src/lint.py`.", "src/lint.py"),
        ("`src/validate.py` and `src/lint.py` in that repository do this.", "src/validate.py"),
        ("The upstream projects keep `src/check.py`.", "src/check.py"),
        ("Run the upstream repos' `src/check.py`.", "src/check.py"),
    ],
)
def test_a_path_in_another_repository_is_uncheckable(context: str, raw: str):
    """``src``/``docs`` exist here too, but the sentence puts these paths elsewhere."""
    res = resolve(_index(), _sentence_ref(context, raw))
    assert res.verdict is DriftVerdict.UNCHECKABLE
    assert res.detail == "other-repository"


def test_dotted_repository_name_does_not_end_the_sentence():
    text = "In the acme/scanner.js repo, `src/x.py` handles it."
    ref = next(ref for ref in extract(text, "docs/guide.md") if ref.raw == "src/x.py")
    res = resolve(_index(), ref)
    assert res.verdict is DriftVerdict.UNCHECKABLE
    assert res.detail == "other-repository"


def test_previous_wrapped_line_is_considered_for_repository_context():
    text = "In the acme/scanner repo,\n`src/x.py` handles it."
    ref = next(ref for ref in extract(text, "docs/guide.md") if ref.raw == "src/x.py")
    assert ref.previous_context == "In the acme/scanner repo,"
    res = resolve(_index(), ref)
    assert res.verdict is DriftVerdict.UNCHECKABLE
    assert res.detail == "other-repository"


def test_sentence_ending_after_code_span_does_not_leak_reader_context():
    context = "Clone your repo with `git`. Then see `src/gone.py`."
    res = resolve(_index(), _sentence_ref(context, "src/gone.py"))
    assert res.verdict is DriftVerdict.MISSING


def test_repeated_path_on_previous_line_does_not_steal_current_context():
    text = "In the acme/scanner repo, `src/x.py`.\nAlso `src/x.py` is listed."
    refs = extract(text, "docs/guide.md")
    ref = next(ref for ref in refs if ref.raw == "src/x.py" and ref.line == 2)
    assert ref.previous_context == "In the acme/scanner repo, `src/x.py`."
    res = resolve(_index(), ref)
    assert res.verdict is DriftVerdict.MISSING


def test_heading_does_not_become_previous_repository_context():
    text = "## Your project setup\nSee `src/gone.py` for details."
    ref = next(ref for ref in extract(text, "docs/guide.md") if ref.raw == "src/gone.py")
    assert ref.previous_context == ""
    res = resolve(_index(), ref)
    assert res.verdict is DriftVerdict.MISSING


@pytest.mark.parametrize(
    "text",
    [
        "- Your project uses Python\n- `src/gone.py` holds the entry point",
        "- Your project uses Python\n  - `src/gone.py` holds the entry point",
        "1. Open your project\n2. `src/gone.py` holds the entry point",
        "Set up your project\n1) `src/gone.py` holds the entry point",
        "\u2022 Your project uses Python\n\u2022 `src/gone.py` holds the entry point",
        "| Config | your project |\n| Loader | `src/gone.py` |",
        "Config | your project\nLoader | `src/gone.py`",
        "Add this to your project:\n```py\nx = 1\n```\nThe loader is `src/gone.py`.",
        "> Add this to your project:\n> ```py\n> x = 1\n> ```\n> The loader is `src/gone.py`.",
        "Add this to your project:\n\nThe loader is `src/gone.py`.",
        "Add this to your project\n> The loader is `src/gone.py`.",
        "> Add this to your project\n\n`src/gone.py` is the loader.",
        "> Add this to your project\n>\n> `src/gone.py` is the loader.",
        "> - Your project uses Python\n> - `src/gone.py` holds the entry point",
        "Your project setup\n---\n`src/gone.py` is the loader.",
        "<summary>Your project</summary>\nThe loader is `src/gone.py`.",
        "::: tip Your project\nThe loader is `src/gone.py`.\n:::",
        "[^1]: Copy it into your project\n[^2]: The loader is `src/gone.py`",
        "Config: your project  \nLoader: `src/gone.py`",
        "Config: your project<br>\nLoader: `src/gone.py`",
        "**Copy it into your project.** The loader is `src/gone.py`.",
        "_Copy it into your project._ The loader is `src/gone.py`.",
        "(Run it in your project.) The loader is `src/gone.py`.",
        "[Run it in your project.] The loader is `src/gone.py`.",
        '"Run it in your project." The loader is `src/gone.py`.',
        "**Is it in your project?** The loader is `src/gone.py`.",
        "(Run it in your project!) The loader is `src/gone.py`.",
        "Run it in your project.[^1] The loader is `src/gone.py`.",
        "**Copy it into your project.**\nThe loader is `src/gone.py`.",
        "Mark your project with a ` key\nfirst. The loader is `src/gone.py`.",
    ],
)
@pytest.mark.parametrize("project", ["your project", "that repository"])
def test_another_block_or_sentence_does_not_hide_a_missing_path(text: str, project: str):
    text = text.replace("your project", project).replace("Your project", project.capitalize())
    ref = next(ref for ref in extract(text, "docs/guide.md") if ref.raw == "src/gone.py")
    assert resolve(_index(), ref).verdict is DriftVerdict.MISSING


def test_a_reader_phrase_on_the_line_above_does_not_hide_a_missing_path():
    text = "Hooks and skills you add to your agent\nare described in `src/gone.py`."
    ref = next(ref for ref in extract(text, "docs/guide.md") if ref.raw == "src/gone.py")
    assert ref.previous_context
    assert resolve(_index(), ref).verdict is DriftVerdict.MISSING


@pytest.mark.parametrize(
    "text",
    [
        "- In the acme/scanner repo,\n  `src/gone.py` handles it.",
        "1. In the acme/scanner repo,\n   `src/gone.py` handles it.",
        "> In the acme/scanner\n> repo, `src/gone.py` handles it.",
        "See the docs. In the acme/scanner.js\nrepo, `src/gone.py` handles it.",
    ],
)
def test_a_sentence_wrapped_inside_one_block_keeps_its_repository(text: str):
    ref = next(ref for ref in extract(text, "docs/guide.md") if ref.raw == "src/gone.py")
    res = resolve(_index(), ref)
    assert res.verdict is DriftVerdict.UNCHECKABLE
    assert res.detail == "other-repository"


@pytest.mark.parametrize(
    "context",
    [
        "This repository keeps `src/gone.py` for this.",
        "The upstream tool calls our `src/gone.py`.",
        "Unlike other projects, we ship `src/gone.py`.",
        "Like any other project, we keep `src/gone.py` here.",
        "Their codebase review covers `src/gone.py`.",
        "Our client/server repo ships `src/gone.py`.",
        "The upstream repo is archived. Our `src/gone.py` replaced it.",
        "Keep `src/gone.py` in this repository, not the upstream one.",
        "See `src/gone.py`. In that repository, run it.",
    ],
)
def test_a_missing_path_in_this_repository_still_reports(context: str):
    res = resolve(_index(), _sentence_ref(context, "src/gone.py"))
    assert res.verdict is DriftVerdict.MISSING


def test_a_path_climbing_out_of_the_repository_is_never_missing():
    text = "See [it](../../other-repo/src/x.py) and `../other-repo/src/y.py`.\n"
    refs = extract(text, "docs/guide.md")
    assert {r.raw for r in refs} == {"../../other-repo/src/x.py", "../other-repo/src/y.py"}
    assert {resolve(_index(), r).verdict for r in refs} == {DriftVerdict.UNCHECKABLE}


def test_a_bare_your_with_no_recognised_phrase_is_still_checked():
    """'you can find it in ...' must not be swallowed by a bare 'your'."""
    context = "You can find it in `src/gone.py`."
    res = resolve(_index(), _sentence_ref(context, "src/gone.py"))
    assert res.verdict is DriftVerdict.MISSING


# ---------------------------------------------------------------------------
# Rule 6: ambiguous is never reported as missing
# ---------------------------------------------------------------------------


def test_single_basename_match_is_ambiguous_not_missing():
    """Phase 1 found five of these. Reporting them as drift would be wrong."""
    res = resolve(_index(), _ref("src/helpers.py"))
    assert res.verdict is DriftVerdict.AMBIGUOUS
    assert res.confidence == 0.0


def test_multiple_basename_matches_are_ambiguous():
    res = resolve(_index(), _ref("src/nested/dup.py"))
    assert res.verdict is DriftVerdict.AMBIGUOUS
    assert "basename-multi" in res.detail


@pytest.mark.parametrize(
    "destination, filename",
    [
        ("my%20guide.md", "my guide.md"),
        ("caf%C3%A9.md", "café.md"),
        ("my%23guide.md", "my#guide.md"),
        ("my%2520guide.md", "my%20guide.md"),
        ("literal+plus.md", "literal+plus.md"),
    ],
)
def test_local_link_decodes_url_path_once(destination: str, filename: str):
    doc = "docs/index.md"
    ref = next(r for r in extract(f"[guide]({destination})", doc) if r.kind is DriftKind.LINK)
    idx = _index(tree={doc, f"docs/{filename}"})

    res = resolve(idx, ref)

    assert ref.target == destination
    assert (res.verdict, res.resolved_target) == (DriftVerdict.RESOLVED, f"docs/{filename}")


def test_invalid_utf8_link_keeps_literal_target_without_crashing():
    doc = "docs/index.md"
    ref = next(r for r in extract("[guide](bad%FF.md)", doc) if r.kind is DriftKind.LINK)
    idx = _index(tree={doc, "docs/bad%FF.md"})

    res = resolve(idx, ref)

    assert (res.verdict, res.resolved_target) == (DriftVerdict.RESOLVED, "docs/bad%FF.md")


def test_prose_path_keeps_percent_escape_literal():
    ref = _ref("src/my%20guide.py")
    idx = _index(tree={"src/my%20guide.py", "src/my guide.py"})

    res = resolve(idx, ref)

    assert (res.verdict, res.resolved_target) == (DriftVerdict.RESOLVED, "src/my%20guide.py")


def test_same_document_anchor_does_not_decode_literal_percent_in_document_path():
    doc = "docs/my%20guide.md"
    ref = next(r for r in extract("[top](#intro)", doc) if r.kind is DriftKind.ANCHOR)
    idx = _index(tree={doc}, docs={doc: "# Intro\n"})

    res = resolve(idx, ref)

    assert anchor_host(idx, ref) == doc
    assert res.verdict is DriftVerdict.RESOLVED


def test_encoded_hash_filename_and_fragment_resolve_to_same_document():
    doc = "docs/index.md"
    refs = extract("[guide](my%23guide.md#topic)", doc)
    idx = _index(tree={doc, "docs/my#guide.md"}, docs={"docs/my#guide.md": "## Topic\n"})

    link = next(r for r in refs if r.kind is DriftKind.LINK)
    anchor = next(r for r in refs if r.kind is DriftKind.ANCHOR)
    assert resolve(idx, link).resolved_target == "docs/my#guide.md"
    assert resolve(idx, anchor).verdict is DriftVerdict.RESOLVED


def test_relative_link_resolves_against_its_own_document():
    ref = DocReference(DriftKind.LINK, "../guide.md", "../guide.md",
                       "docs/architecture/ARCHITECTURE.md", 1, "ctx")
    res = resolve(_index(), ref)
    assert res.verdict is DriftVerdict.RESOLVED
    assert res.detail == "relative-to-doc"


# ---------------------------------------------------------------------------
# join_relative: normalize segments, never strip characters (#4014)
# ---------------------------------------------------------------------------


def test_join_relative_keeps_the_leading_dot_of_a_dotfile_directory():
    assert (
        join_relative("docs/index.md", "../.github/workflows/ci.yml") == ".github/workflows/ci.yml"
    )


def test_join_relative_keeps_parent_segments_that_escape_the_root():
    assert join_relative("docs/index.md", "../../other-repo/README.md") == "../other-repo/README.md"


def test_a_link_into_dotgithub_resolves_instead_of_reporting_drift():
    idx = _index(tree=TREE | {".github/workflows/ci.yml"})
    ref = DocReference(
        DriftKind.LINK,
        "../.github/workflows/ci.yml",
        "../.github/workflows/ci.yml",
        "docs/index.md",
        1,
        "ctx",
    )
    res = resolve(idx, ref)
    assert res.verdict is DriftVerdict.RESOLVED
    assert res.detail == "relative-to-doc"
    assert res.resolved_target == ".github/workflows/ci.yml"


def test_a_link_that_escapes_the_repository_root_is_uncheckable():
    ref = DocReference(
        DriftKind.LINK,
        "../../other-repo/README.md",
        "../../other-repo/README.md",
        "docs/index.md",
        1,
        "ctx",
    )
    res = resolve(_index(), ref)
    assert res.verdict is DriftVerdict.UNCHECKABLE
    assert res.detail == "unanchored"


# ---------------------------------------------------------------------------
# A link reads like a renderer reads it: from its own document (#5473)
# ---------------------------------------------------------------------------

_SIBLINGS = frozenset({"setup.md", "docs/setup.md", "missing.md", "docs/guide.md", "src/app.py"})


def _resolve_in_guide(text: str, kind: DriftKind = DriftKind.LINK, tree=_SIBLINGS):
    ref = next(r for r in extract(text, "docs/guide.md") if r.kind is kind)
    return resolve(_index(tree=tree), ref)


def test_a_link_reads_the_sibling_over_the_root_file_of_the_same_name():
    res = _resolve_in_guide("[setup](setup.md)")
    assert (res.verdict, res.detail, res.resolved_target) == (
        DriftVerdict.RESOLVED, "relative-to-doc", "docs/setup.md"
    )


def test_a_link_only_the_root_file_could_satisfy_is_missing():
    """GitHub serves a 404 here; the root ``missing.md`` sharing the basename
    does not make it ambiguous."""
    res = _resolve_in_guide("[x](missing.md)")
    assert (res.verdict, res.detail) == (DriftVerdict.MISSING, "no-candidate")


def test_a_slash_rooted_link_reads_the_root_only():
    res = _resolve_in_guide("[s](/setup.md)")
    assert (res.verdict, res.detail, res.resolved_target) == (
        DriftVerdict.RESOLVED, "exact", "setup.md"
    )
    # Never the document's own directory, even where that file exists.
    res = _resolve_in_guide("[x](/src/x.py)", tree=_SIBLINGS | {"docs/src/x.py"})
    assert res.verdict is DriftVerdict.MISSING


def test_a_dot_relative_backticked_path_reads_the_document_directory_first():
    """`./setup.md` in ``docs/`` is the sibling; `./missing.md`, with no sibling, the root file."""
    res = _resolve_in_guide("See `./setup.md`.", DriftKind.PATH)
    assert (res.detail, res.resolved_target) == ("relative-to-doc", "docs/setup.md")
    res = _resolve_in_guide("See `./missing.md`.", DriftKind.PATH)
    assert (res.verdict, res.detail, res.resolved_target) == (
        DriftVerdict.RESOLVED, "exact", "missing.md"
    )


def test_a_dot_relative_backticked_command_falls_back_to_the_root():
    """Review split-a #1: "Run `./scripts/setup.sh`" in ``docs/`` means from the root."""
    tree = _SIBLINGS | {"scripts/setup.sh"}
    res = _resolve_in_guide("Run `./scripts/setup.sh`.", DriftKind.PATH, tree=tree)
    assert (res.verdict, res.detail, res.resolved_target) == (
        DriftVerdict.RESOLVED, "exact", "scripts/setup.sh"
    )


def test_a_dot_relative_illustration_is_not_anchored_by_its_document_directory():
    """Joined to ``docs/``, `./site.css` would pass anchoring and report MISSING."""
    res = _resolve_in_guide("The `./site.css` fallback.", DriftKind.PATH)
    assert (res.verdict, res.detail) == (DriftVerdict.UNCHECKABLE, "unanchored")


def test_a_root_relative_backticked_path_still_resolves_from_the_root():
    res = _resolve_in_guide("See `src/app.py`.", DriftKind.PATH)
    assert (res.verdict, res.detail, res.resolved_target) == (
        DriftVerdict.RESOLVED, "exact", "src/app.py"
    )


@pytest.mark.parametrize(
    "tree", [_SIBLINGS | {"guide.md"}, _SIBLINGS - {"docs/guide.md"} | {"guide.md"}]
)
def test_anchor_host_and_the_link_verdict_read_the_same_file(tree):
    refs = extract("[g](guide.md#h)", "docs/a.md")
    anchor, link = (next(r for r in refs if r.kind is k) for k in (DriftKind.ANCHOR, DriftKind.LINK))
    idx = _index(tree=tree)
    host = anchor_host(idx, anchor)
    assert host == "docs/guide.md"
    assert (host in idx.files) is (resolve(idx, link).verdict is DriftVerdict.RESOLVED)


# ---------------------------------------------------------------------------
# Anchors: rules 4 and 5
# ---------------------------------------------------------------------------


def _anchor_index(readme: str, tree=None):
    return RepoIndex.build(
        tracked_paths=tree or TREE,
        doc_text={"README.md": readme},
        manifest_text={},
    )


def _anchor_ref(fragment: str):
    return DocReference(
        DriftKind.ANCHOR, f"../README.md#{fragment}", f"../README.md#{fragment}",
        "docs/guide.md", 1, "ctx",
    )


def test_heading_anchor_resolves():
    idx = _anchor_index("## Start in minutes\n")
    assert resolve(idx, _anchor_ref("start-in-minutes")).verdict is DriftVerdict.RESOLVED


def test_renamed_heading_is_missing():
    """The class no linter catches: each document is internally valid and the
    target file exists. Only the pair is wrong."""
    idx = _anchor_index("## Start in minutes (no API key)\n")
    res = resolve(idx, _anchor_ref("quickstart-under-5-minutes-no-api-key"))
    assert res.verdict is DriftVerdict.MISSING
    assert res.origin == "anchor_no_heading"


@pytest.mark.parametrize("tag", ['<a id="code-health"></a>', "<a name='code-health'>"])
def test_explicit_html_anchors_are_link_targets(tag: str):
    """Rule 4. A declared target no heading slug reproduces.

    A heading-only checker calls every one of them broken; this was the single
    largest false-positive family in Phase 1's first run.
    """
    idx = _anchor_index(f"{tag}\n\n## Something Else\n")
    assert resolve(idx, _anchor_ref("code-health")).verdict is DriftVerdict.RESOLVED


def test_each_whitespace_character_becomes_its_own_dash():
    """Rule 5. ``SQL + dbt`` slugs to ``sql--dbt``, not ``sql-dbt``.

    Collapsing whitespace runs accounted for 70% of this class's findings in
    Phase 1's first run.
    """
    idx = _anchor_index("## SQL + dbt\n")
    assert resolve(idx, _anchor_ref("sql--dbt")).verdict is DriftVerdict.RESOLVED
    assert resolve(idx, _anchor_ref("sql-dbt")).verdict is DriftVerdict.MISSING


def test_repeated_headings_get_githubs_numbered_anchors():
    """GitHub names the second ``## Usage`` ``#usage-1`` and the third
    ``#usage-2``; only one more suffix than there are repeats exists."""
    idx = _anchor_index("## Usage\n\n## Usage\n\nUsage\n-----\n")
    for fragment in ("usage", "usage-1", "usage-2"):
        assert resolve(idx, _anchor_ref(fragment)).verdict is DriftVerdict.RESOLVED
    res = resolve(idx, _anchor_ref("usage-3"))
    assert res.verdict is DriftVerdict.MISSING
    assert res.origin == "anchor_no_heading"


def test_a_suffix_skips_a_slug_a_literal_heading_already_took():
    """``## Usage 1`` claims ``usage-1``, so the repeated ``## Usage`` after it
    becomes ``usage-2``, and a later repeat of ``## Usage 1`` becomes
    ``usage-1-1``. This is github-slugger's bookkeeping, not a naive count."""
    idx = _anchor_index("## Usage\n\n## Usage 1\n\n## Usage\n\n## Usage 1\n")
    anchors = idx.doc_anchors("README.md")
    assert {"usage", "usage-1", "usage-2", "usage-1-1"} <= anchors
    assert "usage-3" not in anchors


def test_anchor_into_a_missing_document_is_uncheckable_not_missing():
    """The LINK row already reports the missing file; saying it twice would
    double-count one defect."""
    idx = _anchor_index("## Heading\n")
    ref = DocReference(DriftKind.ANCHOR, "docs/gone.md#x", "docs/gone.md#x",
                       "docs/guide.md", 1, "ctx")
    assert resolve(idx, ref).verdict is DriftVerdict.UNCHECKABLE


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def test_make_target_resolves_and_missing_target_is_flagged():
    idx = _index(manifests={"Makefile": "build:\n\techo hi\ntest:\n\techo t\n"})
    ok = DocReference(DriftKind.COMMAND, "make build", "make:build", "docs/guide.md", 1, "c")
    bad = DocReference(DriftKind.COMMAND, "make gone", "make:gone", "docs/guide.md", 1, "c")
    assert resolve(idx, ok).verdict is DriftVerdict.RESOLVED
    assert resolve(idx, bad).verdict is DriftVerdict.MISSING


def test_make_variable_assignment_is_not_a_target():
    """``CC := gcc`` is an assignment, not a target."""
    idx = _index(manifests={"Makefile": "CC := gcc\nbuild:\n\techo hi\n"})
    ref = DocReference(DriftKind.COMMAND, "make CC", "make:CC", "docs/guide.md", 1, "c")
    assert resolve(idx, ref).verdict is DriftVerdict.MISSING


def test_commands_are_uncheckable_without_a_manifest():
    idx = _index(manifests={})
    ref = DocReference(DriftKind.COMMAND, "make build", "make:build", "docs/guide.md", 1, "c")
    assert resolve(idx, ref).verdict is DriftVerdict.UNCHECKABLE


def test_npm_script_resolves():
    idx = _index(manifests={"package.json": '{"scripts": {"build": "tsc"}}'})
    ok = DocReference(DriftKind.COMMAND, "npm run build", "npm:build", "docs/guide.md", 1, "c")
    assert resolve(idx, ok).verdict is DriftVerdict.RESOLVED


def test_malformed_package_json_does_not_crash():
    idx = _index(manifests={"package.json": "{not json"})
    ref = DocReference(DriftKind.COMMAND, "npm run build", "npm:build", "docs/guide.md", 1, "c")
    assert resolve(idx, ref).verdict is DriftVerdict.UNCHECKABLE


# ---------------------------------------------------------------------------
# The guide confidence tier
# ---------------------------------------------------------------------------


def test_guide_documents_drop_one_confidence_tier():
    """A tier, not an exclusion: a guide naming a real file that moved is
    still drift."""
    plain = resolve(_index(), _ref("src/util/gone.py"), is_guide=False)
    guide = resolve(_index(), _ref("src/util/gone.py"), is_guide=True)
    assert plain.verdict is guide.verdict is DriftVerdict.MISSING
    assert guide.confidence < plain.confidence


def test_only_missing_carries_confidence():
    for target in ("src/app.py", "CLAUDE.md", "src/helpers.py"):
        assert resolve(_index(), _ref(target)).confidence == 0.0


def test_end_to_end_on_a_small_document():
    """Extraction and resolution agree on a document mixing all four classes."""
    text = (
        "# Doc\n\n"
        "Real path `src/app.py`, gone path `src/util/gone.py`.\n"
        "Run `make build`. See [readme](../README.md#heading).\n"
    )
    idx = RepoIndex.build(
        tracked_paths=TREE,
        doc_text={"README.md": "## Heading\n"},
        manifest_text={"Makefile": "build:\n\techo\n"},
    )
    verdicts = {
        (r.kind, resolve(idx, r).verdict) for r in extract(text, "docs/guide.md")
    }
    assert (DriftKind.PATH, DriftVerdict.RESOLVED) in verdicts
    assert (DriftKind.PATH, DriftVerdict.MISSING) in verdicts
    assert (DriftKind.COMMAND, DriftVerdict.RESOLVED) in verdicts
    assert (DriftKind.ANCHOR, DriftVerdict.RESOLVED) in verdicts


# ---------------------------------------------------------------------------
# The on-disk probe: present in the tree, absent from the index
# ---------------------------------------------------------------------------


def _probed_index(present: set[str], asked: list[str] | None = None) -> RepoIndex:
    def on_disk(rel: str) -> bool:
        if asked is not None:
            asked.append(rel)
        return rel in present

    return RepoIndex.build(TREE, {}, {}, on_disk=on_disk)


def test_unindexed_file_on_disk_is_uncheckable_not_missing():
    res = resolve(_probed_index({"src/util/fixture.py"}), _ref("src/util/fixture.py"))
    assert res.verdict is DriftVerdict.UNCHECKABLE
    assert res.detail == "outside-index"


def test_probe_that_finds_nothing_leaves_the_finding():
    res = resolve(_probed_index(set()), _ref("src/util/gone.py"))
    assert res.verdict is DriftVerdict.MISSING


def test_probe_is_asked_only_about_would_be_misses():
    asked: list[str] = []
    idx = _probed_index(set(), asked)
    resolve(idx, _ref("src/app.py"))
    resolve(idx, _ref("CLAUDE.md"))
    assert asked == []


# ---------------------------------------------------------------------------
# Claims the tree cannot answer
# ---------------------------------------------------------------------------


def _verdicts(text: str, doc: str, tree: set[str], manifests: dict[str, str] | None = None):
    idx = _index(tree=frozenset(tree | {doc}), manifests=manifests or {})
    return [resolve(idx, ref).verdict for ref in extract(text, doc)]


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        ("Create `src/mine.py`:", DriftVerdict.UNCHECKABLE),
        ("- Create a new `src/mine.py`", DriftVerdict.UNCHECKABLE),
        ("Create a workflow file at `src/mine.py` with this.", DriftVerdict.UNCHECKABLE),
        ("Create a story following `src/mine.py`.", DriftVerdict.MISSING),
        ("Create one. See `src/mine.py`.", DriftVerdict.MISSING),
        ("To create a new config, look at `src/mine.py`.", DriftVerdict.MISSING),
        ("Create a story to check the notes at `src/mine.py`.", DriftVerdict.MISSING),
        ("This creates `src/mine.py`.", DriftVerdict.MISSING),
        ("Private rules go in `src/.tool/config.local.json`.", DriftVerdict.UNCHECKABLE),
        ("Read `src/local.json`.", DriftVerdict.MISSING),
    ],
)
def test_a_file_nobody_commits_is_uncheckable(text, verdict):
    assert _verdicts(text, "docs/a.md", {"src/app.py", "src/x.json"}) == [verdict]


@pytest.mark.parametrize(
    ("link", "verdict"),
    [
        ("images/a.png", DriftVerdict.AMBIGUOUS),
        ("images/gone.png", DriftVerdict.MISSING),
        # Half the path is not the whole path, and `../` says exactly where to look.
        ("shots/a.png", DriftVerdict.MISSING),
        ("../images/a.png", DriftVerdict.MISSING),
        # A page is followed from the document: only images are placed by the app.
        ("pages/b.md", DriftVerdict.MISSING),
    ],
)
def test_an_image_kept_under_another_folder_is_ambiguous(link, verdict):
    tree = {"app/webapp/images/a.png", "app/webapp/pages/b.md"}
    assert _verdicts(f"![x]({link})", "app/content/a.md", tree) == [verdict]


@pytest.mark.parametrize(
    ("makefile", "extra", "verdict"),
    [
        ("build:\n\techo\n", None, DriftVerdict.MISSING),
        ("include mk/common.mk\nbuild:\n\techo\n", None, DriftVerdict.UNCHECKABLE),
        ("-include local.mk\nbuild:\n\techo\n", None, DriftVerdict.UNCHECKABLE),
        ("-include .env\nbuild:\n\techo\n", None, DriftVerdict.MISSING),
        ("build:\n\techo\n%: Makefile\n\tsphinx-build $@\n", None, DriftVerdict.UNCHECKABLE),
        ("build:\n\techo\n%.o: %.c\n\tcc $<\n", None, DriftVerdict.MISSING),
        ("build:\n\techo\n", "CMakeLists.txt", DriftVerdict.UNCHECKABLE),
        ("build:\n\techo\n", "vendor/z/CMakeLists.txt", DriftVerdict.MISSING),
    ],
)
def test_a_make_target_declared_elsewhere_is_uncheckable(makefile, extra, verdict):
    tree = {"Makefile"} | ({extra} if extra else set())
    found = _verdicts("Run `make build`, then `make html`.", "docs/a.md", tree, {"Makefile": makefile})
    assert found == [DriftVerdict.RESOLVED, verdict]


def test_a_command_pattern_is_not_one_target():
    refs = extract("`make image-*`, `npm run serve:[app]`, `make image`", "docs/a.md")
    assert [ref.target for ref in refs] == ["make:image"]


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        ("Add yours (e.g. `src/mine.py`).", DriftVerdict.UNCHECKABLE),
        ("Two files, e.g. `src/app.py` and `src/mine.py`.", DriftVerdict.UNCHECKABLE),
        ("For example, put it at `src/mine.py`.", DriftVerdict.UNCHECKABLE),
        ("For example `src/mine.py`.", DriftVerdict.UNCHECKABLE),
        ("Personal settings go in `.tool/config.local.json`.", DriftVerdict.UNCHECKABLE),
        ("#### Example Script (`src/mine.py`):", DriftVerdict.UNCHECKABLE),
        ("- **Example**: `src/mine.py` for rotating", DriftVerdict.UNCHECKABLE),
        ("A change to `src/foo.py`.", DriftVerdict.UNCHECKABLE),
        ("Read `src/mine.py` if it exists.", DriftVerdict.UNCHECKABLE),
        ("There is no `src/mine.py`.", DriftVerdict.UNCHECKABLE),
        ("They are no longer registered in `src/mine.py`.", DriftVerdict.UNCHECKABLE),
        # Near misses that do claim the file.
        ("For example, retries live in `src/mine.py`.", DriftVerdict.MISSING),
        ("Jobs, e.g. nightly ones, start in `src/mine.py`.", DriftVerdict.MISSING),
        ("Start `src/compose.local.py`.", DriftVerdict.MISSING),
        ("See the example in `src/mine.py`.", DriftVerdict.MISSING),
        ("Pick one, e.g. a tool. Then edit `src/mine.py`.", DriftVerdict.MISSING),
        ("This is no longer slow, see `src/mine.py`.", DriftVerdict.MISSING),
        ("`src/old.py` is no longer used; edit `src/mine.py`.", DriftVerdict.MISSING),
        ("Run `src/mine.py` if the build fails.", DriftVerdict.MISSING),
        ("The food list is `src/food.py`.", DriftVerdict.MISSING),
    ],
)
def test_prose_that_does_not_claim_the_file_exists(text, verdict):
    assert _verdicts(text, "docs/a.md", {"src/app.py", ".tool/a.json"})[-1] == verdict


def test_an_example_link_is_still_followed():
    assert _verdicts("For example, see [b](gone.md).", "docs/a.md", {"docs/b.md"}) == [
        DriftVerdict.MISSING
    ]


def test_an_npm_script_in_a_mintlify_site_is_the_readers():
    manifests = {"package.json": '{"scripts": {"build": "x"}}', "Makefile": "all:\n\techo\n"}
    tree = {"docs/docs.json", "docs/index.mdx", "README.md", *manifests}
    text = "`npm run build`, `npm run dev`, `make gone`"
    resolved, missing, reader = (
        DriftVerdict.RESOLVED, DriftVerdict.MISSING, DriftVerdict.UNCHECKABLE,
    )
    assert _verdicts(text, "docs/index.mdx", tree, manifests) == [resolved, reader, missing]
    assert _verdicts(text, "README.md", tree, manifests) == [resolved, missing, missing]


def test_an_html_heading_declares_an_anchor():
    text = "[a](#gold-sponsors) [b](#silver)\n\n<h3 align=\"center\">Gold <b>Sponsors</b></h3>\n"
    idx = _index(tree=frozenset({"README.md"}), docs={"README.md": text})
    verdicts = [resolve(idx, ref).verdict for ref in extract(text, "README.md")]
    assert verdicts == [DriftVerdict.RESOLVED, DriftVerdict.MISSING]


def test_open_makefiles_are_looked_for_once_per_document(monkeypatch):
    text = "`cd api`, then " + ", ".join(f"`make gone{i}`" for i in range(5))
    manifests = {"Makefile": "build:\n\techo\n", "docs/Makefile": "%: Makefile\n\tsphinx $@\n"}
    idx = _index(tree=frozenset({"README.md", *manifests}), docs={"README.md": text}, manifests=manifests)
    searched = []

    class Counted:
        def finditer(self, text):
            searched.append(text)
            return ENTERS_RE.finditer(text)

    ENTERS_RE = resolver._ENTERS_RE
    monkeypatch.setattr(resolver, "_ENTERS_RE", Counted())
    verdicts = [resolve(idx, ref).verdict for ref in extract(text, "README.md")]
    assert verdicts == [DriftVerdict.MISSING] * 5
    assert searched == [text]


@pytest.mark.parametrize(
    ("doc", "text", "verdict"),
    [
        ("README.md", "Run `make html`.", DriftVerdict.MISSING),
        ("README.md", "`cd docs`, then `make html`.", DriftVerdict.UNCHECKABLE),
        ("README.md", "`make -C docs html` or `make html`", DriftVerdict.UNCHECKABLE),
        ("README.md", "`cd docs/api`, then `make html`.", DriftVerdict.MISSING),
        ("README.md", "`cd src`, `cd ./docs/`, then `make html`.", DriftVerdict.UNCHECKABLE),
        ("README.md", "`abcd docs`, `cd docs-old`, then `make html`.", DriftVerdict.MISSING),
        ("docs/README.md", "Run `make html`.", DriftVerdict.UNCHECKABLE),
    ],
)
def test_an_open_makefile_speaks_for_the_documents_that_run_it(doc, text, verdict):
    manifests = {"Makefile": "build:\n\techo\n", "docs/Makefile": "%: Makefile\n\tsphinx $@\n"}
    idx = _index(tree=frozenset({doc, *manifests}), docs={doc: text}, manifests=manifests)
    assert resolve(idx, extract(text, doc)[-1]).verdict == verdict
