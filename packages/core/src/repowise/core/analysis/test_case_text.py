"""Whether a file's text holds a test case, for test files their name does not give away.

Many runners collect by directory or by what a file declares, not by its name:
``test/app.js`` (mocha), ``__tests__/base.js`` (Jest), ``tests/build.rs``
(Cargo), ``FooTester.cs`` (``[Fact]``). The path says such a file is test
material; only its text says whether it is a test or a helper.

The names of cases are the health walk's own (:data:`TEST_CASE_DIALECTS`)
where a language has a row there. A language whose runner goes by the file
name alone (Go, Ruby, PHP, Perl) has no entry, so its files keep the name rule.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import PurePosixPath

from ..code_origin import UNMAINTAINED_ORIGINS, path_origin
from ..js_test_roots import JsTestRoots
from ..pytest_roots import PytestRoots
from ..test_paths import is_test_path
from ..test_runners import JS_SUFFIXES, PYTHON_SUFFIXES
from .health.complexity.test_case import TEST_CASE_DIALECTS


def _any_of(words) -> str:
    return "|".join(sorted(map(re.escape, words), key=len, reverse=True))


_PY_NAMES = _any_of(TEST_CASE_DIALECTS["python"].name_prefixes)
_JS_NAMES = _any_of(TEST_CASE_DIALECTS["javascript"].callback_callees)
_JVM_NAMES = _any_of(TEST_CASE_DIALECTS["java"].annotations)
_CPP_NAMES = _any_of(c.upper() for c in TEST_CASE_DIALECTS["cpp"].callback_callees)

# Every pattern names its case word; :func:`holds_test_case` asks whether that
# word is code. Runs are bounded or stay on one line, so a scan is linear.
_START = r"(?:^[ \t]*|[;{}>)][ \t]*)"
# A top-level function, or a method below a class about tests: a model's own
# ``test_x`` is no case. Any other line at the margin ends the class before it.
_PYTHON = re.compile(
    rf"^(?:(?:async[ \t]+)?def[ \t]+(?P<case>(?:{_PY_NAMES})(?![a-z]))"
    r"|class\b(?P<tests>[^:]{0,400}?Tests?(?![a-z]))?"
    rf"|[ \t]+(?:async[ \t]+)?def[ \t]+(?P<method>(?:{_PY_NAMES})(?![a-z]))"
    r"|(?P<other>[^\s#)\]}]))",
    re.M,
)
# A title tells a case from a helper's own ``test(value)``; ``it`` needs none.
# ESLint's ``ruleTester.run('name', ...)`` declares the cases itself.
_JS = re.compile(
    rf"{_START}(?:QUnit\.|Deno\.)?(?P<case>{_JS_NAMES})(?:\.\w+)*[ \t]*(?:\(\s{{0,80}}['\"`]|\.each[ \t]*[(<`]|`)"
    rf"|{_START}(?P<bare>it)[ \t]*\([ \t]*[\w.$]+[ \t]*,"
    r"|\b(?P<rules>\w{0,40}[rR]uleTester)(?:\([^)\n]{0,200}\))?\.run\(\s{0,80}['\"`]",
    re.M,
)
# Not on an ``@interface``: that declares an annotation, not a case.
_JVM = re.compile(
    rf"{_START}(?:@\w{{1,80}}(?:\([^)\n]{{0,200}}\))?[ \t]+){{0,8}}@(?:\w{{1,40}}\.){{0,6}}(?P<case>(?i:{_JVM_NAMES}))\b"
    r"(?![^;{]{0,200}@interface\b)",
    re.M,
)
_CPP = re.compile(rf"{_START}(?P<case>{_CPP_NAMES})\s{{0,40}}\(", re.M)
# ``[SkippableFact]`` and its kind subclass xunit's attributes and keep the word.
_DOTNET = re.compile(
    rf"{_START}\[<?(?:[^\]\n]{{0,200}},)?[ \t]*(?:\w+\.)*"
    r"(?P<case>\w*Fact|\w*Theory|Test|TestCase|TestCaseSource|TestMethod|DataTestMethod)(?:Attribute)?\b",
    re.M,
)
_RUST = re.compile(
    rf"(?:{_START}|\][ \t]*)#[ \t]*\[[ \t]*(?:\w+::)*(?P<case>\w*_test|test|rstest|test_case)\b",
    re.M,
)

_CASES: dict[str, re.Pattern[str]] = {
    **dict.fromkeys(PYTHON_SUFFIXES, _PYTHON),
    **dict.fromkeys(JS_SUFFIXES, _JS),
    **dict.fromkeys((".java", ".kt"), _JVM),
    **dict.fromkeys((".cc", ".cpp"), _CPP),
    **dict.fromkeys((".cs", ".fs"), _DOTNET),
    ".rs": _RUST,
}


def content_decides(path: str, roots: PytestRoots | None = None) -> bool:
    """Whether *path* sits in a test tree and only its text can say it holds a test.

    Scaffolding (``tests/helpers/``, ``conftest.py``) never does, nor does a
    vendored or generated file. Under a pytest
    config (*roots*) a Python file must also have a name pytest collects;
    another runner (``unittest``) may take any name.
    """
    pure = PurePosixPath(path)
    if pure.suffix.lower() not in _CASES or pure.name == "__init__.py" or not is_test_path(path):
        return False
    if path_origin(path) in UNMAINTAINED_ORIGINS:
        return False
    if roots is None or pure.suffix.lower() not in PYTHON_SUFFIXES:
        return True
    collected = roots.collects(path)
    return collected is None or (collected and roots.may_collect_name(path))


_IN_SOURCE = re.compile(r"import\.meta\W*vitest")


def collected_by_config(
    path: str, roots: JsTestRoots, read: Callable[[str], str | None]
) -> bool:
    """Whether a Vitest or Jest config collects *path* and its text declares a case.

    Production code with its tests inside it (``import.meta.vitest``) stays
    production code. *read* is asked only for a file a config collects.
    """
    if (
        PurePosixPath(path).suffix.lower() not in JS_SUFFIXES
        or roots.collects(path) is not True
        or path_origin(path) in UNMAINTAINED_ORIGINS
    ):
        return False
    text = read(path) or ""
    return not _IN_SOURCE.search(text) and holds_test_case(path, text)


def holds_test_case(path: str, text: str, roots: PytestRoots | None = None) -> bool:
    """Whether *text* declares a case a runner of *path*'s language runs.

    A case written in a comment or a string (a template, a test's own input)
    is not one, unless an odd quote before it hides that. Where *roots* names no
    pytest config, a bare ``def test_client()`` in a file no default collects is
    a helper: only a test class counts, which ``unittest`` runs from any file.
    """
    pattern = _CASES.get(PurePosixPath(path).suffix.lower())
    if pattern is None:
        return False
    python = pattern is _PYTHON
    functions = roots is None or roots.collects(path) is not None
    found = list(
        _python_cases(text, functions=functions) if python else _named_cases(pattern, text)
    )
    if not found:
        return False
    if any(_plainly_code(text, at) for at in found[:_LOOK_AT]):
        return True
    from .security_scan import mask_comments_and_strings, mask_dialect

    code = mask_comments_and_strings(text, hash_comments=python, **mask_dialect(path))
    return any(not code[at].isspace() for at in found)


def _named_cases(pattern: re.Pattern[str], text: str) -> Iterator[int]:
    """Where each case word of *text* starts."""
    for m in pattern.finditer(text):
        yield m.start(m.lastgroup)


def _python_cases(text: str, *, functions: bool) -> Iterator[int]:
    in_tests = False
    for m in _PYTHON.finditer(text):
        if m["method"]:
            if in_tests:
                yield m.start("method")
            continue
        if m["case"] and functions:
            yield m.start("case")
        # ``unittest`` runs a class for its base, pytest one for its name.
        line = text[m.start() : m.start() + 400].partition(":")[0]
        in_tests = m["tests"] is not None and (functions or "(" in line)


#: Cases looked at before the comments and strings of the whole file are blanked.
_LOOK_AT = 5


def _plainly_code(text: str, at: int) -> bool:
    """Whether nothing before *at* could make it part of a comment or a string.

    A doubt only costs time: the caller then blanks them in the whole file.
    """
    line = text[text.rfind("\n", 0, at) + 1 : at]
    return (
        "//" not in line
        and "'" not in line
        and text.rfind("/*", 0, at) <= text.rfind("*/", 0, at)
        and all(text.count(quote, 0, at) % 2 == 0 for quote in ('"', "`", "'''"))
    )
