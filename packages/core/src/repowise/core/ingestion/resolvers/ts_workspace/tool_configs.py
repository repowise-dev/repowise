"""Entry points named by tool configs: MDX imports, vitest globs, Grafana plugins, npm scripts.

The static TS/JS graph never sees these consumers, so without them the files
they reach would read as unreachable.
"""

from __future__ import annotations

import itertools
import posixpath
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from .scan import _get_repo_scan, _parsed_package_jsons

if TYPE_CHECKING:
    from ..context import ResolverContext


_MDX_IMPORT_RE = re.compile(
    r"""import\s+
        (?:type\s+)?
        (?:\{[^}]*\}|\*\s+as\s+\w+|\w+(?:\s*,\s*\{[^}]*\})?)
        \s+from\s+['"]([^'"]+)['"]""",
    re.VERBOSE,
)

_VITEST_INCLUDE_RE = re.compile(
    r"""include\s*:\s*\[\s*((?:['"][^'"]+['"]\s*,?\s*)+)\]""",
    re.MULTILINE,
)
_VITEST_STRING_RE = re.compile(r"""['"]([^'"]+)['"]""")


def find_mdx_import_targets(ctx: ResolverContext) -> set[str]:
    """Return repo-relative paths reached via ``import … from '...'`` in MDX files.

    The regex is deliberately narrow; anything fancier is no edge rather than a parser dependency.
    """
    if ctx.repo_path is None:
        return set()
    from ..typescript import resolve_ts_js_import

    targets: set[str] = set()
    for mdx in _get_repo_scan(ctx).mdx_files:
        try:
            text = mdx.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        try:
            rel = mdx.relative_to(ctx.repo_path).as_posix()
        except ValueError:
            continue
        for match in _MDX_IMPORT_RE.finditer(text):
            spec = match.group(1)
            # The TS resolver leaves ``..`` unflattened, so flatten it here.
            if spec.startswith("."):
                import os as _os
                joined = _os.path.normpath(_os.path.join(_os.path.dirname(rel), spec))
                joined = joined.replace("\\", "/")
                spec_for_resolve = "./" + joined
                resolved = resolve_ts_js_import(spec_for_resolve, "_root_.mdx", ctx)
            else:
                resolved = resolve_ts_js_import(spec, rel, ctx)
            if resolved is None:
                continue
            if resolved.startswith("external:"):
                continue
            targets.add(resolved)
    return targets


def _vitest_glob_to_regex(glob: str) -> re.Pattern[str]:
    """Translate a vitest/minimatch glob into a regex matching repo paths.

    ``**`` is zero or more segments, ``*`` one segment, ``?`` one non-``/``
    char, ``{a,b}`` either alternative; ``fnmatch`` would make ``foo/**/x``
    miss ``foo/x``.
    """
    return re.compile(f"^{_glob_body(glob)}$")


def _brace_end(glob: str, start: int) -> int:
    """Index of the ``}`` closing the ``{`` at *start*, or -1 when unbalanced."""
    depth = 0
    for i in range(start, len(glob)):
        if glob[i] == "{":
            depth += 1
        elif glob[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _brace_alternatives(inner: str) -> list[str]:
    """The top-level comma-separated alternatives of a brace group's text."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for c in inner:
        if c == "," and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        depth += (c == "{") - (c == "}")
        current.append(c)
    parts.append("".join(current))
    return parts


def _glob_body(glob: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(glob):
        c = glob[i]
        if c == "{" and (end := _brace_end(glob, i)) > i and "," in glob[i:end]:
            alternatives = _brace_alternatives(glob[i + 1 : end])
            out.append("(?:" + "|".join(_glob_body(alt) for alt in alternatives) + ")")
            i = end + 1
        elif c == "*":
            if i + 1 < len(glob) and glob[i + 1] == "*":
                # Consume a trailing ``/`` so ``foo/**/bar`` matches ``foo/bar``.
                i += 2
                if i < len(glob) and glob[i] == "/":
                    out.append("(?:.*/)?")
                    i += 1
                else:
                    out.append(".*")
            else:
                out.append("[^/]*")
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c in ".+()|^$[]{}\\":
            out.append("\\" + c)
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _glob_matches(regex: re.Pattern[str], path_set: set[str]) -> set[str]:
    return {candidate for candidate in path_set if regex.match(candidate)}


def _vitest_include_globs(text: str) -> Iterator[str]:
    """Every string inside a vitest config's ``include: [...]`` lists."""
    for inc_match in _VITEST_INCLUDE_RE.finditer(text):
        for str_match in _VITEST_STRING_RE.finditer(inc_match.group(1)):
            yield str_match.group(1)


def _vitest_glob_targets(cfg_dir: Path, glob_pat: str, ctx: ResolverContext) -> set[str]:
    base = (cfg_dir / glob_pat).as_posix()
    try:
        rel_glob = Path(base).relative_to(ctx.repo_path).as_posix()
    except ValueError:
        return set()
    return _glob_matches(_vitest_glob_to_regex(rel_glob), ctx.path_set)


def find_vitest_include_targets(ctx: ResolverContext) -> set[str]:
    """Return repo-relative source files matching vitest ``include`` globs."""
    if ctx.repo_path is None:
        return set()

    targets: set[str] = set()
    for cfg in _get_repo_scan(ctx).vitest_configs:
        try:
            text = cfg.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for glob_pat in _vitest_include_globs(text):
            targets |= _vitest_glob_targets(cfg.parent, glob_pat, ctx)
    return targets


_GRAFANA_ENTRY_EXTS: tuple[str, ...] = (
    ".ts", ".tsx", ".js", ".jsx",
)


def find_grafana_plugin_targets(ctx: ResolverContext) -> set[str]:
    """Grafana plugin entries: ``module.*`` beside ``plugin.json`` or in its ``src/``."""
    if ctx.repo_path is None:
        return set()

    targets: set[str] = set()
    for plugin_file in _get_repo_scan(ctx).plugin_jsons:
        try:
            rel_dir = plugin_file.parent.relative_to(ctx.repo_path).as_posix()
        except ValueError:
            continue

        dir_prefix = "" if rel_dir == "." else f"{rel_dir}/"
        candidate_prefixes = (dir_prefix, f"{dir_prefix}src/")

        for prefix in candidate_prefixes:
            for ext in _GRAFANA_ENTRY_EXTS:
                candidate = f"{prefix}module{ext}"
                if candidate in ctx.path_set:
                    targets.add(candidate)

    return targets


_NPM_SCRIPT_SOURCE_EXTS: tuple[str, ...] = (
    ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts",
)

_NPM_SCRIPT_RUNNERS: frozenset[str] = frozenset({
    "tsx", "ts-node", "ts-node-esm", "vite-node", "swc-node",
    "node", "deno", "bun",
    "esbuild", "rollup", "vite", "webpack",
})

# Directories of maintained scripts run with runtime CLI arguments (benches, examples, demos).
_EXPERIMENT_DIR_NAMES: frozenset[str] = frozenset({
    "bench", "benches", "benchmark", "benchmarks",
    "treeshake", "treeshaking",
    "example", "examples",
    "demo", "demos",
    "sample", "samples",
    "playground", "playgrounds",
    "scratch",
    "scripts",
})


def _iter_script_tokens(script: str) -> list[str]:
    """Split a script command on whitespace and shell separators; quotes are stripped, not honoured."""
    cleaned = re.sub(r"&&|\|\||;|\|", " ", script)
    return [tok.strip("'\"") for tok in cleaned.split() if tok.strip("'\"")]


# Tools that read the files they are given and never run them: linters,
# formatters, type checkers, spell checkers. ``eslint src/`` names every file in
# ``src/``, which says the files are linted, not that anything loads them, and
# rooting them all hid every orphan under the directory from dead code.
_READ_ONLY_SCRIPT_TOOLS: frozenset[str] = frozenset({
    "eslint", "prettier", "stylelint", "biome", "oxlint", "dprint", "tslint",
    "xo", "standard", "tsc", "vue-tsc", "svelte-check", "cspell", "markdownlint",
    "markdownlint-cli2", "jscpd",
})

# Words that launch the tool named after them (``npx eslint``, ``pnpm exec``).
_SCRIPT_LAUNCHERS: frozenset[str] = frozenset({
    "npx", "pnpx", "bunx", "yarn", "pnpm", "npm", "exec", "dlx", "cross-env",
})

_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


#: Flags of a read-only tool whose value is a file the tool loads and runs.
_LOADED_FILE_FLAGS: frozenset[str] = frozenset({"--config", "-c", "--plugin"})

_COMMAND_SEPARATOR_RE = re.compile(r"&&|\|\||;|\||&")


def _executing_script_tokens(script: str) -> list[str]:
    """Tokens of the commands in *script* that may run the files they name.

    A command whose tool only reads its arguments (:data:`_READ_ONLY_SCRIPT_TOOLS`)
    contributes only the files it loads (``--config``, ``--plugin``); every other
    command contributes all its tokens.
    """
    tokens: list[str] = []
    for command in _COMMAND_SEPARATOR_RE.split(script):
        words = _iter_script_tokens(command)
        tool = next(
            (
                w
                for w in words
                if w not in _SCRIPT_LAUNCHERS
                and not w.startswith("-")
                and not _ENV_ASSIGNMENT_RE.match(w)
            ),
            "",
        )
        # ``eslint@9`` and ``@biomejs/biome@1`` name the tool with a version.
        name = posixpath.basename(tool)
        name = name[:1] + name[1:].split("@", 1)[0]
        if name not in _READ_ONLY_SCRIPT_TOOLS:
            tokens.extend(words)
            continue
        tokens.extend(
            value for flag, value in itertools.pairwise(words) if flag in _LOADED_FILE_FLAGS
        )
    return tokens


# Bare directory tokens (``node --test tests``, ``vitest run runtime-tests``).
_SCRIPT_DIR_TOKENS: frozenset[str] = frozenset({
    "src", "lib", "app", "test", "tests", "scripts",
    "benchmarks", "perf-measures", "runtime-tests", "build",
    "examples",
})


def _is_script_source(path: str) -> bool:
    return path.lower().endswith(_NPM_SCRIPT_SOURCE_EXTS)


def _source_files(files: list[str] | None) -> Iterator[str]:
    return (f for f in files or () if _is_script_source(f))


def _dirs_in_repo(path_set: set[str]) -> dict[str, list[str]]:
    """``{directory: files anywhere under it}`` for every directory in *path_set*."""
    dirs_in_repo: dict[str, list[str]] = {}
    for p in path_set:
        idx = 0
        while True:
            slash = p.find("/", idx)
            if slash == -1:
                break
            dirs_in_repo.setdefault(p[:slash], []).append(p)
            idx = slash + 1
    return dirs_in_repo


def _normalize_script_path(candidate: str) -> str:
    """Normalise ``a/./b`` and ``a/../b`` segments."""
    parts: list[str] = []
    for seg in candidate.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
            continue
        parts.append(seg)
    return "/".join(parts)


def _source_token_targets(token: str, pkg_prefix: str, path_set: set[str]) -> tuple[str, ...]:
    candidate = (pkg_prefix + token).lstrip("./")
    candidate = re.sub(r"\\", "/", candidate)
    norm = _normalize_script_path(candidate)
    return (norm,) if norm in path_set else ()


def _glob_token_targets(token: str, pkg_prefix: str, path_set: set[str]) -> set[str]:
    rel_glob = (pkg_prefix + token).lstrip("./")
    if rel_glob.startswith("./"):
        rel_glob = rel_glob[2:]
    try:
        regex = _vitest_glob_to_regex(rel_glob)
    except re.error:
        return set()
    return _glob_matches(regex, path_set)


def _script_token_targets(
    token: str, pkg_prefix: str, dirs_in_repo: dict[str, list[str]], path_set: set[str]
) -> Iterable[str]:
    """Source files one script token names, or nothing."""
    if not token or token.startswith("-"):
        return ()
    has_glob = "*" in token or "?" in token
    if _is_script_source(token) and not has_glob:
        return _source_token_targets(token, pkg_prefix, path_set)
    # A glob needs a slash, so runner names and flags are never expanded.
    if has_glob and "/" in token:
        return _glob_token_targets(token, pkg_prefix, path_set)
    if "/" not in token and token in _SCRIPT_DIR_TOKENS:
        return _source_files(dirs_in_repo.get((pkg_prefix + token).rstrip("/")))
    return ()


def _package_script_targets(
    pkg_rel: str, data: dict, dirs_in_repo: dict[str, list[str]], path_set: set[str]
) -> set[str]:
    """Source files one ``package.json``'s ``scripts`` reach."""
    scripts = data.get("scripts") or {}
    if not isinstance(scripts, dict):
        return set()
    pkg_prefix = "" if pkg_rel in ("", ".") else f"{pkg_rel}/"
    targets: set[str] = set()

    if posixpath.basename(pkg_rel).lower() in _EXPERIMENT_DIR_NAMES:
        targets.update(_source_files(dirs_in_repo.get(pkg_rel) if pkg_rel else None))

    for command in scripts.values():
        if not isinstance(command, str):
            continue
        for token in _executing_script_tokens(command):
            targets.update(_script_token_targets(token, pkg_prefix, dirs_in_repo, path_set))
    return targets


def _experiment_dir_targets(dirs_in_repo: dict[str, list[str]]) -> Iterator[str]:
    for dir_rel, files in dirs_in_repo.items():
        if dir_rel.rsplit("/", 1)[-1].lower() in _EXPERIMENT_DIR_NAMES:
            yield from _source_files(files)


def find_npm_script_entry_targets(ctx: ResolverContext) -> set[str]:
    """Return repo-relative source files ``package.json`` scripts reach.

    Covers source paths (``tsx bench/x.ts``), glob arguments (``"src/**/*.ts"``),
    bare directory tokens, and every source file under an experiment directory.
    Arguments of a linter, formatter or type checker do not count: those tools
    read files, they never load them.
    """
    if ctx.repo_path is None:
        return set()

    path_set = ctx.path_set
    dirs_in_repo = _dirs_in_repo(path_set)
    targets: set[str] = set()
    for pkg_rel, data in _parsed_package_jsons(ctx):
        targets |= _package_script_targets(pkg_rel, data, dirs_in_repo, path_set)

    # Experiment directories nested anywhere, with or without their own package.json.
    targets.update(_experiment_dir_targets(dirs_in_repo))
    return targets
