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
from itertools import islice
from pathlib import PurePosixPath

from ..pytest_roots import PytestRoots
from ..test_paths import is_test_path
from ..test_runners import JS_SUFFIXES, PYTHON_SUFFIXES
from .health.complexity.test_case import TEST_CASE_DIALECTS


def _any_of(words) -> str:
    return "|".join(sorted(map(re.escape, words), key=len, reverse=True))


_LINE = r"^[ \t]*"
#: Matches looked at before the comments of the whole file are stripped.
_LOOK_AT = 5
_PY_NAMES = _any_of(TEST_CASE_DIALECTS["python"].name_prefixes)
_JS_NAMES = _any_of(TEST_CASE_DIALECTS["javascript"].callback_callees)
_JVM_NAMES = _any_of(TEST_CASE_DIALECTS["java"].annotations)
_CPP_NAMES = _any_of(c.upper() for c in TEST_CASE_DIALECTS["cpp"].callback_callees)

_PY_CASE = rf"(?:async[ \t]+)?def[ \t]+(?:{_PY_NAMES})"
# A method counts below a class about tests, so a model's own ``test_x`` does not.
_PYTHON = re.compile(rf"^{_PY_CASE}|^class\b[^\n]*Test[^\n]*(?=(?s:.*?)^[ \t]+{_PY_CASE})", re.M)
# A title in quotes tells a case from a helper's own ``test(value)``. Ceiling:
# a case whose title is a variable, with no other case beside it, is not seen.
# ESLint's ``RuleTester`` declares the cases itself.
_JS = re.compile(
    rf"(?:^|[;{{}}>])\s*(?:{_JS_NAMES})(?:\.\w+)*\s*(?:\(\s*['\"`]|\.each\b|`)"
    r"|\bnew\s+(?:\w+\.)*RuleTester\(",
    re.M,
)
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
    if cases is None:
        return False
    found = [m.start() for m in islice(cases.finditer(text), _LOOK_AT)]
    if any(_plainly_code(text, at) for at in found):
        return True
    if not found:
        return False
    from .security_scan import mask_comments_and_strings, mask_dialect

    # Only Python's pattern reads no string, so only its strings can go too.
    python = path.lower().endswith(PYTHON_SUFFIXES)
    code = mask_comments_and_strings(
        text, strings=python, hash_comments=python, **mask_dialect(path)
    )
    return cases.search(code) is not None


def _plainly_code(text: str, at: int) -> bool:
    """Whether nothing before *at* could make it a comment or a quoted text.

    A doubt only costs time: the caller then strips the whole file's comments.
    """
    line = text[text.rfind("\n", 0, at) + 1 : at]
    return (
        "//" not in line
        and text.rfind("/*", 0, at) <= text.rfind("*/", 0, at)
        and text.count('"""', 0, at) % 2 == 0
        and text.count("'''", 0, at) % 2 == 0
    )
