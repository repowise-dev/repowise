"""Parse Python manifests: ``pyproject.toml`` (PEP 621) and ``requirements*.txt``.

``pyproject.toml`` covers PEP 621 (``[project] dependencies``,
``[project.optional-dependencies]``) and the older Poetry layout
(``[tool.poetry.dependencies]``, ``[tool.poetry.group.*.dependencies]``).
PEP 735 ``[dependency-groups]`` are read only when a caller asks
(``dependency_groups=True``), as dev dependencies: a group is never installed
with the package, and an ``{include-group = ...}`` entry names no package.
``requirements*.txt`` is parsed line-by-line.

Sibling repowise/internal packages (anything declared as a workspace member
or path dependency) are skipped — they are containers, not external systems.
"""

from __future__ import annotations

import codecs
import re
from pathlib import Path

from repowise.core.config_text import load_toml

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # pragma: no cover — Python <3.11
    import tomli as tomllib  # type: ignore[no-redef]

from ..declared_versions import DeclaredVersion, toml_key_line
from .base import ExternalSystemRecord
from .classifier import classify, display_name_for
from .io_kind import classify_io_kind

filenames: tuple[str, ...] = ("pyproject.toml",)
ecosystem: str = "pypi"

_REQ_LINE = re.compile(
    r"""^
    \s*
    (?P<name>[A-Za-z0-9_][A-Za-z0-9_.\-]*)
    (?:\s*\[[^\]]*\])?
    \s*
    (?P<spec>[^;#]*)
    """,
    re.VERBOSE,
)

# ``git+https://…``, ``https://…/pkg.whl`` or ``vendor/pkg.whl``: a source, not a package name.
_SOURCE_LINE = re.compile(r"[\w.+\-]*:?/")

def _requirement_version(raw: str) -> str | None:
    """The whole specifier in one spelling; None for a bare name or a ``name @ url`` entry."""
    spec = raw.strip()
    # A line-continuation backslash is not part of the version.
    spec = spec.rstrip("\\").rstrip()
    # A pip option after the requirement (``--hash=...``) is not part of the version.
    spec = re.split(r"\s+-{1,2}\S", spec, maxsplit=1)[0]
    spec = re.sub(r"\s+", "", spec)
    if not spec or spec.startswith("@"):
        return None
    return spec


#: Optional-dependency groups that hold development tools, not what the project runs with.
DEV_GROUPS = frozenset({"dev", "test", "tests", "lint", "docs", "typing"})


def requirements_group(filename: str) -> str | None:
    """The group a ``requirements-<group>.txt`` (or ``requirements_<group>.txt``) names, else None."""
    stem = filename.lower().removesuffix(".txt").removeprefix("requirements")
    return stem.lstrip("-_.") or None


def parse(
    manifest_path: Path, repo_root: Path, *, dependency_groups: bool = False
) -> list[ExternalSystemRecord]:
    # ``dependency_groups`` is off for the registry, build units and workspace
    # matching: each would gain dev-only declarations (a unit dep, a contract
    # link, an advisory), a change for those owners to decide. Runtime setup
    # turns it on to see a test tool a group declares.
    name = manifest_path.name
    if name == "pyproject.toml":
        return _parse_pyproject(manifest_path, repo_root, dependency_groups=dependency_groups)
    if name.startswith("requirements") and name.endswith(".txt"):
        parts = re.split(r"[-_.]", requirements_group(name) or "")
        is_dev = "dev" in name.lower() or not DEV_GROUPS.isdisjoint(parts)
        return _parse_requirements(manifest_path, repo_root, is_dev=is_dev)
    return []


def _parse_pyproject(
    manifest_path: Path, repo_root: Path, *, dependency_groups: bool = False
) -> list[ExternalSystemRecord]:
    try:
        data = load_toml(manifest_path.read_text(encoding="utf-8"), manifest_path)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []
    if not isinstance(data, dict):
        return []

    declared_in = manifest_path.relative_to(repo_root).as_posix()
    records: list[ExternalSystemRecord] = []
    seen: set[str] = set()

    project = data.get("project")
    if isinstance(project, dict):
        for entry in project.get("dependencies", []) or []:
            _add_pep508(records, seen, entry, declared_in, is_dev=False)
        opt = project.get("optional-dependencies")
        if isinstance(opt, dict):
            for group, entries in opt.items():
                is_dev = group in DEV_GROUPS
                for entry in entries or []:
                    _add_pep508(records, seen, entry, declared_in, is_dev=is_dev)

    poetry = data.get("tool", {}).get("poetry") if isinstance(data.get("tool"), dict) else None
    if isinstance(poetry, dict):
        for raw_name, spec in (poetry.get("dependencies") or {}).items():
            if raw_name == "python":
                continue
            if _is_path_dep(spec):
                continue
            _add_simple(records, seen, str(raw_name), _spec_version(spec), declared_in, is_dev=False)
        groups = poetry.get("group")
        tables = [
            (group_data.get("dependencies"), group_name in {"dev", "test", "tests", "lint", "docs"})
            for group_name, group_data in (groups.items() if isinstance(groups, dict) else ())
            if isinstance(group_data, dict)
        ]
        # ``dev-dependencies`` is the pre-1.2 spelling of the dev group.
        tables.append((poetry.get("dev-dependencies"), True))
        for deps, is_dev in tables:
            if not isinstance(deps, dict):
                continue
            for raw_name, spec in deps.items():
                if _is_path_dep(spec):
                    continue
                _add_simple(records, seen, str(raw_name), _spec_version(spec), declared_in, is_dev=is_dev)

    if dependency_groups:
        _add_dependency_groups(records, seen, data.get("dependency-groups"), declared_in)
    return records


def _add_dependency_groups(
    records: list[ExternalSystemRecord], seen: set[str], groups: object, declared_in: str
) -> None:
    """PEP 735 groups as dev dependencies, after everything else, so a package the
    project also declares to run keeps that record in any spelling (PEP 503:
    ``my_pkg`` in a group is the project's ``my-pkg``)."""
    if not isinstance(groups, dict):
        return
    declared = {_dist_key(r.name) for r in records}
    for entries in groups.values():
        for entry in entries if isinstance(entries, list) else ():
            match = _REQ_LINE.match(entry) if isinstance(entry, str) else None
            if match is not None and _dist_key(match.group("name")) not in declared:
                declared.add(_dist_key(match.group("name")))
                _add_pep508(records, seen, entry, declared_in, is_dev=True)


def _requirements_text(manifest_path: Path) -> str:
    """The text of a requirements file, ``""`` when it cannot be read."""
    try:
        data = manifest_path.read_bytes()
        # Windows PowerShell 5.1's ``>`` writes UTF-16; pip goes by the BOM too.
        utf16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
        return data.decode("utf-16" if utf16 else "utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return ""


def _parse_requirements(
    manifest_path: Path, repo_root: Path, *, is_dev: bool
) -> list[ExternalSystemRecord]:
    text = _requirements_text(manifest_path)
    declared_in = manifest_path.relative_to(repo_root).as_posix()
    records: list[ExternalSystemRecord] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-") or _SOURCE_LINE.match(line):
            continue
        _add_pep508(records, seen, line, declared_in, is_dev=is_dev)
    return records


_EDITABLE_LINE = re.compile(r"^(?:-e|--editable)[= ]\s*(?P<arg>\S.*)$")
# What may follow the path: extras, an environment marker, a per-line option.
_AFTER_PATH = re.compile(r"\[|;|\s--")


def requirements_path_refs(manifest_path: Path, repo_root: Path) -> list[tuple[str, str]]:
    """``(declared_in, ref)`` for every local path a requirements file installs.

    ``-e ../api``, ``--editable ../api`` and a bare ``../api`` all install a
    sibling from disk, so the workspace pass can link the two repos by that
    path alone. Extras (``../api[dev]``) and environment markers
    (``../api ; python_version >= "3.9"``) are ignored, and options that merely
    name a file or an index (``-r``, ``-c``, ``--index-url``), URL and VCS
    arguments included, install nothing from a local path.
    """
    text = _requirements_text(manifest_path)
    declared_in = manifest_path.relative_to(repo_root).as_posix()
    refs: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match = _EDITABLE_LINE.match(line)
        arg = match.group("arg").strip() if match else line
        # Only a relative path can name a sibling repo; every other argument
        # (a package name, a URL, a VCS spec) reads as a distribution.
        if arg.startswith("."):
            refs.append((declared_in, _AFTER_PATH.split(arg, maxsplit=1)[0].rstrip()))
    return refs


def _add_pep508(
    records: list[ExternalSystemRecord],
    seen: set[str],
    entry: str,
    declared_in: str,
    *,
    is_dev: bool,
) -> None:
    if not isinstance(entry, str):
        return
    match = _REQ_LINE.match(entry)
    if not match:
        return
    name = match.group("name").strip()
    if not name:
        return
    version = _requirement_version(match.group("spec"))
    _add_simple(records, seen, name, version, declared_in, is_dev=is_dev)


def _add_simple(
    records: list[ExternalSystemRecord],
    seen: set[str],
    name: str,
    version: str | None,
    declared_in: str,
    *,
    is_dev: bool,
) -> None:
    key = name.lower()
    if key in seen:
        return
    seen.add(key)
    records.append(
        ExternalSystemRecord(
            name=name,
            ecosystem=ecosystem,
            declared_in=declared_in,
            version=version,
            display_name=display_name_for(name),
            category=classify(name),
            io_kind=classify_io_kind(name),
            is_dev_dep=is_dev,
        )
    )


def _dist_key(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _spec_version(spec: object) -> str | None:
    if isinstance(spec, str):
        s = spec.strip()
        return s or None
    if isinstance(spec, dict):
        v = spec.get("version")
        if isinstance(v, str):
            return v.strip() or None
    return None


def _is_path_dep(spec: object) -> bool:
    return isinstance(spec, dict) and ("path" in spec or "git" in spec)


def declared_requires_python(manifest_path: Path, repo_root: Path) -> DeclaredVersion | None:
    """The ``python`` runtime a ``pyproject.toml`` declares, as written, or None.

    ``[project] requires-python``, else Poetry's ``python`` dependency
    (a string, or a table's ``version``). Ceiling: ``setup.cfg``
    ``python_requires`` and ``setup.py`` are not read.
    """
    try:
        text = manifest_path.read_text(encoding="utf-8")
        data = load_toml(text, manifest_path)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    file = manifest_path.relative_to(repo_root).as_posix()
    project = data.get("project")
    if isinstance(project, dict) and isinstance(project.get("requires-python"), str):
        version = project["requires-python"].strip()
        if version:
            return DeclaredVersion("python", version, file, toml_key_line(text, "project", "requires-python"))
    tool = data.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    deps = poetry.get("dependencies") if isinstance(poetry, dict) else None
    version = _spec_version(deps.get("python")) if isinstance(deps, dict) else None
    if version:
        return DeclaredVersion("python", version, file, toml_key_line(text, "tool.poetry.dependencies", "python"))
    return None
