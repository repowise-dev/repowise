"""Which names a published npm package lets a consumer import, from its entry files.

See :mod:`.published_names` for what this follows and why.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from types import SimpleNamespace
from typing import Any

from .published_names import (
    ALL,
    ANY,
    MAX_READ,
    UNREAD,
    Edge,
    NameFiles,
    Published,
    UnreadError,
    blank,
    follow,
    frozen,
    handed_out,
    without,
)

_EXPORT_LIST = re.compile(r"\bexport\s*(?:type\s*)?\{([^}]*)\}(?!\s*from\b)")
_COMMON_JS = re.compile(r"\bmodule\.exports\b|\bexports\.\w+\s*=|\bexport\s*=")
#: ``require("./a")`` and ``import("./a")``, which bind nothing the parser keeps.
_LOADS = re.compile(
    r"""(?<![\w$])(?<![^.]\.)(?:require|import)\s*\(\s*(?:["'](?P<path>[^"']+)["']|[^"'\s)])"""
)
#: Every module a file names in an import or export of any form.
_ANY_MODULE = re.compile(r"""\b(?:from|import)\s*["']([^"']+)["']""")
#: A string or a comment; the comment goes, the string (``"http://x"``) stays,
#: and so does a ``/*`` in a regular expression's class or one that never closes.
_JS_COMMENT = re.compile(
    r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`"""
    # A regular expression's class holding ``/*``, which opens no comment.
    r"""|\[(?:\\.|[^\]\\\n])*?/\*(?:(?!\\?\*/)(?:\\.|[^\]\\\n]))*\]"""
    r"""|(?P<comment>//[^\n]*|(?<!\\)/\*.*?\*/)|(?<!\\)/\*.*""",
    re.DOTALL,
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
#: Files that say a package without an entry is a library or a workspace, and no app.
_PUBLISHES = (
    "ng-package.json",
    "deno.json",
    "deno.jsonc",
    "jsr.json",
    "pnpm-workspace.yaml",
    "lerna.json",
)
#: Keys that say the same.
_LIBRARY_KEYS = ("peerDependencies", "sideEffects", "workspaces", "schematics")
_NODE_SUBPATHS = frozenset((
    "assert/strict", "dns/promises", "fs/promises", "inspector/promises", "path/posix",
    "path/win32", "readline/promises", "stream/consumers", "stream/promises", "stream/web",
    "timers/promises", "util/types",
))  # fmt: skip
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
    ``index`` for its main entry, and leaves the whole package open for a
    subpath. The targets of one key are taken to show one API, so a target that
    leads nowhere counts only when the key's others do too.
    """
    if not manifest or _published_as_another(manifest):
        return None
    main = [t for k in _MAIN_KEYS for t in _targets(manifest.get(k))]
    keys, own_paths = _export_keys(manifest)
    first = [*main, *keys.get(".", ())] or ["index"]
    if (own_paths or not keys) and any(_plain_script(package_dir, t, files) for t in first):
        return None
    if not (keys or main or any(manifest.get(k) for k in _PUBLISH_KEYS)):
        return _index_entry(package_dir, manifest, files)
    out: dict[str, set[str]] = {}
    for key, targets in _code_targets(keys, main, manifest):
        loaded = _entry_sources(package_dir, key, targets, files)
        if loaded is None:
            return None
        out[key] = loaded
    return out


def _code_targets(
    keys: Mapping[str, tuple[str, ...]], main: Sequence[str], manifest: Mapping[str, Any]
) -> Iterable[tuple[str, list[str]]]:
    """Each exports key with the code it names in any place of the manifest; a
    key of a stylesheet or of the manifest itself is left out."""
    named: dict[str, list[str]] = {key: list(targets) for key, targets in keys.items()}
    for key, targets in ((".", main), *_typed_paths(manifest.get("typesVersions"))):
        named.setdefault(key, []).extend(targets)
    for key, targets in named.items():
        code = [t for t in targets if not _ASSET.search(t)]
        if code or not targets:
            yield key, code


def _index_entry(package_dir: str, manifest: Mapping[str, Any], files: set[str]) -> Entries:
    """The entry of a package that names none: its ``index``. Without one it is
    an app, unless it says elsewhere that it is not."""
    if found := _index_files(package_dir, files):
        return {".": found}
    library = any(k in manifest for k in _LIBRARY_KEYS) or any(
        posixpath.join(package_dir, name) in files for name in _PUBLISHES
    )
    return None if library else {}


def _published_as_another(manifest: Mapping[str, Any]) -> bool:
    """Whether ``publishConfig`` names other entries for the published package."""
    config = manifest.get("publishConfig")
    return isinstance(config, dict) and not config.keys().isdisjoint(("exports", *_MAIN_KEYS))


def _export_keys(manifest: Mapping[str, Any]) -> tuple[dict[str, tuple[str, ...]], bool]:
    """``({exports key: its targets}, whether the package's own paths are offered too)``:
    ``"./*": "./*"`` offers them, as no ``exports`` does."""
    from repowise.core.ingestion.resolvers.ts_workspace.exports import _build_exports_map

    keys = _build_exports_map(dict(manifest))
    if not keys and isinstance(manifest.get("exports"), dict):  # conditions only
        keys = _build_exports_map({"exports": {".": manifest["exports"]}})
    own_paths = set(keys.get("./*", ())) == {"./*"}
    return {k: tuple(v) for k, v in keys.items() if not (own_paths and k == "./*")}, own_paths


def _entry_sources(
    package_dir: str, key: str, targets: Sequence[str], files: set[str]
) -> set[str] | None:
    """The source files one ``exports`` key loads; ``None`` when they are not known."""
    if any("*" in t or t.endswith("/") for t in (key, *targets)):
        return None
    found = {hit for t in targets for hit in _source_files(package_dir, t, files)}
    # A declaration file alone says nothing of the script it describes.
    if key == "." and all(f.endswith(_DECLARATIONS) for f in found):
        found |= _index_files(package_dir, files)
    return None if all(f.endswith(_DECLARATIONS) for f in found) else found


def _typed_paths(versions: Any) -> Iterable[tuple[str, list[str]]]:
    """``(exports key, targets)`` of ``typesVersions``, which names a package's
    declarations again for older compilers, and may name its subpaths there only."""
    for paths in versions.values() if isinstance(versions, dict) else ():
        for path, targets in paths.items() if isinstance(paths, dict) else ():
            listed = [t for t in targets if isinstance(t, str)] if isinstance(targets, list) else []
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
            found = follow([(e, ALL, ALL) for es in entries.values() for e in es], files)
        except UnreadError:
            continue
        out |= {p: frozen(found.get(p, set())) for p, d in paths.items() if d == package_dir}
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
    exports, under its own name, at the second, wherever it is declared now
    (an export of a name its file no longer has offers nothing).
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
            shown = follow([(e, ALL, ALL) for e in entries], before[0])
            now = after[1].get(key, ())
            for path, name in list(kept):
                if path not in shown or (shown[path] is not None and name not in shown[path]):
                    continue
                offered = _offers(before[0], entries, name) and _offers(after[0], now, name)
                if not offered or before[0].renamed(path, name):
                    kept.discard((path, name))
    except UnreadError:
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
        except (ValueError, RecursionError):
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


def _offers(files: _ScriptFiles, entries: Iterable[str], name: str) -> bool:
    """Whether *entries* export *name* and it leads to a declaration."""
    seen: set[tuple[str, str]] = set()
    todo = [(entry, name) for entry in entries]
    while todo:
        files.load({file for file, _name in todo})
        batch, todo = set(todo) - seen, []
        seen |= batch
        for file, wanted in batch:
            passed = files.passed[file]
            by_name = [(t, there) for t, there, here in passed if here == wanted]
            if any(there == ALL or target == file for target, there in by_name):
                return True  # a whole module, or a declaration here under another name
            if wanted in files.names[file] and not by_name:
                return True
            stars = [t for t, there, here in passed if there == here == ALL]
            todo += by_name or [(target, wanted) for target in stars]
    return False


class _ScriptFiles(NameFiles):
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
        name = str(manifest.get("name"))
        self.own = {f"{name}{key.removeprefix('.')}": min(found) for key, found in entries.items()}
        #: Packages from outside this one.
        listed = [manifest.get(k) for k in _DEPENDENCY_KEYS]
        self.external = {n for names in listed if isinstance(names, dict) for n in names} - {name}
        #: ``{file: what it exports of other files, or of its own under another name}``.
        self.passed: dict[str, list[Edge]] = {}
        self.known: dict[str, list[Edge]] = {}
        #: ``{file: the names it exports}``, without what a star passes on.
        self.names: dict[str, set[str]] = {}

    def load(self, paths: Iterable[str]) -> None:
        from repowise.core.changes.structure import parse_files

        new = sorted(set(paths) - self.known.keys())
        if UNREAD in new or len(self.known) + len(new) > MAX_READ:
            raise UnreadError
        raw = self.source.read(self.sha, new) if new else {}
        parsed = {pf.file_info.path: pf for pf in parse_files(raw)}
        for path in new:
            if path not in parsed:
                raise UnreadError(path)
            self._read(path, parsed[path], raw[path].decode("utf-8", "replace"))

    def edges(self, path: str) -> list[Edge]:
        return self.known[path]

    def renamed(self, path: str, name: str) -> bool:
        """Whether a file read so far hands on *name* of *path*, itself or
        through other files, under another one or inside an object that may hold it."""
        onward: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for file, passed in self.passed.items():
            for target, there, here in passed:
                if there in (name, ALL):
                    onward[target].append((file, here))
        at, todo = {path}, [path]
        while todo:
            for file, here in onward[todo.pop()]:
                if here not in (name, ALL):
                    return True
                if file not in at:
                    at.add(file)
                    todo.append(file)
        return False

    def _target(self, module: str, importer: str) -> str | None:
        """The file *module* names, :data:`UNREAD` when it may be one of this
        package that is not found; ``None`` for another package or an asset."""
        from repowise.core.ingestion.resolvers.typescript import _resolve_relative

        asset = _ASSET.search(module) is not None
        if module in self.own:
            return self.own[module]
        if module.startswith("."):
            stem = posixpath.join(posixpath.dirname(importer), _CODE_SUFFIX.sub("", module))
            stem = posixpath.normpath(stem)
            typed = (f"{s}{d}" for s in (stem, f"{stem}/index") for d in _DECLARATIONS)
            hit = _resolve_relative(module, importer, self.scope)
            if asset:  # ``./to.json`` may be ``to.json.ts``
                return hit if hit and _CODE_SUFFIX.search(hit) else None
            return hit or next((t for t in typed if t in self.tree), UNREAD)
        if asset:
            return None
        parts = module.removeprefix("node:").split("/")
        name = "/".join(parts[:2]) if module.startswith("@") else parts[0]
        types = f"@types/{name.removeprefix('@').replace('/', '__')}"
        outside = module.startswith("node:") or not self.external.isdisjoint((name, types))
        node = module in _NODE_MODULES or module in _NODE_SUBPATHS
        return None if outside or node else UNREAD

    def _read(self, path: str, parsed: Any, text: str) -> None:
        code = _uncommented(text)
        aliases = parsed.export_aliases or {}
        shown = _exported_as(code, aliases)
        own = {s.name for s in parsed.symbols or () if s.parent_name is None}
        names = {*(parsed.exports or ()), *aliases}
        names |= {n for m in _EXPORT_LIST.finditer(code) for _local, n in _listed(m[1])}
        passed: list[Edge] = [(path, a, n) for a in own for n in shown(a) if n != a]
        imported: dict[str, list[tuple[str, str]]] = defaultdict(list)
        imports = parsed.imports or ()
        for imp in imports:
            target = self._target(imp.module_path, path)
            bound = [_binding(b) for b in imp.bindings]
            if imp.raw_statement.lstrip().startswith("export"):
                names |= {here for _there, here in bound} - {ALL}
                passed += [] if target is None else [(target, *b) for b in bound]
            elif target is not None:
                for there, here in bound:
                    imported[here].append((target, there))
                    passed += [(target, there, n) for n in shown(here)]
        passed += [(t, ALL, ANY) for t in self._unnamed(path, code, bool(parsed.parse_errors))]
        rest = _uncommented(without(text, (i.raw_statement for i in imports)))
        rest = _EXPORT_LIST.sub(blank, rest)
        self.names[path], self.passed[path] = names, passed
        self.known[path] = [*passed, *handed_out(path, parsed, rest, imported)]

    def _unnamed(self, path: str, code: str, in_part: bool) -> Iterable[str]:
        """The files *code* loads without saying what it takes; when the file
        parsed only *in_part* an import may be missing, so every module it names."""
        named = _ANY_MODULE.findall(code) if in_part else []
        loaded = [m["path"] for m in _LOADS.finditer(code)]
        targets = (self._target(m, path) if m else UNREAD for m in (*named, *loaded))
        return [t for t in targets if t is not None]


def _binding(b: Any) -> tuple[str, str]:
    """``(the name there, the name here)`` of one import binding."""
    # ``export * as util from`` binds ``*``, and is exported as ``util``.
    spread = b.local_name == ALL and b.exported_name not in (None, ALL)
    # Which name is the default one is not kept.
    whole = spread or b.is_module_alias or b.exported_name in (None, "default")
    return ALL if whole else b.exported_name, b.exported_name if spread else b.local_name


def _uncommented(text: str) -> str:
    return _JS_COMMENT.sub(lambda m: blank(m) if m["comment"] else m[0], text)


def _exported_as(code: str, aliases: Mapping[str, str]) -> Any:
    """The names a file's own ``export`` statements give a name of its own or
    one it imported, as a function of that name."""
    if _COMMON_JS.search(code):  # what it hands on is not read: all it requires
        return lambda _local: [ANY]
    names: dict[str, list[str]] = defaultdict(list)
    for exported, local in aliases.items():
        names[local].append(exported)
    for m in _EXPORT_LIST.finditer(code):
        for local, exported in _listed(m[1]):
            if exported not in names[local]:
                names[local].append(exported)
    return lambda local: names.get(local, [])


def _listed(names: str) -> list[tuple[str, str]]:
    """``(name here, exported name)`` of an export list's ``a, type b as c``."""
    items = [item.replace("type ", " ").split() for item in names.split(",")]
    return [(words[0], words[-1]) for words in items if words]
