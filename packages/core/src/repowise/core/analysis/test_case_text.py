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
from pathlib import PurePosixPath

from ..pytest_roots import PytestRoots
from ..test_paths import is_test_path
from ..test_runners import JS_SUFFIXES, PYTHON_SUFFIXES
from .health.complexity.test_case import TEST_CASE_DIALECTS


def _any_of(words) -> str:
    return "|".join(sorted(map(re.escape, words), key=len, reverse=True))


_LINE = r"^[ \t]*"
_PY_NAMES = _any_of(TEST_CASE_DIALECTS["python"].name_prefixes)
_JS_NAMES = _any_of(TEST_CASE_DIALECTS["javascript"].callback_callees)
_JVM_NAMES = _any_of(TEST_CASE_DIALECTS["java"].annotations)
_CPP_NAMES = _any_of(c.upper() for c in TEST_CASE_DIALECTS["cpp"].callback_callees)

_PYTHON = re.compile(rf"{_LINE}(?:async[ \t]+)?def[ \t]+(?:{_PY_NAMES})", re.M)
# A title in quotes tells a case from a helper's own ``test(value)``. Ceiling:
# a case whose title is a variable, with no other case beside it, is not seen.
_JS = re.compile(rf"(?:^|[;{{}}>])\s*(?:{_JS_NAMES})(?:\.\w+)*\s*(?:\(\s*['\"`]|\.each\b|`)", re.M)
# Not on an ``@interface``: that declares an annotation, not a case.
_JVM = re.compile(
    rf"{_LINE}(?:@\w+(?:\([^)\n]*\))?[ \t]+)*@(?i:{_JVM_NAMES})\b(?![^;{{]*@interface\b)", re.M
)
_CPP = re.compile(rf"{_LINE}(?:{_CPP_NAMES})\s*\(", re.M)
# ``[SkippableFact]`` and its kind subclass xunit's attributes and keep the word.
_DOTNET = re.compile(
    rf"{_LINE}\[<?\s*(?:\w+\.)*(?:\w*Fact|\w*Theory|Test|TestCase|TestCaseSource"
    r"|TestMethod|DataTestMethod)\b",
    re.M,
)
_RUST = re.compile(rf"{_LINE}#\s*\[\s*(?:\w+::)*(?:test|rstest|test_case)\b", re.M)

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

    Scaffolding (``tests/helpers/``, ``conftest.py``) never does. Under a pytest
    config (*roots*) a Python file must also have a name pytest collects;
    another runner (``unittest``) may take any name.
    """
    pure = PurePosixPath(path)
    if pure.suffix.lower() not in _CASES or pure.name == "__init__.py" or not is_test_path(path):
        return False
    if roots is None or pure.suffix.lower() not in PYTHON_SUFFIXES:
        return True
    collected = roots.collects(path)
    return collected is None or (collected and roots.may_collect_name(path))


def holds_test_case(path: str, text: str) -> bool:
    """Whether *text*, comments aside, declares a case a runner of *path*'s language runs."""
    cases = _CASES.get(PurePosixPath(path).suffix.lower())
    if cases is None or cases.search(text) is None:
        return False
    # Imported here: the fixture readers import this package's selection.
    from .fixture_readers import code_text

    return cases.search(code_text(path, text)) is not None
