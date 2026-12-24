"""Which names of a file its package lets a consumer import.

A declaration can be public in its own file and still have no public path: a
name in ``pkg/_client.py`` no public module imports, an ``export`` in
``src/utils/env.ts`` that ``src/index.ts`` never re-exports. Removing it breaks
nobody outside. This follows the imports that publish a name, from where a
consumer may import (Python: any public module, JavaScript and TypeScript: the
entry files of ``package.json``) to the file that declares it.

Every doubt errs towards published. Read at one commit, from git.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import PurePosixPath
from types import SimpleNamespace
from typing import Any

#: Files read for their imports; past it every name reads as published.
MAX_IMPORTERS = 3000

#: Every name of a file.
ALL = "*"

#: The name here of something handed on in a way not read: any name may be it.
ANY = ""

#: ``(file imported from, the name there, the name here)``; :data:`ALL` for a
#: star import, or for the module object itself.
Edge = tuple[str, str, str]

#: ``{path: the names published from it}``; ``None`` is every name.
Published = dict[str, frozenset[str] | None]


def _follow(
    starts: Iterable[Edge],
    edges_of: Callable[[str], Iterable[Edge]],
    listed: Callable[[str], Iterable[str] | None] = lambda _file: None,
) -> dict[str, set[str] | None]:
    """Every name *starts* publish, through the files that pass names on.
    *listed* is what a star import of a file takes, when the file says."""
    out: dict[str, set[str] | None] = {}
    todo = list(starts)
    while todo:
        file, name, _here = todo.pop()
        if name == ALL and (names := listed(file)) is not None:
            todo += [(file, n, n) for n in names]
            continue
        had = out.get(file, set())
        if had is None or name in had:
            continue
        out[file] = None if name == ALL else had | {name}
        for target, there, here in edges_of(file):
            if name == ALL or here in (name, ANY):
                todo.append((target, there, here))
            elif here == ALL:
                todo.append((target, name, name))
    return out


def _frozen(names: set[str] | None) -> frozenset[str] | None:
    return None if names is None else frozenset(names)


# -- Python ---------------------------------------------------------------------------

#: ``from <module> import a, b as c`` or the parenthesised form, at any indent
#: (a guarded or ``TYPE_CHECKING`` import publishes a name too).
_FROM_IMPORT = re.compile(
    r"^[ \t]*from[ \t]+(?P<module>[.\w]+)[ \t]+import[ \t]*"
    r"(?:\((?P<many>[^)]*)\)|(?P<one>(?:\\\n|[^\n])*))",
    re.MULTILINE,
)
_DUNDER_ALL = re.compile(r"^__all__[^=\n]*=\s*[\[(](?P<names>[^\])]*)[\])]", re.MULTILINE)
_DUNDER_ALL_GROWS = re.compile(r"^__all__\s*(?:\+=|\.)", re.MULTILINE)
_QUOTED = re.compile(r"""["'](\w+)["']""")
#: Lines that may import from a private or a relative module, for ``git grep -E``.
_PRIVATE_IMPORT_LINE = (
    r"^[[:space:]]*from[[:space:]](.*[^A-Za-z0-9])?_[A-Za-z0-9].*import"
    r"|^[[:space:]]*from[[:space:]]+[.]"
)


def _module_parts(path: str) -> tuple[str, ...]:
    """``pkg/_a/b.py`` as ``("pkg", "_a", "b")``; a package's ``__init__`` is the package."""
    parts = PurePosixPath(path).with_suffix("").parts
    return parts[:-1] if parts[-1:] == ("__init__",) else parts


def is_private_python(path: str) -> bool:
    """Whether a Python module's own name, or a package around it, starts with one ``_``."""
    return path.endswith(".py") and any(
        p.startswith("_") and not p.startswith("__") for p in _module_parts(path)
    )


def python_published(sources: Mapping[str, str], private: Iterable[str]) -> Published:
    """The names of the *private* modules a public one imports, read from
    *sources* (``{path: text}`` of the importing files and the modules).

    A star import takes the module's plain ``__all__`` when it has one. A
    module is matched by the end of its path, so two of one name both count.
    """
    private = list(private)
    targets: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for path in {*private, *(p for p in sources if is_private_python(p))}:
        parts = _module_parts(path)
        for i in range(len(parts)):
            targets[parts[i:]].add(path)
    edges = {path: list(_from_imports(path, text, targets)) for path, text in sources.items()}
    listed = {path: _dunder_all(text) for path, text in sources.items()}
    starts = [e for path, found in edges.items() if not is_private_python(path) for e in found]
    out = _follow(starts, lambda f: edges.get(f, ()), listed.get)
    return {p: _frozen(out.get(p, set())) for p in private}


def _dunder_all(text: str) -> list[str] | None:
    """The names ``__all__`` lists; ``None`` without one, or when code adds to it."""
    m = _DUNDER_ALL.search(text)
    return None if m is None or _DUNDER_ALL_GROWS.search(text) else _QUOTED.findall(m["names"])


def _from_imports(
    importer: str, text: str, targets: Mapping[tuple[str, ...], set[str]]
) -> Iterable[Edge]:
    for m in _FROM_IMPORT.finditer(text):
        module = tuple(p for p in m["module"].split(".") if p)
        names = re.sub(r"#[^\n]*|\\\n", "", m["many"] if m["many"] is not None else m["one"])
        for item in names.split(","):
            words = item.split()
            if not words:
                continue
            name, here = words[0], words[-1]
            for file in targets.get(module, ()) if module else ():
                if file != importer:
                    yield file, name, here
            # ``from ._internal import models``: the module itself, so all of it.
            for file in targets.get((*module, name), ()):
                yield file, ALL, here


def read_python_published(source: Any, sha: str, private: Sequence[str]) -> Published:
    """:func:`python_published` of the *private* modules at commit *sha*; empty
    when git cannot answer or too many files import privately. Blocking."""
    from repowise.core.analysis.git_cli import run_git
    from repowise.core.code_origin import origins_of

    args = ["grep", "-l", "-z", "-E", _PRIVATE_IMPORT_LINE, sha, "--", "*.py"]
    proc = run_git(["-C", source.repo_path, *args])
    if proc.returncode not in (0, 1):  # 1: no file matches
        return {}
    importers = [p.split(":", 1)[1] for p in proc.stdout.split("\0") if ":" in p]
    # A test or an example that reaches into a private module publishes nothing.
    origins = origins_of(importers, {})
    importers = [p for p in importers if origins[p] == "production"]
    if len(importers) > MAX_IMPORTERS:
        return {}
    raw = source.read(sha, sorted({*importers, *private}))
    return python_published({p: b.decode("utf-8", "replace") for p, b in raw.items()}, private)


# -- JavaScript and TypeScript --------------------------------------------------------

_EXPORT_LIST = re.compile(r"\bexport\s*(?:type\s*)?\{([^}]*)\}(?!\s*from\b)")
_COMMON_JS = re.compile(r"\bmodule\.exports\b|^\s*exports\.\w+\s*=", re.MULTILINE)
_CODE_TARGET = re.compile(r"(?:\.d)?\.[mc]?[jt]sx?$")
_BUILD_VARIANT = re.compile(
    r"\.(?:cjs|esm|legacy-esm|modern|browser|umd|development|production|min)\b.*$"
)


def npm_entry_files(
    package_dir: str, manifest: Mapping[str, Any], files: set[str]
) -> set[str] | None:
    """The source files a package's consumers import from: what ``main``,
    ``module``, ``types`` and each ``exports`` key name, build output read as
    its source. ``None`` when a key names no file here, or many (``./*``).
    Empty for an app: no key names an entry or what to publish, and the
    ``index`` npm falls back to is not there.

    Ceiling: a bundle named after nothing in the source reads as the package's
    ``index`` for its main entry, and leaves the whole package open for a subpath.
    """
    from repowise.core.ingestion.resolvers.ts_workspace.exports import _build_exports_map

    if not manifest:  # it did not parse
        return None
    keys = _build_exports_map(dict(manifest))
    if not keys and isinstance(manifest.get("exports"), dict):  # conditions only
        keys = _build_exports_map({"exports": {".": manifest["exports"]}})
    main = [manifest.get(k) for k in ("main", "module", "types", "typings")]
    if not (keys or any(main) or any(manifest.get(k) for k in ("files", "bin", "browser"))):
        return _index_files(package_dir, files)
    keys["."] = (*keys.get(".", ()), *(t for t in main if isinstance(t, str)))
    out: set[str] = set()
    for key, targets in keys.items():
        code = [t for t in targets if _CODE_TARGET.search(t)]
        if targets and not code:
            continue  # a stylesheet, the manifest itself
        if any("*" in t for t in code):
            return None
        found = {hit for t in code if (hit := _source_file(package_dir, t, files))}
        if not found and key == ".":
            found = _index_files(package_dir, files)
        if not found:
            return None
        out |= found
    return out


def _source_file(package_dir: str, target: str, files: set[str]) -> str | None:
    from repowise.core.ingestion.resolvers.ts_workspace.builds import _built_source
    from repowise.core.ingestion.resolvers.ts_workspace.paths import _probe_path

    root = package_dir or "."
    exact = posixpath.normpath(posixpath.join(root, target))
    if exact in files:
        return exact
    name = _BUILD_VARIANT.sub("", _CODE_TARGET.sub("", posixpath.basename(target)))
    return _built_source(root, target, files, ()) or _probe_path(f"{root}/src/{name}", files)


def _index_files(package_dir: str, files: set[str]) -> set[str]:
    from repowise.core.ingestion.resolvers.ts_workspace.paths import _probe_path

    folders = (posixpath.join(package_dir or ".", d) for d in ("src", "source", "lib", "."))
    hits = (_probe_path(posixpath.normpath(f"{d}/index"), files) for d in folders)
    return {hit for hit in hits if hit}


def read_npm_published(
    source: Any, sha: str, paths: Mapping[str, str], manifests: Mapping[str, Mapping[str, Any]]
) -> Published:
    """The names a package's entry files export at commit *sha*, for each of
    *paths* (``{path: its package's directory}``). *manifests* is ``{directory:
    package.json}``. A path of a package whose entries are not known is left
    out. Blocking (git reads and parsing)."""
    edges = _ScriptEdges(source, sha)
    out: Published = {}
    for package_dir in dict.fromkeys(paths.values()):
        entries = npm_entry_files(package_dir, manifests[package_dir], edges.files)
        if entries is None:
            continue
        found = _follow([(e, ALL, ALL) for e in entries], edges)
        out |= {p: _frozen(found.get(p, set())) for p, d in paths.items() if d == package_dir}
    return out


def npm_offered(source: Any, sha: str, manifests: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """Every name the entry files of the packages in *manifests* export at
    commit *sha*, wherever it is declared. Blocking (git reads and parsing)."""
    edges = _ScriptEdges(source, sha)
    todo = [
        entry
        for package_dir, manifest in manifests.items()
        for entry in npm_entry_files(package_dir, manifest, edges.files) or ()
    ]
    seen: set[str] = set()
    out: set[str] = set()
    while todo:
        file = todo.pop()
        if file in seen:
            continue
        seen.add(file)
        todo += [target for target, there, here in edges(file) if there == here == ALL]
        out |= edges.names.get(file, set())
    return out


class _ScriptEdges:
    """The names a JavaScript or TypeScript file passes on, parsed when first asked."""

    def __init__(self, source: Any, sha: str) -> None:
        from repowise.core.analysis.git_cli import run_git

        self.source, self.sha = source, sha
        proc = run_git(["-C", source.repo_path, "ls-tree", "-r", "--name-only", "-z", sha])
        self.files = set(filter(None, proc.stdout.split("\0"))) if proc.returncode == 0 else set()
        self.scope = SimpleNamespace(path_set=self.files, has_sfc_files=False)
        self.known: dict[str, list[Edge]] = {}
        #: ``{file: the names it exports}``, without what a star passes on.
        self.names: dict[str, set[str]] = {}

    def __call__(self, path: str) -> list[Edge]:
        if path not in self.known:
            self.known[path] = list(self._read(path))
        return self.known[path]

    def _read(self, path: str) -> Iterable[Edge]:
        from repowise.core.changes.structure import parse_files
        from repowise.core.ingestion.resolvers.typescript import _resolve_relative

        raw = self.source.read(self.sha, [path])
        parsed = parse_files(raw)
        if not parsed:
            return
        text = raw[path].decode("utf-8", "replace")
        shown = _exported_as(text, parsed[0].export_aliases or {})
        names = self.names[path] = {*(parsed[0].exports or ()), *(parsed[0].export_aliases or {})}
        names |= {n for m in _EXPORT_LIST.finditer(text) for n in _listed(m[1]).values()}
        for imp in parsed[0].imports or ():
            passes_on = imp.raw_statement.lstrip().startswith("export")
            if passes_on:
                names |= {b.local_name for b in imp.bindings} - {ALL}
            target = (
                _resolve_relative(imp.module_path, path, self.scope)
                if imp.module_path.startswith(".")
                else None
            )
            if target is None:
                continue
            for b in imp.bindings:
                whole = b.is_module_alias or b.exported_name in (None, "default")
                there = ALL if whole else b.exported_name  # which one is the default is not kept
                for here in [b.local_name] if passes_on else shown(b.local_name):
                    yield target, there, here


def _exported_as(text: str, aliases: Mapping[str, str]) -> Callable[[str], list[str]]:
    """The names a file's own ``export`` statements give a name it imported."""
    if _COMMON_JS.search(text):  # what it hands on is not read: all it requires
        return lambda _local: [ANY]
    names: dict[str, list[str]] = defaultdict(list)
    for exported, local in aliases.items():
        names[local].append(exported)
    for m in _EXPORT_LIST.finditer(text):
        for local, exported in _listed(m[1]).items():
            if exported not in names[local]:
                names[local].append(exported)
    return lambda local: names.get(local, [])


def _listed(names: str) -> dict[str, str]:
    """``{name here: exported name}`` of an export list's ``a, type b as c``."""
    items = [item.replace("type ", " ").split() for item in names.split(",")]
    return {words[0]: words[-1] for words in items if words}
