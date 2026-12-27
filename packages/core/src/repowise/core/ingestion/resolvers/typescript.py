"""TypeScript / JavaScript import resolution."""

from __future__ import annotations

import posixpath
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from ..tsconfig_resolver import source_names_of_written
from .context import ResolverContext
from .lwc import lwc_bundle_dir, resolve_lwc_module
from .nuxt import resolve_nuxt_alias
from .subpath_imports import resolve_subpath_import
from .svelte_kit import resolve_lib_alias
from .ts_workspace import _vitest_glob_to_regex, resolve_via_workspaces

if TYPE_CHECKING:
    from tree_sitter import Node

    from ..models import GlobImport

# Metro (React Native) platform extensions, in sorted order so the candidates
# generated from them are deterministic.
PLATFORM_SEGMENTS: tuple[str, ...] = ("android", "ios", "native", "web")
_PLATFORM_FILE_EXTS: tuple[str, ...] = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx")
_PLATFORM_SUFFIXES: tuple[str, ...] = tuple(
    f".{platform}{ext}" for platform in PLATFORM_SEGMENTS for ext in _PLATFORM_FILE_EXTS
)


_MODULE_EXTS: tuple[str, ...] = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx")
_SFC_EXTS: tuple[str, ...] = (".vue", ".svelte", ".astro")
# What a specifier may leave out, in probe order: the extension (``./Foo`` is
# ``Foo.vue``), then the directory index.
_PROBED = (*_MODULE_EXTS, *(f"/index{ext}" for ext in _MODULE_EXTS))
_PROBED_WITH_SFC = (*_PROBED, *_SFC_EXTS, *(f"/index{ext}" for ext in _SFC_EXTS))


def detect_platform_files(paths: Iterable[str]) -> bool:
    """True when any path is a Metro platform file (``Button.ios.tsx``).

    Computed once where the :class:`ResolverContext` is built, like
    ``has_sfc_files``, so a repository without platform files never pays for
    (or is changed by) the platform probing in :func:`resolve_ts_js_import_all`.
    """
    return any(p.endswith(_PLATFORM_SUFFIXES) for p in paths)


def _without_query(module_path: str, importer_path: str, ctx: ResolverContext) -> str:
    """The specifier without a bundler query: ``./kit.js?raw`` is ``./kit.js``.

    Vite takes ``?raw``, ``?url``, ``?inline`` or ``?worker`` (and webpack a
    resource query) after a module path to load the same file another way, as
    text, a URL or a worker; the file imported is still the one before the
    ``?``, as the Astro and HTML resolvers already read it. A test that imports
    the script it runs as text then pairs with that script. A ``#`` stays: it
    starts a Node subpath import.

    Webpack's inline loaders come before the path, each ending in ``!``
    (``raw-loader!./kit.js``, ``!!style-loader!css-loader?modules!./a.css``):
    the file is what follows the last ``!``, and is cut out first because a
    loader may carry a query of its own. A ``!`` is also legal in a file
    name, so a specifier that names a file in the repository as written is
    kept whole, whether relative (``./components/Oops!.tsx``) or through an
    alias, subpath import or workspace package (``@/components/Oops!.tsx``).
    A loader given by a relative path (``./my-loader!./kit.js``) names no
    file as written, and is cut.
    """
    _, bang, resource = module_path.rpartition("!")
    if bang and resource:
        whole = _strip_query(module_path)
        if _resolve_in_repo(whole, importer_path, ctx) is None:
            module_path = resource
    return _strip_query(module_path)


def _strip_query(module_path: str) -> str:
    head, sep, _ = module_path.partition("?")
    return head if sep and head else module_path


def _resolve_relative(module_path: str, importer_path: str, ctx: ResolverContext) -> str | None:
    """Resolve a relative specifier (``./x``, ``../x``) to a file in the repository."""
    importer_dir = Path(importer_path).parent
    # Join + normalize via posixpath so ``../../helper/html`` collapses
    # against the importer's directory. ``pathlib`` doesn't normalize
    # ``..`` segments unless the path exists on disk; without this
    # step, every cross-directory relative import silently fails to
    # resolve and reads as an external dep.
    base_posix = posixpath.normpath(posixpath.join(importer_dir.as_posix(), module_path))
    if base_posix in ctx.path_set:
        return base_posix
    for ext in _PROBED_WITH_SFC if ctx.has_sfc_files else _PROBED:
        candidate = base_posix + ext
        if candidate in ctx.path_set:
            return candidate
    # An extension the compiler emits names the source file
    # (``./foo.js`` is ``./foo.ts``): the one rule of the alias resolver.
    for candidate in source_names_of_written(base_posix):
        if candidate in ctx.path_set:
            return candidate
    return None


def resolve_ts_js_import(module_path: str, importer_path: str, ctx: ResolverContext) -> str | None:
    """Resolve a TypeScript or JavaScript import to a repo-relative file path."""
    module_path = _without_query(module_path, importer_path, ctx)
    resolved = _resolve_in_repo(module_path, importer_path, ctx)
    if resolved is not None or module_path.startswith("."):
        return resolved

    # Fallback: external npm package.
    return ctx.add_external_node(module_path)


def _resolve_in_repo(module_path: str, importer_path: str, ctx: ResolverContext) -> str | None:
    """The file in the repository a specifier names, or ``None`` when it names none."""
    if module_path.startswith("."):
        return _resolve_relative(module_path, importer_path, ctx)

    # LWC ``c/fooBar``, only from inside an ``lwc/<bundle>/`` folder.
    if lwc_bundle_dir(importer_path) is not None:
        lwc_resolved = resolve_lwc_module(module_path, importer_path, ctx)
        if lwc_resolved is not None:
            return lwc_resolved

    # Node.js subpath imports (``#lib/...`` via package.json "imports").
    subpath_resolved = resolve_subpath_import(module_path, importer_path, ctx)
    if subpath_resolved is not None:
        return subpath_resolved

    # SvelteKit's $lib alias. Checked before tsconfig because the tsconfig
    # that declares it (.svelte-kit/tsconfig.json) is generated and gitignored,
    # so it is virtually never present in an indexed checkout.
    lib_resolved = resolve_lib_alias(module_path, importer_path, ctx)
    if lib_resolved is not None:
        return lib_resolved

    # Non-relative: try tsconfig path-alias resolution first.
    importer_abs = str(ctx.repo_path / importer_path) if ctx.repo_path else importer_path
    if ctx.tsconfig_resolver is not None:
        alias_resolved = ctx.tsconfig_resolver.resolve(module_path, importer_abs)
        if alias_resolved is not None:
            return alias_resolved

    # Nuxt's ``~/`` / ``@/`` aliases, declared only in the generated and
    # gitignored ``.nuxt/tsconfig.json``. After tsconfig, so paths a repo does
    # check in keep the last word.
    nuxt_resolved = resolve_nuxt_alias(module_path, importer_path, ctx)
    if nuxt_resolved is not None:
        return nuxt_resolved

    # ``@/`` with no alias declared for it: the package's ``src/``, after Nuxt,
    # whose ``@/`` is its source directory.
    if ctx.tsconfig_resolver is not None and module_path.startswith("@/"):
        src_resolved = ctx.tsconfig_resolver.resolve_src_alias(module_path, importer_abs)
        if src_resolved is not None:
            return src_resolved

    # Workspace package (npm/yarn/pnpm ``workspaces``): turn ``@myorg/foo``
    # into the sibling package's entry point rather than an external node.
    return resolve_via_workspaces(module_path, ctx)


def resolve_ts_js_import_all(
    module_path: str, importer_path: str, ctx: ResolverContext
) -> tuple[str, ...]:
    """Resolve a TS/JS import to every file it can mean, plain file first.

    Metro resolves ``./Button`` to ``Button.ios.tsx`` on iOS and
    ``Button.android.tsx`` on Android, and ``./haptics`` to ``haptics.native.ts``
    ahead of ``haptics.ts``. The importer depends on all of them, so each gets
    an edge. The result is the single-target resolution (if any) followed by the
    platform files in sorted order, which keeps ``imp.resolved_file`` the plain
    file whenever there is one.

    Only relative specifiers in a repository that has platform files are
    expanded (``ctx.has_platform_files``); everything else is exactly
    :func:`resolve_ts_js_import`.
    """
    module_path = _without_query(module_path, importer_path, ctx)
    single = resolve_ts_js_import(module_path, importer_path, ctx)
    targets: list[str] = [single] if single else []
    if not ctx.has_platform_files or not module_path.startswith("."):
        return tuple(targets)

    base_posix = posixpath.normpath(
        posixpath.join(Path(importer_path).parent.as_posix(), module_path)
    )
    platform_targets: set[str] = set()
    for platform in PLATFORM_SEGMENTS:
        for ext in _PLATFORM_FILE_EXTS:
            for stem in (base_posix, f"{base_posix}/index"):
                candidate = f"{stem}.{platform}{ext}"
                if candidate in ctx.path_set:
                    platform_targets.add(candidate)
    platform_targets.discard(single or "")
    targets.extend(sorted(platform_targets))
    return tuple(targets)


_GLOB_CHARS = frozenset("*?[{")
_VITE_CONFIG_EXTS = ("js", "mjs", "ts", "cjs", "mts", "cts")


def resolve_ts_js_glob(
    patterns: tuple[str, ...], importer_path: str, ctx: ResolverContext
) -> tuple[str, ...]:
    """Every indexed file a Vite ``import.meta.glob`` call loads, sorted.

    Follows Vite's reading of each pattern: ``./`` and ``../`` from the
    importer's directory, ``**`` anywhere in the repository, anything else
    through the same aliases an import takes (tsconfig ``paths``, Nuxt ``~/``,
    SvelteKit ``$lib``, ``#`` subpath imports, workspace packages). A ``!``
    pattern removes what it matches. Vite never loads the importer itself.

    Only files in ``ctx.path_set`` match, so excluded and unindexed files get
    no edge. A ``/``-rooted pattern starts at the Vite root, inferred from the
    nearest Vite config, package manifest or repository root.
    """
    matched: set[str] = set()
    removed: set[str] = set()
    vite_root = (
        _vite_root(importer_path, ctx.repo_path)
        if any(pattern.startswith(("/", "!/")) for pattern in patterns)
        else None
    )
    for pattern in patterns:
        negated = pattern.startswith("!")
        files = _glob_files(pattern[1:] if negated else pattern, importer_path, ctx, vite_root)
        (removed if negated else matched).update(files)
    matched -= removed
    matched.discard(importer_path)
    return tuple(sorted(matched))


def resolve_template_path(
    imp: GlobImport, importer_path: str, ctx: ResolverContext
) -> tuple[str, ...]:
    """Every indexed file a template path may load, sorted.

    The path is read each way an import may spell a file: as written, without
    its extension, and with the one the compiler emits.
    """
    exts = "{" + ",".join(_MODULE_EXTS + _SFC_EXTS) + "}"
    globs: list[str] = []
    for pattern in imp.glob_patterns:
        globs += (pattern, f"{pattern}/index{exts}", *source_names_of_written(pattern))
        if not pattern.endswith("*"):
            globs.append(f"{pattern}{exts}")
    return resolve_ts_js_glob(tuple(globs), importer_path, ctx)


def _glob_files(
    pattern: str, importer_path: str, ctx: ResolverContext, vite_root: str | None
) -> set[str]:
    if pattern.startswith("**"):
        return _regex_matches(pattern, ctx)
    if pattern.startswith(("./", "../")):
        joined = posixpath.normpath(posixpath.join(posixpath.dirname(importer_path), pattern))
        return set() if joined.startswith("../") else _regex_matches(joined, ctx)
    if pattern.startswith("/"):
        return _vite_root_glob_files(pattern, vite_root, ctx)
    if not pattern:
        return set()
    return _alias_glob_files(pattern, importer_path, ctx)


def _vite_root_glob_files(pattern: str, root: str | None, ctx: ResolverContext) -> set[str]:
    root_glob = posixpath.normpath(pattern.lstrip("/"))
    if root is None or root_glob == ".." or root_glob.startswith("../"):
        return set()
    if root == ".":
        return _regex_matches(root_glob, ctx)
    prefix = f"{root}/"
    regex = _vitest_glob_to_regex(root_glob)
    return {
        path for path in ctx.path_set if path.startswith(prefix) and regex.match(path[len(prefix) :])
    }


def _vite_root(importer_path: str, repo_path: Path | None) -> str | None:
    """Repo-relative Vite root, or None when the configured root is computed or outside the repo."""
    if repo_path is None:
        return "."
    package_dir: Path | None = None
    for parent in Path(importer_path).parents:
        directory = repo_path / parent
        config = _vite_config_in(directory)
        if config is not None:
            return _configured_vite_root(config, parent, repo_path)
        if package_dir is None and (directory / "package.json").is_file():
            package_dir = parent
    return (package_dir or Path(".")).as_posix()


def _vite_config_in(directory: Path) -> Path | None:
    """The ``vite.config.*`` file in *directory*, if there is one."""
    for ext in _VITE_CONFIG_EXTS:
        config = directory / f"vite.config.{ext}"
        if config.is_file():
            return config
    return None


def _configured_vite_root(config: Path, config_dir: Path, repo_path: Path) -> str | None:
    """The repo-relative root *config* sets; its own directory when it sets none.

    A ``root`` that is not a plain string, or a config whose shape is not read,
    is unknown, so it gives None.
    """
    found, root = _literal_vite_root(config)
    if not found:
        return config_dir.as_posix()
    if root is None:
        return None
    try:
        return (config.parent / root).resolve().relative_to(repo_path.resolve()).as_posix()
    except (OSError, RuntimeError, ValueError):
        return None


def _literal_vite_root(config: Path) -> tuple[bool, str | None]:
    """Whether a Vite config object sets a top-level ``root``, and its value when literal.

    The config is parsed, never executed.
    """
    from tree_sitter import Parser

    from ..parser import _get_language

    try:
        source = config.read_bytes()
    except OSError:
        return False, None
    language = _get_language("typescript" if config.suffix.endswith("ts") else "javascript")
    if language is None:
        return False, None
    for statement in Parser(language).parse(source).root_node.named_children:
        value = _exported_value(statement)
        if value is None:
            continue
        config_object = _config_object(value)
        if config_object is None:
            # An exported identifier, a block-bodied function or another call.
            return True, None
        found, root = _root_property(config_object)
        if found:
            return True, root
    return False, None


def _config_object(value: Node) -> Node | None:
    """The object literal an exported config is, or None when its shape is not read.

    Reads through ``defineConfig(...)`` and an arrow function's expression body.
    """
    if value.type == "call_expression":
        value = _define_config_argument(value)
    if value is not None and value.type == "arrow_function":
        value = _arrow_expression_body(value)
    return value if value is not None and value.type == "object" else None


def _arrow_expression_body(function: Node) -> Node | None:
    """The body of an arrow function without its parentheses; a block body as is."""
    body = function.child_by_field_name("body")
    while body is not None and body.type == "parenthesized_expression":
        body = body.named_child(0)
    return body


def _exported_value(statement: Node) -> Node | None:
    """What ``export default ...`` or ``module.exports = ...`` exports."""
    if statement.type == "export_statement":
        return statement.child_by_field_name("value")
    if statement.type != "expression_statement":
        return None
    expression = statement.named_child(0)
    if expression is None or expression.type != "assignment_expression":
        return None
    left = expression.child_by_field_name("left")
    if left is None or left.text != b"module.exports":
        return None
    return expression.child_by_field_name("right")


def _define_config_argument(call: Node) -> Node | None:
    """The first argument of ``defineConfig(...)``; any other call is returned as is."""
    function = call.child_by_field_name("function")
    arguments = call.child_by_field_name("arguments")
    if function is None or function.text != b"defineConfig" or arguments is None:
        return call
    return next((arg for arg in arguments.named_children if arg.type != "comment"), None)


def _root_property(config_object: Node) -> tuple[bool, str | None]:
    """Whether *config_object* sets ``root``, and its value when it is a plain string.

    A shorthand ``{ root }`` takes its value from a variable, so the value is unknown.
    """
    for child in reversed(config_object.named_children):
        if child.type == "shorthand_property_identifier" and child.text == b"root":
            return True, None
        key = child.child_by_field_name("key")
        if key is not None and (key.text or b"").strip(b"\"'") == b"root":
            return True, _plain_string(child.child_by_field_name("value"))
    return False, None


def _plain_string(node: Node | None) -> str | None:
    """The text of a string literal without substitutions, else None."""
    if node is None or node.type not in {"string", "template_string"}:
        return None
    if any(child.type == "template_substitution" for child in node.named_children):
        return None
    return (node.text or b"")[1:-1].decode("utf-8", errors="replace")


def _regex_matches(repo_glob: str, ctx: ResolverContext) -> set[str]:
    regex = _vitest_glob_to_regex(repo_glob)
    return {path for path in ctx.path_set if regex.match(path)}


def _alias_glob_files(pattern: str, importer_path: str, ctx: ResolverContext) -> set[str]:
    """Files an alias-rooted glob (``@/pages/*.vue``) matches.

    The alias part is the static directory before the first wildcard. A file
    matches when its path ends in a part the wildcard tail matches and the
    importer, writing ``<static dir>/<that part>``, resolves to it, so every
    alias an import understands applies, with nothing re-implemented here.
    """
    first_wild = min((i for i, c in enumerate(pattern) if c in _GLOB_CHARS), default=-1)
    if first_wild < 0:
        hit = _resolve_in_repo(pattern, importer_path, ctx)
        return {hit} if hit else set()
    static, slash, _ = pattern[:first_wild].rpartition("/")
    if not slash:
        return set()
    tail = pattern[len(static) + 1 :]
    tail_regex = _vitest_glob_to_regex(tail)
    # A tail without ``**`` spans a fixed number of segments, so each path has
    # one candidate split; with ``**`` every split is tried.
    fixed = None if "**" in tail else tail.count("/") + 1
    hits: set[str] = set()
    # Folders the static directory does not name, by extension, as a package's
    # ``exports`` can open one kind of file. A file that resolves nowhere rules
    # out its like in the folder; one that resolves to a namesake does not.
    unnamed: set[tuple[str, str]] = set()
    for path in ctx.path_set:
        parts = path.split("/")
        starts = range(1, len(parts)) if fixed is None else (len(parts) - fixed,)
        for start in starts:
            if start < 1:
                continue
            rest = "/".join(parts[start:])
            kind = ("/".join(parts[:start]), posixpath.splitext(rest)[1])
            if kind in unnamed or not tail_regex.match(rest):
                continue
            found = _resolve_in_repo(f"{static}/{rest}", importer_path, ctx)
            if found == path:
                hits.add(path)
                break
            if found is None:
                unnamed.add(kind)
    return hits
