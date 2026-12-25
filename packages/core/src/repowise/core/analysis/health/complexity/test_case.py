"""Is one walked function a test case its framework would run?

The walker has always known whether a *file* is a test. Nothing knew whether a
*function* was, because every marker that needed to ask could lean on something
else: ``mock_saturated_test`` skips a function with no assertions at all, and
calls that a fixture. ``assertion_free_test`` inverts exactly that predicate, so
it inherits none of that protection and needs the real question answered.

Each language answers it a different way, and a row states which way:

* a **name prefix** (Python's ``test_``, Go's ``TestXxx``),
* a **callback callee**, for a framework whose cases are anonymous functions
  passed to ``it(...)`` / ``test(...)``,
* an **annotation**, for JUnit, which puts the answer in ``@Test``.

A name-prefix or callback-callee language is one row and nothing else. An
annotation language is not: ``_annotation_names`` reads Java's ``modifiers``
subtree, so the health walk finds no case in a language that spells them
differently (C#'s ``[Fact]`` under ``attribute_list``). The graph keeps the
marker text for both, which :func:`test_case_by_marker` reads.

Three deliberate exclusions, each of which would otherwise be a false positive
the marker could never defend:

* Go's ``BenchmarkXxx`` / ``FuzzXxx`` / ``ExampleXxx``. A benchmark has nothing
  to assert, and an ``Example``'s oracle is its ``// Output:`` comment.
* ``describe`` / ``beforeEach`` and their kin. A suite callback is already
  transparent to the walker (``ast_utils._is_test_suite_callback``); a setup
  callback is a real function entry, and it is a fixture, not a case.
* Anything with no row: a language absent from :data:`TEST_CASE_DIALECTS`
  classifies nothing, so it produces no finding rather than a guess.

The verdict depends on the function node and the language, never on the file
path. ``HealthWalkCache`` keys on bytes and the grammar alone, so a field
derived from anything else in the path would be served from a byte-identical
file elsewhere in the tree. The test-file
gate stays in the biomarker, which sees ``ctx.file_path``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Node

#: Suffix ``ast_utils._find_function_entry_name`` gives a callback entry, as in
#: ``"it callback"``. The text before it is the callee's dotted path
#: (``it.each`` for ``it.each([...])``), arguments left out.
_CALLBACK_SUFFIX = " callback"

# What an annotation's text quotes or comments out: a text block, a C#
# verbatim string, a string, a character, then both comment forms. One pattern,
# so a quote inside a comment opens nothing, nor a comment inside a string.
_QUOTED = re.compile(
    r"""("{3,}).*?\1|@"(?:[^"]|"")*"|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|//[^\n]*|/\*.*?\*/""",
    re.DOTALL,
)
# An innermost argument list, of values or of types.
_ARGUMENTS = re.compile(r"\([^()]*\)|<[^<>]*>")
_MARKER_NAME = re.compile(r"(?:^|[,@])\s*@?((?:\w|\.|::)+)")

_JAVA_MODIFIERS = "modifiers"
_JAVA_ANNOTATION_KINDS = ("marker_annotation", "annotation")


@dataclass(frozen=True)
class TestCaseDialect:
    """How one language marks a function as a test case. Data only."""

    #: Name prefixes matched case-INSENSITIVELY, which is what pytest's default
    #: ``python_functions = test*`` does.
    name_prefixes: tuple[str, ...] = ()

    #: Name prefixes matched case-SENSITIVELY, where the character after the
    #: prefix must not be lowercase. This is ``go test``'s own rule for
    #: ``TestXxx``, and it is what separates the test ``TestParse`` from the
    #: helper ``testScanner`` sitting beside it in the same file.
    runner_prefixes: tuple[str, ...] = ()

    #: Lowercase callee names whose callback argument is a case. Matched against
    #: the first dotted segment, so ``it.each(...)`` and ``it.skip`` both count.
    callback_callees: frozenset[str] = frozenset()

    #: Lowercase annotation names, last dotted segment only, so a fully
    #: qualified ``@org.junit.jupiter.api.Test`` matches the same row.
    annotations: frozenset[str] = frozenset()

    #: Endings of annotation names, case kept, for a framework whose users
    #: subclass its marker and keep the word (``[SkippableFact]``, not ``[Artifact]``).
    annotation_endings: tuple[str, ...] = ()

    #: An ending an annotation's name may be written with or without.
    optional_ending: str = ""

    #: Lowercase modifier keywords that mark a case: Apex's legacy
    #: ``static testMethod void t()``, read from the same ``modifiers`` subtree.
    modifiers: frozenset[str] = frozenset()

    #: Exact names a rule above would otherwise claim. Go's ``TestMain`` matches
    #: ``TestXxx`` but is the test binary's entry point, not a case.
    excluded_names: frozenset[str] = frozenset()


_PY = TestCaseDialect(name_prefixes=("test",))

# Go's convention is the test binary's own rule, so it is exact rather than a
# guess. ``Benchmark`` / ``Fuzz`` / ``Example`` are excluded above.
_GO = TestCaseDialect(runner_prefixes=("Test",), excluded_names=frozenset({"TestMain"}))

_JS_TS = TestCaseDialect(callback_callees=frozenset({"it", "test", "specify"}))

# JUnit 5 plus JUnit 4's ``@Test``, which shares the name. ``@Disabled`` is not
# excluded: a disabled test is still a test, and whether it checks anything is
# still worth knowing.
_JAVA = TestCaseDialect(
    annotations=frozenset(
        {"test", "parameterizedtest", "repeatedtest", "testfactory", "testtemplate"}
    )
)

# NUnit's ``[Test]`` / ``[TestCase]`` and MSTest's ``[TestMethod]``; xunit's two
# go by their ending.
_CSHARP = TestCaseDialect(
    annotations=frozenset({"test", "testcase", "testcasesource", "testmethod", "datatestmethod"}),
    annotation_endings=("Fact", "Theory"),
    optional_ending="Attribute",
)

# Apex: ``@IsTest`` on the method or the legacy ``testMethod`` modifier; a
# class-level ``@IsTest`` alone marks no method.
_APEX = TestCaseDialect(annotations=frozenset({"istest"}), modifiers=frozenset({"testmethod"}))

# GoogleTest, Catch2, doctest and Boost.Test cases are macro bodies with no
# function of their own, so the graph files their calls under the test file's
# module, as it does a JS ``it`` callback: the test file is the case to run.
_CPP = TestCaseDialect(
    callback_callees=frozenset(
        {
            "test",
            "test_f",
            "test_p",
            "typed_test",
            "typed_test_p",
            "test_case",
            "test_case_method",
            "test_case_fixture",
            "template_test_case",
            "scenario",
            "boost_auto_test_case",
            "boost_fixture_test_case",
        }
    )
)

#: Keyed by ``LanguageTag``, as the sibling lexicons are.
TEST_CASE_DIALECTS: dict[str, TestCaseDialect] = {
    "apex": _APEX,
    "cpp": _CPP,
    "csharp": _CSHARP,
    "go": _GO,
    "java": _JAVA,
    "javascript": _JS_TS,
    "python": _PY,
    "typescript": _JS_TS,
    "tsx": _JS_TS,
}


def _annotation_names(fn_node: Node) -> set[str]:
    """Lowercase last segments of the annotations on *fn_node*, and its
    lowercase modifier keywords (an Apex ``modifier`` node)."""
    modifiers = next((c for c in fn_node.children if c.type == _JAVA_MODIFIERS), None)
    if modifiers is None:
        return set()
    names: set[str] = set()
    for child in modifiers.children:
        if child.type == "modifier" and child.text is not None:
            names.add(child.text.decode("utf-8", errors="replace").lower())
            continue
        if child.type not in _JAVA_ANNOTATION_KINDS:
            continue
        name = child.child_by_field_name("name")
        if name is None or name.text is None:
            continue
        names.add(name.text.decode("utf-8", errors="replace").rsplit(".", 1)[-1].lower())
    return names


def _matches_runner_prefix(name: str, prefixes: tuple[str, ...]) -> bool:
    """``TestXxx`` but not ``testScanner``: exact case, no lowercase after."""
    for prefix in prefixes:
        if name.startswith(prefix) and not name[len(prefix) : len(prefix) + 1].islower():
            return True
    return False


def _named_case(name: str, dialect: TestCaseDialect) -> bool:
    """The name rules alone: a prefix, either case rule, and not excluded."""
    if name in dialect.excluded_names:
        return False
    if dialect.name_prefixes and name.lower().startswith(dialect.name_prefixes):
        return True
    return _matches_runner_prefix(name, dialect.runner_prefixes)


def test_case_by_name(name: str, language: str | None) -> bool | None:
    """:func:`is_test_case` for a graph symbol, which has a name and no node.

    ``None`` when the language's rule cannot be read off a name: it has no
    row, or its cases are marked by annotations or are anonymous callbacks.
    """
    dialect = TEST_CASE_DIALECTS.get(language or "")
    if dialect is None or dialect.annotations or dialect.callback_callees:
        return None
    return _named_case(name, dialect)


def _marker_names(marker: str) -> Iterator[str]:
    """The annotation names in a stored *marker*: Java's modifiers text
    (``@org.junit.Test(...) public``) or C#'s list (``Theory, InlineData("a")``).
    Arguments, strings and comments are skipped."""
    outside = _QUOTED.sub(" ", marker)
    while (shorter := _ARGUMENTS.sub("", outside)) != outside:
        outside = shorter
    for name in _MARKER_NAME.findall(outside):
        yield re.split(r"\.|::", name)[-1]


def test_case_by_marker(markers: Iterable[str], language: str | None) -> bool:
    """:func:`is_test_case` for a graph symbol of an annotation language, read off
    the annotation texts its node keeps (``decorators``)."""
    dialect = TEST_CASE_DIALECTS.get(language or "")
    if dialect is None or not (dialect.annotations or dialect.annotation_endings):
        return False
    return any(
        name.lower() in dialect.annotations or name.endswith(dialect.annotation_endings)
        for marker in markers
        for written in _marker_names(marker)
        for name in (written.removesuffix(dialect.optional_ending),)
    )


def runs_module_callbacks(language: str | None) -> bool:
    """Whether the language's cases are callbacks (``it(...)``), which the graph
    files under the module, so the test file is the case to run."""
    dialect = TEST_CASE_DIALECTS.get(language or "")
    return dialect is not None and bool(dialect.callback_callees)


def is_case_macro(name: str, language: str | None) -> bool:
    """Whether graph symbol *name* is a case macro the grammar read as a function
    (GoogleTest's ``TEST(Suite, Name) { ... }`` parses as a function ``TEST``).

    Only the macro's own upper-case spelling counts, so a JS helper named
    ``test`` is not one. An overload suffix (``TEST#2(...)``) is ignored.
    """
    dialect = TEST_CASE_DIALECTS.get(language or "")
    base = name.split("#", 1)[0]
    return dialect is not None and base.isupper() and base.lower() in dialect.callback_callees


def is_test_case(fn_node: Node, name: str, language: str) -> bool:
    """True when *fn_node* is a test case the language's runner would collect."""
    dialect = TEST_CASE_DIALECTS.get(language)
    if dialect is None or name in dialect.excluded_names:
        return False
    lowered = name.lower()
    if lowered.endswith(_CALLBACK_SUFFIX):
        if not dialect.callback_callees:
            return False
        callee = lowered[: -len(_CALLBACK_SUFFIX)]
        # The first dotted segment is the framework function in every form of
        # it (``it``, ``it.each``, ``it.skip``).
        return callee.split(".", 1)[0] in dialect.callback_callees
    if _named_case(name, dialect):
        return True
    marks = dialect.annotations | dialect.modifiers
    return bool(marks) and bool(marks & _annotation_names(fn_node))
