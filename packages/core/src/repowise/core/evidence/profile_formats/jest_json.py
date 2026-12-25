"""Jest ``--json`` and Vitest ``json`` reporter output: test timings, not a profile.

Both write ``testResults[]``, one per test file, each with the file's absolute
``name`` and its ``assertionResults[]`` (``ancestorTitles``, ``title``,
``status``, ``duration`` in milliseconds). Each result becomes one
``test_timing`` entry under ``path::describe > title``, the id Vitest's JUnit
reporter gives. A test that did not run (``pending``, ``todo``, Vitest's
``skipped``) is stored as skipped with no duration, never 0.

The report names a test by its titles, and a title is not a function: an
``it()`` callback has no name, so a title that matches a helper in the same
file would be a wrong link. No entry is linked to a function; each keeps its
timing and file and is counted as unlinked.

A file outside the checkout keeps its timings with no path. The first test
that ran in each file is marked ``first_in_class``: the file's ``beforeAll``
and shared setup may run inside it.

The file carries no commit; ``evidence add`` needs ``--commit``. Failure
messages are never read.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from repowise.core.interchange import posix_path, repo_relative_path

from ..format_v1 import EVIDENCE_FORMAT, EvidenceFormatError

_OUTCOMES = {
    "passed": "passed",
    "failed": "failed",
    "pending": "skipped",
    "skipped": "skipped",
    "todo": "skipped",
    "disabled": "skipped",
}
#: Both reporters open the document with their suite and test totals.
_TOTALS = re.compile(rb'"num(?:Total|Failed)TestSuites"\s*:')
#: Marks a title chain in ``function``. No symbol name starts with it, so the
#: join can never land on one.
_TITLE_MARK = "> "


def sniff(head: bytes) -> bool:
    text = head.lstrip(b"\xef\xbb\xbf").lstrip()
    return text.startswith(b"{") and _TOTALS.search(text) is not None


def to_v1(data: bytes, root: Path | None = None) -> dict[str, Any]:
    """The whole report as a v1 ``test_timing`` document."""
    tests: list[dict[str, Any]] = []
    for suite in _suites(data):
        path, outside = _test_file(suite.get("name"), root)
        first = True
        for case in suite.get("assertionResults") or []:
            entry = _entry(case, path, outside)
            if entry is None:
                continue
            ran = entry["outcome"] != "skipped"
            entry["first_in_class"] = ran and first
            first = first and not ran
            tests.append(entry)
    if not tests:
        raise EvidenceFormatError(
            "the file holds no Jest or Vitest test results",
            "write it with jest --json --outputFile or vitest run --reporter=json; "
            "a file that failed to load runs no test",
        )
    return {
        "format": EVIDENCE_FORMAT,
        "kind": "test_timing",
        "tool": {"name": "jest-json"},
        "tests": tests,
    }


def _suites(data: bytes) -> list[dict[str, Any]]:
    try:
        report = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise EvidenceFormatError(
            "the file is not valid UTF-8 JSON",
            "write it with --outputFile, after the test run finished",
        ) from None
    suites = report.get("testResults") if isinstance(report, dict) else None
    if not isinstance(suites, list):
        raise EvidenceFormatError(
            "the file has no testResults list",
            "write it with jest --json --outputFile or vitest run --reporter=json",
        )
    return [suite for suite in suites if isinstance(suite, dict)]


def _test_file(name: Any, root: Path | None) -> tuple[str | None, bool]:
    """The repo-relative file for a suite, and whether it is outside the checkout."""
    if not isinstance(name, str) or not name.strip():
        return None, False
    named = posix_path(name.strip())
    # A drive letter's case differs between shells; the rest of a path does not.
    windows = named[1:2] == ":"
    if root is not None:
        for base in (root, root.resolve()):
            prefix = posix_path(str(base)).rstrip("/") + "/"
            head = named[: len(prefix)]
            if head == prefix or (windows and head.lower() == prefix.lower()):
                named = named[len(prefix) :]
                break
    path, _ = repo_relative_path(named)
    return path, path is None


def _entry(case: Any, path: str | None, outside: bool) -> dict[str, Any] | None:
    if not isinstance(case, dict):
        return None
    title = case.get("title")
    outcome = _OUTCOMES.get(str(case.get("status")))
    if outcome is None or not isinstance(title, str) or not title.strip():
        return None
    ancestors = case.get("ancestorTitles")
    parents = (
        [a for a in ancestors if isinstance(a, str) and a] if isinstance(ancestors, list) else []
    )
    chain = " > ".join([*parents, title])
    entry: dict[str, Any] = {
        "duration_s": None if outcome == "skipped" else _seconds(case.get("duration")),
        "outcome": outcome,
        "id": chain if path is None else f"{path}::{chain}",
    }
    if path is not None and not outside:
        entry.update(path=path, function=_TITLE_MARK + chain, exact=True)
    return entry


def _seconds(milliseconds: Any) -> float | None:
    if isinstance(milliseconds, bool) or not isinstance(milliseconds, (int, float)):
        return None
    return milliseconds / 1000 if math.isfinite(milliseconds) and milliseconds >= 0 else None


__all__ = ["sniff", "to_v1"]
