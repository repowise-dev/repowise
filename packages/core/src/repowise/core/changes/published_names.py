"""Which names of a file its package lets a consumer import.

A declaration can be public in its own file and still have no public path: a
name in ``pkg/_client.py`` no public module imports, an ``export`` in
``src/utils/env.ts`` that ``src/index.ts`` never re-exports. Removing it breaks
nobody outside. This follows the imports that publish a name, from where a
consumer may import (Python: any public module, JavaScript and TypeScript: the
entry files of ``package.json``) to the file that declares it, and on to what a
published declaration hands out: its base classes and the types it names.

Only a package read to the end hides a name: one file, import or entry that
cannot be read leaves every name published. Read at one commit, from git.

Ceilings: a type a function returns without naming it is not followed, and a
package that lists no ``exports`` can also be imported by a path into its build,
which counts only where the build is the source itself.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import PurePosixPath
from types import SimpleNamespace
from typing import Any

#: Files read to follow one language's imports; past it every name reads as published.
MAX_READ = 3000

#: Every name of a file.
ALL = "*"

#: The name here of something handed on in a way not read: any name may be it.
ANY = ""

#: The file of an import that leads somewhere this cannot read.
UNREAD = ""

#: ``(file imported from, the name there, the name here)``; :data:`ALL` for a
#: star import, or for the module object itself.
Edge = tuple[str, str, str]

#: ``{path: the names published from it}``; ``None`` is every name.
Published = dict[str, frozenset[str] | None]


class _UnreadError(Exception):
    """What the names lead through could not all be read."""


class _Files:
    """Files that pass names on, read when first asked for."""

    def load(self, paths: Iterable[str]) -> None:
        """Make :meth:`edges` ready for *paths*; :class:`_UnreadError` when one cannot be read."""

    def edges(self, path: str) -> Iterable[Edge]:
        raise NotImplementedError

    def listed(self, path: str) -> Iterable[str] | None:
        """What a star import of *path* takes, when the file says."""


def _follow(starts: Iterable[Edge], files: _Files) -> dict[str, set[str] | None]:
    """Every name *starts* publish, through the files that pass names on."""
    out: dict[str, set[str] | None] = {}
    seen: set[tuple[str, str]] = set()
    todo = list(starts)
    while todo:
        files.load({file for file, _there, _here in todo})
        batch, todo = todo, []
        for file, name, _here in batch:
            if (file, name) in seen:
                continue
            seen.add((file, name))
            if name == ALL and (names := files.listed(file)) is not None:
                todo += [(file, n, n) for n in names]
                continue
            had = out.get(file, set())
            if had is None:
                continue
            out[file] = None if name == ALL else had | {name}
            for target, there, here in files.edges(file):
                if name == ALL or here in (name, ANY):
                    todo.append((target, there, here))
                elif here == ALL:
                    todo.append((target, name, name))
    return out


def _frozen(names: set[str] | None) -> frozenset[str] | None:
    return None if names is None else frozenset(names)


_NAME = re.compile(r"[^\W\d][\w$]*")
#: A name written as types are, or the module one is read from (``_a.Client``).
_TYPE_NAME = re.compile(r"\b(?:[A-Z][\w$]*|\w+(?=\.[A-Z]))")
#: More than one statement on a line.
_STATEMENT_AFTER = re.compile(r"[;}]\s*\w")


def _handed_out(
    path: str, parsed: Any, code: str, imported: Mapping[str, Sequence[tuple[str, str]]]
) -> Iterable[Edge]:
    """What a published name of *path* gives a consumer beside itself: every
    name in its signature and every type named anywhere in it (a base class, a
    field, an object it creates), declared here or *imported* (``{name here:
    [(file, the name there)]}``). What stands outside any function or class
    (``export default { a }``, ``b = _a.b``) belongs to every name.

    *code* is the file without its imports and comments, line for line.
    """
    from repowise.core.changes.structure import _CALLABLES, _CONTAINERS

    lines = code.split("\n")
    top = [s for s in parsed.symbols or () if s.parent_name is None]
    here = {s.name for s in top}
    named: dict[str, set[str]] = defaultdict(set)
    for s in parsed.symbols or ():
        if s.parent_name is None or s.visibility != "private":
            named[s.parent_name or s.name] |= set(_NAME.findall(s.signature or ""))
    for h in parsed.heritage or ():
        named[h.child_name] |= set(_NAME.findall(h.parent_name))
    for s in top:
        if s.kind in _CALLABLES | _CONTAINERS:
            span = slice(s.start_line - 1, s.end_line)
            named[s.name] |= set(_TYPE_NAME.findall("\n".join(lines[span])))
            if s.end_line > s.start_line or not _STATEMENT_AFTER.search("".join(lines[span])):
                lines[span] = [""] * len(lines[span])
    named[ANY] |= set(_NAME.findall("\n".join(lines)))
    for name, words in named.items():
        for word in words - {name}:
            if word in here:
                yield path, word, name
            for target, there in imported.get(word, ()):
                yield target, there, name


def _without(text: str, statements: Iterable[str]) -> str:
    """*text* with each of *statements* blanked, line for line."""
    for statement in statements:
        text = text.replace(statement, "\n" * statement.count("\n"))
    return text


# -- Python ---------------------------------------------------------------------------

#: ``from <module> import a, b as c`` or the parenthesised form, at any indent
#: (a guarded or ``TYPE_CHECKING`` import publishes a name too).
_FROM_IMPORT = re.compile(
    r"(?:^|[:;])[ \t]*from[ \t]+(?P<module>[.\w]+)[ \t]+import[ \t]*"
    r"(?:\((?P<many>[^)]*)\)|(?P<one>(?:\\\n|[^\n;])*))",
    re.MULTILINE,
)
_IMPORT = re.compile(r"(?:^|[:;])[ \t]*import[ \t]+(?P<modules>[^\n;]+)", re.MULTILINE)
_PY_COMMENT = re.compile(r"#[^\n]*")
_DUNDER_ALL = re.compile(r"^__all__[^=\n]*=\s*[\[(](?P<names>[^\])]*)[\])](?P<more>[^\n]*)", re.M)
_DUNDER_ALL_GROWS = re.compile(r"^__all__\s*(?:\+=|\.)|^[ \t]+__all__\b", re.MULTILINE)
_ANY_DUNDER_ALL = re.compile(r"__all__[^=\n]*=\s*[\[(]([^\])]*)[\])]")
_QUOTED = re.compile(r"""["'](\w+)["']""")
#: A module that imports by name while it runs, and the names it may mean.
_LAZY = re.compile(r"^def __getattr__|\bimport_module\b|\blazy_loader\b", re.MULTILINE)
_QUOTED_MODULE = re.compile(r"""["']([.\w]+)["']""")
#: Lines that may import from a private or a relative module, for ``git grep -E``.
_PRIVATE_IMPORT_LINE = (
    r"(^|[:;])[[:space:]]*(from|import)[[:space:]](.*[^A-Za-z0-9])?_[A-Za-z0-9]"
    r"|(^|[:;])[[:space:]]*from[[:space:]]+[.]"
    r"|^def __getattr__|import_module|lazy_loader"
)
_PY_SUFFIXES = (".py", ".pyi")


def _module_parts(path: str) -> tuple[str, ...]:
    """``pkg/_a/b.py`` as ``("pkg", "_a", "b")``; a package's ``__init__`` is the package."""
    parts = PurePosixPath(path).with_suffix("").parts
    return parts[:-1] if parts[-1:] == ("__init__",) else parts


def is_private_python(path: str) -> bool:
    """Whether a Python module's own name, or a package around it, starts with one ``_``."""
    return path.endswith(_PY_SUFFIXES) and any(
        p.startswith("_") and not p.startswith("__") for p in _module_parts(path)
    )


def python_published(sources: Mapping[str, str], private: Iterable[str]) -> Published:
    """The names of the *private* modules a public one imports or lists in its
    ``__all__``, read from *sources* (``{path: text}`` of the importing files
    and the modules).

    A star import takes the module's plain ``__all__`` when it has one. A
    module is matched by the end of its path, so two of one name both count.
    """
    private = list(private)
    files = _PythonFiles(sources, private)
    public = [path for path in sources if not is_private_python(path)]
    starts = [e for path in public for e in files.imports[path]]
    offered = {
        n for path in public for m in _ANY_DUNDER_ALL.finditer(files.code[path])
        for n in _QUOTED.findall(m[1])
    }  # fmt: skip
    starts += [(p, n, n) for p in private for n in offered]
    out = _follow(starts, files)
    return {p: _frozen(out.get(p, set())) for p in private}


class _PythonFiles(_Files):
    def __init__(self, sources: Mapping[str, str], private: Iterable[str]) -> None:
        self.sources = sources
        self.targets: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for path in {*private, *(p for p in sources if is_private_python(p))}:
            parts = _module_parts(path)
            for i in range(len(parts)):
                self.targets[parts[i:]].add(path)
        self.code = {path: _PY_COMMENT.sub("", text) for path, text in sources.items()}
        self.imports = {path: list(self._imports(path, code)) for path, code in self.code.items()}
        self.known: dict[str, list[Edge]] = {}

    def edges(self, path: str) -> list[Edge]:
        if path not in self.known:
            self.known[path] = [*self.imports.get(path, ()), *self._handed_out(path)]
        return self.known[path]

    def _handed_out(self, path: str) -> Iterable[Edge]:
        from repowise.core.changes.structure import parse_files

        if path not in self.sources:
            return ()
        parsed = parse_files({path: self.sources[path].encode()})
        if not parsed:
            raise _UnreadError(path)
        imported = defaultdict(list)
        for target, there, here in self.imports[path]:
            imported[here].append((target, there))
        code = _IMPORT.sub(_blank, _FROM_IMPORT.sub(_blank, self.code[path]))
        return _handed_out(path, parsed[0], code, imported)

    def listed(self, path: str) -> list[str] | None:
        """The names ``__all__`` lists; ``None`` without one, or when code adds to it."""
        code = self.code.get(path, "")
        found = _DUNDER_ALL.findall(code)
        if len(found) != 1 or _DUNDER_ALL_GROWS.search(code):
            return None
        ((names, more),) = found
        items = [n.strip() for n in names.split(",") if n.strip()]
        plain = not more.strip() and all(_QUOTED.fullmatch(n) for n in items)
        return [n[1:-1] for n in items] if plain else None

    def _imports(self, importer: str, code: str) -> Iterable[Edge]:
        for m in _FROM_IMPORT.finditer(code):
            module = _dotted(m["module"])
            names = (m["many"] if m["many"] is not None else m["one"]).replace("\\\n", "")
            for item in names.split(","):
                words = item.split()
                if not words:
                    continue
                name, here = words[0], words[-1]
                for file in self.targets.get(module, ()) if module else ():
                    if file != importer:
                        yield file, name, here
                # ``from ._internal import models``: the module itself, so all of it.
                for file in self.targets.get((*module, name), ()):
                    yield file, ALL, here
        for m in _IMPORT.finditer(code):
            for item in m["modules"].split(","):
                words = item.split()
                for file in self._within(_dotted(words[0])) if words else ():
                    yield file, ALL, words[-1] if len(words) > 1 else ANY
        if _LAZY.search(code):
            for name in _QUOTED_MODULE.findall(code):
                for file in self.targets.get(_dotted(name), ()):
                    yield file, ALL, ANY

    def _within(self, module: tuple[str, ...]) -> Iterable[str]:
        """The files ``import a._b.c`` loads: the module's and each package's around it."""
        for i in range(1, len(module) + 1):
            yield from self.targets.get(module[:i], ())


def _dotted(module: str) -> tuple[str, ...]:
    return tuple(p for p in module.split(".") if p)


def _blank(m: re.Match[str]) -> str:
    return "\n" * m[0].count("\n")


def read_python_published(source: Any, sha: str, private: Sequence[str]) -> Published:
    """:func:`python_published` of the *private* modules at commit *sha*; empty
    when git cannot answer or too many files import privately. Blocking."""
    from repowise.core.analysis.git_cli import run_git
    from repowise.core.code_origin import origins_of

    args = ["grep", "-l", "-z", "-E", _PRIVATE_IMPORT_LINE, sha, "--", "*.py", "*.pyi", "*.pyx"]
    proc = run_git(["-C", source.repo_path, *args])
    if proc.returncode not in (0, 1):  # 1: no file matches
        return {}
    importers = [p.split(":", 1)[1] for p in proc.stdout.split("\0") if ":" in p]
    # A test or an example that reaches into a private module publishes nothing.
    origins = origins_of(importers, {})
    importers = [p for p in importers if origins[p] == "production"]
    if len(importers) > MAX_READ:
        return {}
    wanted = sorted({*importers, *private})
    raw = source.read(sha, wanted)
    if len(raw) < len(wanted):
        return {}
    try:
        return python_published({p: b.decode("utf-8", "replace") for p, b in raw.items()}, private)
    except _UnreadError:
        return {}


# -- JavaScript and TypeScript --------------------------------------------------------

_EXPORT_LIST = re.compile(r"\bexport\s*(?:type\s*)?\{([^}]*)\}(?!\s*from\b)")
_COMMON_JS = re.compile(r"\bmodule\.exports\b|\bexports\.\w+\s*=|\bexport\s*=")
#: ``require("./a")`` and ``import("./a")``, which bind nothing the parser keeps.
_LOADS = re.compile(
    r"""(?<![\w$])(?<![^.]\.)(?:require|import)\s*\(\s*(?:["'](?P<path>[^"']+)["']|[^"'\s)])"""
)
#: Every module a file names in an import or export of any form.
_ANY_MODULE = re.compile(r"""\b(?:from|import)\s*["']([^"']+)["']""")
#: A string or a comment; the comment goes, the string (``"http://x"``) stays.
_JS_COMMENT = re.compile(
    r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|(?P<comment>//[^\n]*|/\*.*?\*/)""", re.DOTALL
)
_CODE_SUFFIX = re.compile(r"(?:\.d)?\.[mc]?[jt]sx?$")
_ASSET = re.compile(
    r"\.(?:css|scss|sass|less|styl|json|node|wasm|svg|png|jpe?g|gif|webp|ico|woff2?|ttf|html?|md|txt|map|ya?ml)$"
)
_BUILD_VARIANT = re.compile(
    r"\.(?:cjs|esm|legacy-esm|modern|browser|umd|development|production|min)\b.*$"
)
#: Keys of ``package.json`` that name what an import of the package itself loads.
_MAIN_KEYS = ("main", "module", "types", "typings", "browser", "svelte", "react-native", "source")
#: Keys that say a package has something to publish, without saying what.
_PUBLISH_KEYS = ("files", "bin", "publishConfig")
_DEPENDENCY_KEYS = (
    "dependencies", "devDependencies", "peerDependencies", "optionalDependencies",
)  # fmt: skip
_NODE_MODULES = frozenset((
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants",
    "crypto", "dgram", "diagnostics_channel", "dns", "domain", "events", "fs", "http", "http2",
    "https", "inspector", "module", "net", "os", "path", "perf_hooks", "process", "punycode",
    "querystring", "readline", "repl", "stream", "string_decoder", "timers", "tls",
    "trace_events", "tty", "url", "util", "v8", "vm", "wasi", "worker_threads", "zlib",
))  # fmt: skip

_DECLARATIONS = (".d.ts", ".d.mts", ".d.cts")

#: ``{exports key: the source files it loads}``; ``None`` when not all are known.
Entries = dict[str, set[str]] | None


def npm_entry_files(package_dir: str, manifest: Mapping[str, Any], files: set[str]) -> Entries:
    """The source files a package's consumers import from: what ``main``,
    ``module``, ``types`` and each ``exports`` key name, build output read as
    its source. ``None`` when a key names no file here, or many (``./*``), and
    when the package lists no ``exports`` and its ``main`` is a script as
    written: any other of its scripts can be imported the same way. Empty for
    an app: no key names an entry or what to publish, and the ``index`` npm
    falls back to is not there.

    Ceiling: a bundle named after nothing in the source reads as the package's
    ``index`` for its main entry, and leaves the whole package open for a subpath.
    """
    from repowise.core.ingestion.resolvers.ts_workspace.exports import _build_exports_map

    published = manifest.get("publishConfig")
    renamed = isinstance(published, dict) and not published.keys().isdisjoint(
        ("exports", *_MAIN_KEYS)
    )
    if not manifest or renamed:
        return None
    keys = _build_exports_map(dict(manifest))
    if not keys and isinstance(manifest.get("exports"), dict):  # conditions only
        keys = _build_exports_map({"exports": {".": manifest["exports"]}})
    main = [t for k in _MAIN_KEYS for t in _targets(manifest.get(k))]
    # ``"./*": "./*"`` offers the package's own paths, as no ``exports`` does.
    own_paths = keys.pop("./*", ()) if set(keys.get("./*", ())) == {"./*"} else ()
    first = [*main, *keys.get(".", ())] or ["index"]
    if (own_paths or not keys) and any(_plain_script(package_dir, t, files) for t in first):
        return None
    if not (keys or main or any(manifest.get(k) for k in _PUBLISH_KEYS)):
        found = _index_files(package_dir, files)
        return {".": found} if found else {}
    keys["."] = (*keys.get(".", ()), *main)
    for key, targets in _typed_paths(manifest.get("typesVersions")):
        keys[key] = (*keys.get(key, ()), *targets)
    out: dict[str, set[str]] = {}
    for key, targets in keys.items():
        code = [t for t in targets if not _ASSET.search(t)]
        if targets and not code:
            continue  # a stylesheet, the manifest itself
        if any("*" in t or t.endswith("/") for t in (key, *code)):
            return None
        found = {hit for t in code for hit in _source_files(package_dir, t, files)}
        # A declaration file alone says nothing of the script it describes.
        if all(f.endswith(_DECLARATIONS) for f in found):
            found |= _index_files(package_dir, files) if key == "." else set()
        if all(f.endswith(_DECLARATIONS) for f in found):
            return None
        out[key] = found
    return out


def _typed_paths(versions: Any) -> Iterable[tuple[str, list[str]]]:
    """``(exports key, targets)`` of ``typesVersions``, which names a package's
    declarations again for older compilers, and may name its subpaths there only."""
    for paths in versions.values() if isinstance(versions, dict) else ():
        for path, targets in paths.items() if isinstance(paths, dict) else ():
            listed = [t for t in targets if isinstance(t, str)]
            if path == ".":
                yield ".", listed
            elif "*" not in path:  # with one it only renames paths inside the build
                yield f"./{path.removeprefix('./')}", listed


def _targets(value: Any) -> list[str]:
    """The files one main key names; ``browser`` may map several."""
    if isinstance(value, dict):
        return [t for t in value.values() if isinstance(t, str) and t.startswith(".")]
    return [value] if value and isinstance(value, str) else []


def _plain_script(package_dir: str, target: str, files: set[str]) -> bool:
    """Whether *target* is a JavaScript file as written, not a build's output."""
    hit = _tracked(package_dir, target, files)
    script = hit is not None and hit.endswith((".js", ".cjs", ".mjs", ".jsx"))
    return script and _built_from(package_dir, target, files) is None


def _tracked(package_dir: str, target: str, files: set[str]) -> str | None:
    """The file Node loads for *target*, extension and ``index`` left out as it lets one."""
    from repowise.core.ingestion.resolvers.ts_workspace.paths import _probe_path

    return _probe_path(posixpath.normpath(posixpath.join(package_dir or ".", target)), files)


def _source_files(package_dir: str, target: str, files: set[str]) -> set[str]:
    """The files of the repository that *target* is, or was built from."""
    hit = _built_from(package_dir, target, files) or _tracked(package_dir, target, files)
    if (
        hit is None
    ):  # ``esm/react/shallow.mjs`` and ``react/shallow.js`` of ``src/react/shallow.ts``
        name = _BUILD_VARIANT.sub("", _CODE_SUFFIX.sub("", target)).removeprefix("./").split("/")
        tried = (f"src/{'/'.join(name[i:])}" for i in range(len(name)))
        hit = next((found for t in tried if (found := _tracked(package_dir, t, files))), None)
    return {hit} if hit else set()


def _built_from(package_dir: str, target: str, files: set[str]) -> str | None:
    """The source a build writes *target* from, its output checked in or not."""
    from repowise.core.ingestion.resolvers.ts_workspace.builds import _built_source

    return _built_source(package_dir or ".", f"{_CODE_SUFFIX.sub('', target)}.js", files, ())


def _index_files(package_dir: str, files: set[str]) -> set[str]:
    hits = (_tracked(package_dir, f"{d}/index", files) for d in ("src", "source", "lib", "."))
    return {hit for hit in hits if hit}


def read_npm_published(
    source: Any, sha: str, paths: Mapping[str, str], manifests: Mapping[str, Mapping[str, Any]]
) -> Published:
    """The names a package's entry files export at commit *sha*, for each of
    *paths* (``{path: its package's directory}``). *manifests* is ``{directory:
    package.json}``. A path of a package that cannot be read to the end is left
    out. Blocking (git reads and parsing)."""
    tree = _tree(source, sha)
    out: Published = {}
    for package_dir in dict.fromkeys(paths.values()):
        package = _package(source, sha, package_dir, manifests[package_dir], tree)
        if package is None:
            continue
        files, entries = package
        try:
            found = _follow([(e, ALL, ALL) for es in entries.values() for e in es], files)
        except _UnreadError:
            continue
        out |= {p: _frozen(found.get(p, set())) for p, d in paths.items() if d == package_dir}
    return out


def npm_still_offered(
    source: Any,
    shas: tuple[str, str],
    gone: Mapping[str, set[str]],
    package_dir: str,
    manifests: tuple[Mapping[str, Any], Mapping[str, Any]],
) -> set[tuple[str, str]]:
    """Those of *gone* (``{path: names it declared at the first of shas}``), as
    ``(path, name)``, that every entry of the package exporting one still
    exports, under its own name, at the second, wherever it is declared now.
    Blocking (git reads and parsing)."""
    before, after = (
        _package(source, sha, package_dir, manifest, _tree(source, sha))
        for sha, manifest in zip(shas, manifests, strict=True)
    )
    if before is None or after is None:
        return set()
    kept = {(path, name) for path, names in gone.items() for name in names}
    try:
        for key, entries in before[1].items():
            shown = _follow([(e, ALL, ALL) for e in entries], before[0])
            was = _offered(before[0], entries)
            now = _offered(after[0], after[1].get(key, ()))
            for path, name in list(kept):
                if path not in shown or (shown[path] is not None and name not in shown[path]):
                    continue
                if name not in was & now or before[0].renamed(path, name):
                    kept.discard((path, name))
    except _UnreadError:
        return set()
    return kept


def _tree(source: Any, sha: str) -> set[str] | None:
    from repowise.core.analysis.git_cli import run_git

    proc = run_git(["-C", source.repo_path, "ls-tree", "-r", "--name-only", "-z", sha])
    return set(filter(None, proc.stdout.split("\0"))) if proc.returncode == 0 else None


def _package(
    source: Any, sha: str, package_dir: str, manifest: Mapping[str, Any], tree: set[str] | None
) -> tuple[_ScriptFiles, dict[str, set[str]]] | None:
    """A package's files and entries at *sha*; ``None`` when its entries are not all known."""
    if tree is None:
        return None
    entries = npm_entry_files(package_dir, manifest, tree)
    if entries and "exports" not in manifest:
        entries = _with_folders(source, sha, package_dir, entries, tree)
    if entries is None:
        return None
    return _ScriptFiles(source, sha, tree, manifest, entries), entries


def _with_folders(
    source: Any, sha: str, package_dir: str, entries: dict[str, set[str]], tree: set[str]
) -> Entries:
    """*entries* and those of each folder whose own nameless ``package.json``
    names a ``main``: ``pkg/extra`` is imported as the package is."""
    root = f"{package_dir}/" if package_dir else ""
    inner = [p for p in tree if p.startswith(root) and p.endswith("/package.json")]
    inner = [p for p in inner if p != f"{root}package.json" and "node_modules" not in p.split("/")]
    entries = dict(entries)
    for path, raw in (source.read(sha, sorted(inner)) if inner else {}).items():
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(data, dict) or data.get("name"):
            continue
        folder = posixpath.dirname(path)
        targets = [t for k in _MAIN_KEYS for t in _targets(data.get(k))]
        found = {hit for t in targets for hit in _source_files(folder, t, tree)}
        if targets and not found:
            return None
        if found:
            entries[f"./{folder.removeprefix(root)}"] = found
    return entries


def _offered(files: _ScriptFiles, entries: Iterable[str]) -> set[str]:
    """Every name *entries* export, wherever it is declared."""
    seen: set[str] = set()
    out: set[str] = set()
    todo = set(entries)
    while todo:
        files.load(todo)
        seen |= todo
        out |= {n for file in todo for n in files.names[file]}
        stars = {t for f in todo for t, there, here in files.passed[f] if there == here == ALL}
        todo = stars - seen
    return out


class _ScriptFiles(_Files):
    """A package's JavaScript and TypeScript files at one commit."""

    def __init__(
        self,
        source: Any,
        sha: str,
        tree: set[str],
        manifest: Mapping[str, Any],
        entries: Mapping[str, set[str]],
    ) -> None:
        self.source, self.sha, self.tree = source, sha, tree
        self.scope = SimpleNamespace(path_set=tree, has_sfc_files=False)
        #: ``{an import of the package by its own name: its file}``.
        self.own = {
            f"{manifest.get('name')}{key.removeprefix('.')}": min(found)
            for key, found in entries.items()
        }
        #: Packages from outside this one.
        self.external = {n for k in _DEPENDENCY_KEYS for n in manifest.get(k) or ()}
        self.external.discard(manifest.get("name"))
        #: ``{file: what it exports of other files, or of its own under another name}``.
        self.passed: dict[str, list[Edge]] = {}
        self.known: dict[str, list[Edge]] = {}
        #: ``{file: the names it exports}``, without what a star passes on.
        self.names: dict[str, set[str]] = {}

    def load(self, paths: Iterable[str]) -> None:
        from repowise.core.changes.structure import parse_files

        new = sorted(set(paths) - self.known.keys())
        if UNREAD in new or len(self.known) + len(new) > MAX_READ:
            raise _UnreadError
        raw = self.source.read(self.sha, new) if new else {}
        parsed = {pf.file_info.path: pf for pf in parse_files(raw)}
        for path in new:
            if path not in parsed:
                raise _UnreadError(path)
            self._read(path, parsed[path], raw[path].decode("utf-8", "replace"))

    def edges(self, path: str) -> list[Edge]:
        return self.known[path]

    def renamed(self, path: str, name: str) -> bool:
        """Whether a file read so far hands on *name* of *path* under another
        one, or inside an object that may hold it."""
        return any(
            target == path and there in (name, ALL) and here not in (name, ALL)
            for passed in self.passed.values()
            for target, there, here in passed
        )

    def _target(self, module: str, importer: str) -> str | None:
        """The file *module* names, :data:`UNREAD` when it may be one of this
        package that is not found; ``None`` for another package or an asset."""
        from repowise.core.ingestion.resolvers.typescript import _resolve_relative

        if _ASSET.search(module):
            return None
        if module in self.own:
            return self.own[module]
        if module.startswith("."):
            stem = posixpath.join(posixpath.dirname(importer), _CODE_SUFFIX.sub("", module))
            stem = posixpath.normpath(stem)
            typed = (f"{s}{d}" for s in (stem, f"{stem}/index") for d in _DECLARATIONS)
            hit = _resolve_relative(module, importer, self.scope)
            return hit or next((t for t in typed if t in self.tree), UNREAD)
        parts = module.removeprefix("node:").split("/")
        name = "/".join(parts[:2]) if module.startswith("@") else parts[0]
        types = f"@types/{name.removeprefix('@').replace('/', '__')}"
        outside = module.startswith("node:") or not self.external.isdisjoint((name, types))
        return None if outside or name in _NODE_MODULES else UNREAD

    def _read(self, path: str, parsed: Any, text: str) -> None:
        code = _uncommented(text)
        shown = _exported_as(code, parsed.export_aliases or {})
        names = {*(parsed.exports or ()), *(parsed.export_aliases or {})}
        names |= {n for m in _EXPORT_LIST.finditer(code) for n in _listed(m[1]).values()}
        passed: list[Edge] = [
            (path, local, n)
            for local in {s.name for s in parsed.symbols or () if s.parent_name is None}
            for n in shown(local)
            if n != local
        ]
        imported: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for imp in parsed.imports or ():
            passes_on = imp.raw_statement.lstrip().startswith("export")
            target = self._target(imp.module_path, path)
            for b in imp.bindings:
                # ``export * as util from`` binds ``*``, and is exported as ``util``.
                spread = b.local_name == ALL and b.exported_name not in (None, ALL)
                here = b.exported_name if spread else b.local_name
                whole = spread or b.is_module_alias or b.exported_name in (None, "default")
                there = ALL if whole else b.exported_name  # which one is the default is not kept
                if passes_on:
                    names |= {here} - {ALL}
                if target is None:
                    continue
                if not passes_on:
                    imported[here].append((target, there))
                passed += [(target, there, n) for n in ([here] if passes_on else shown(here))]
        if parsed.parse_errors:  # an import may be missing: all of each module it names
            targets = (self._target(m, path) for m in _ANY_MODULE.findall(code))
            passed += [(t, ALL, ANY) for t in targets if t is not None]
        for m in _LOADS.finditer(code):
            target = self._target(m["path"], path) if m["path"] else UNREAD
            passed += [] if target is None else [(target, ALL, ANY)]
        rest = _uncommented(_without(text, (i.raw_statement for i in parsed.imports or ())))
        rest = _EXPORT_LIST.sub(_blank, rest)
        self.names[path], self.passed[path] = names, passed
        self.known[path] = [*passed, *_handed_out(path, parsed, rest, imported)]


def _uncommented(text: str) -> str:
    return _JS_COMMENT.sub(lambda m: _blank(m) if m["comment"] else m[0], text)


def _exported_as(code: str, aliases: Mapping[str, str]) -> Any:
    """The names a file's own ``export`` statements give a name of its own or
    one it imported, as a function of that name."""
    if _COMMON_JS.search(code):  # what it hands on is not read: all it requires
        return lambda _local: [ANY]
    names: dict[str, list[str]] = defaultdict(list)
    for exported, local in aliases.items():
        names[local].append(exported)
    for m in _EXPORT_LIST.finditer(code):
        for local, exported in _listed(m[1]).items():
            if exported not in names[local]:
                names[local].append(exported)
    return lambda local: names.get(local, [])


def _listed(names: str) -> dict[str, str]:
    """``{name here: exported name}`` of an export list's ``a, type b as c``."""
    items = [item.replace("type ", " ").split() for item in names.split(",")]
    return {words[0]: words[-1] for words in items if words}
