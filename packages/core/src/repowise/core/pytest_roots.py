"""Where a bare ``pytest`` run collects tests from, read from its config files.

A Python module named like a test (``core/test_paths.py``, ``cli/approvals_test.py``)
is production code when pytest's own configuration keeps it out of collection:
``testpaths`` names the directories a bare run searches, and ``python_files`` the
file names it collects. :mod:`.test_paths` asks :meth:`PytestRoots.collects`
before trusting a test-shaped Python name outside any test directory.

Pure: callers hand in config text (or the already-parsed ``pyproject.toml``
table), so ingestion reads each config once in the walk it already makes and a
server can call this with data it holds.

Each config governs its own directory, nearest first, the way running ``pytest``
inside a package picks up that package's config. Within one directory pytest's
precedence applies: ``pytest.toml`` and ``.pytest.toml`` (even with no
``[pytest]`` table), ``pytest.ini`` and ``.pytest.ini`` (even with no section),
then ``pyproject.toml``, ``tox.ini``, ``setup.cfg``. A nested config's ``testpaths``
are read against its own directory and against the repository root, because a
CI job may pass it with ``-c`` from the root (``pytest -c skills/pyproject.toml
skills``), and a file any config above it collects (by ``testpaths`` and
``python_files``) counts as collected, so a doubt keeps a test a test.

The rule follows a bare ``pytest`` run. A file a CI job only names explicitly on
the command line, outside every ``testpaths``, is not seen as a test; list such
files in ``tests.always_run``. Ceiling: ``python_files`` patterns are matched
against the file name only, and a pattern with a directory part is skipped
rather than allowed to exclude a file; none seen so far.
"""

from __future__ import annotations

import configparser
import shlex
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Any

from repowise.core.config_text import load_toml

# The files pytest reads options from, in its own precedence order, with the
# section that holds them (``None``: the ``[tool.pytest.ini_options]`` table, or
# pytest 9's native ``[tool.pytest]``).
PYTEST_CONFIG_SECTIONS: tuple[tuple[str, str | None], ...] = (
    ("pytest.toml", "pytest"),
    (".pytest.toml", "pytest"),
    ("pytest.ini", "pytest"),
    (".pytest.ini", "pytest"),
    ("pyproject.toml", None),
    ("tox.ini", "pytest"),
    ("setup.cfg", "tool:pytest"),
)
PYTEST_CONFIG_NAMES: frozenset[str] = frozenset(name for name, _ in PYTEST_CONFIG_SECTIONS)
_PRECEDENCE = {name: rank for rank, (name, _) in enumerate(PYTEST_CONFIG_SECTIONS)}
# pytest's own ``python_files`` default.
DEFAULT_PYTHON_FILES: tuple[str, ...] = ("test_*.py", "*_test.py")
# pytest's own ``python_functions`` default: a name prefix, so ``testFoo`` counts.
DEFAULT_PYTHON_FUNCTIONS: tuple[str, ...] = ("test",)


class PytestConfigUnreadableError(ValueError):
    """A pytest config file that does not parse."""


@dataclass(frozen=True, slots=True)
class _Collection:
    testpaths: tuple[str, ...]
    python_files: tuple[str, ...]
    # Options that request fixtures or pick test functions without a name in
    # the test's own source: ``usefixtures`` and a non-default ``python_functions``.
    hidden_requests: bool = False


@dataclass(frozen=True, slots=True)
class PytestRoots:
    """``testpaths`` and ``python_files`` for each directory holding a pytest config."""

    by_dir: Mapping[str, _Collection] = field(default_factory=dict)
    # Directories holding a pytest config that did not parse: what it collects is unknown.
    unreadable: frozenset[str] = frozenset()

    def may_collect_name(self, path: str) -> bool:
        """Whether *path*'s file name matches ``python_files`` of a config at or above it.

        pytest's default applies where no config sets it. True under a config
        that did not parse, and for a pattern with a directory part, so a doubt
        keeps the file collectable.
        """
        p = PurePosixPath(path)
        dirs = ["" if str(parent) == "." else str(parent) for parent in p.parents]
        if any(d in self.unreadable for d in dirs):
            return True
        governing = [rules for d in dirs if (rules := self.by_dir.get(d)) is not None]
        patterns = {pat for r in governing for pat in r.python_files or DEFAULT_PYTHON_FILES}
        return any(
            "/" in pat or fnmatchcase(p.name, pat) for pat in patterns or DEFAULT_PYTHON_FILES
        )

    def hidden_request_dirs(self) -> list[str]:
        """Directories whose config requests fixtures or collects functions outside the source.

        ``usefixtures`` names fixtures for every test, and ``python_functions``
        collects functions not named ``test*``; a config that did not parse may
        do either.
        """
        return sorted({d for d, r in self.by_dir.items() if r.hidden_requests} | self.unreadable)

    def collects(self, path: str) -> bool | None:
        """Whether a bare ``pytest`` run collects *path*; ``None`` when no config governs it.

        Collected when any config at or above it collects it (see the module
        docstring), so only a unanimous "no" demotes a test.
        """
        p = PurePosixPath(path)
        verdicts = [
            _collected(p, p.relative_to(parent), rules)
            for parent in p.parents
            if (rules := self.by_dir.get("" if str(parent) == "." else str(parent))) is not None
        ]
        return any(verdicts) if verdicts else None


def _collected(path: PurePosixPath, rel: PurePosixPath, rules: _Collection) -> bool:
    # A pattern with a directory part is skipped (see the module ceiling).
    patterns = [pat for pat in rules.python_files if "/" not in pat]
    if patterns and not any(fnmatchcase(path.name, pat) for pat in patterns):
        return False
    if not rules.testpaths or "." in rules.testpaths:
        return True
    candidates = {str(c) for p in (rel, path) for c in (p, *p.parents) if str(c) != "."}
    return any(fnmatchcase(c, root) for root in rules.testpaths for c in candidates)


def pytest_options(
    name: str, text: str = "", *, toml: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """The pytest options of one config file, or ``None`` when it configures no pytest.

    *toml* is ``pyproject.toml`` already parsed, so a caller that read it for
    another table does not parse it twice. A file that does not parse yields
    ``None``, as it would leave pytest to its defaults here; a caller that must
    tell the two apart uses :func:`parse_pytest_options`.
    """
    try:
        return parse_pytest_options(name, text, toml=toml)
    except PytestConfigUnreadableError:
        return None


def parse_pytest_options(
    name: str, text: str = "", *, toml: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """:func:`pytest_options`, raising :class:`PytestConfigUnreadableError` on a file that does not parse."""
    section = dict(PYTEST_CONFIG_SECTIONS).get(name, "")
    if section == "":
        return None
    try:
        if name.endswith(".toml"):
            return _toml_options(toml if toml is not None else load_toml(text, name), section)
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(text)
    except (tomllib.TOMLDecodeError, configparser.Error, AttributeError) as exc:
        raise PytestConfigUnreadableError(f"{name}: {exc}") from exc
    if not parser.has_section(section):
        return {} if name in ("pytest.ini", ".pytest.ini") else None
    return dict(parser.items(section))


def _toml_options(data: Mapping[str, Any], section: str | None) -> dict[str, Any] | None:
    if section is not None:
        # pytest.toml and .pytest.toml win even with no [pytest] table.
        block = data.get(section)
        return block if isinstance(block, dict) else {}
    table = data.get("tool", {}).get("pytest", {})
    block = table.get("ini_options")
    if not block and (native := {k: v for k, v in table.items() if k != "ini_options"}):
        # pytest 9's native table: [tool.pytest] testpaths = [...]
        block = native
    return block if isinstance(block, dict) else None


def pytest_roots(
    configs: Iterable[tuple[str, Mapping[str, Any]]], unreadable: Iterable[str] = ()
) -> PytestRoots:
    """Build from ``(config path, options)`` pairs (:func:`pytest_options`).

    The highest-precedence config in each directory wins. *unreadable* are the
    paths of pytest configs that did not parse.
    """
    chosen: dict[str, tuple[int, Mapping[str, Any]]] = {}
    for path, options in configs:
        p = PurePosixPath(path)
        key = "" if str(p.parent) == "." else str(p.parent)
        rank = _PRECEDENCE.get(p.name, len(_PRECEDENCE))
        if key not in chosen or rank < chosen[key][0]:
            chosen[key] = (rank, options)
    return PytestRoots(
        {
            key: _Collection(
                tuple(v.strip("/").removeprefix("./") or "." for v in _words(o.get("testpaths"))),
                _words(o.get("python_files")),
                bool(_words(o.get("usefixtures")))
                or _words(o.get("python_functions")) not in ((), DEFAULT_PYTHON_FUNCTIONS),
            )
            for key, (_, o) in chosen.items()
        },
        frozenset(_dir_key(PurePosixPath(u)) for u in unreadable),
    )


def _dir_key(path: PurePosixPath) -> str:
    return "" if str(path.parent) == "." else str(path.parent)


def read_pytest_roots(texts: Iterable[tuple[str, str]]) -> PytestRoots:
    """:func:`pytest_roots` from ``(config path, text)`` pairs."""
    return pytest_roots(
        (path, options)
        for path, text in texts
        if (options := pytest_options(PurePosixPath(path).name, text)) is not None
    )


def _words(value: Any) -> tuple[str, ...]:
    """An ini value is split like a shell line; a TOML one is a list (or a string)."""
    if not value:
        return ()
    if isinstance(value, str):
        try:
            items = shlex.split(value)
        except ValueError:
            items = value.split()
    else:
        items = value if isinstance(value, list | tuple) else ()
    return tuple(str(v) for v in items if str(v).strip())
