"""Grammar loading, query compilation and the tree-sitter parse itself."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from types import ModuleType

import structlog
from tree_sitter import Language, Node, Parser

from repowise.core.platform.offline import is_offline, require_online

from ..language_configs import LANGUAGE_CONFIGS
from ..languages.registry import REGISTRY as _LANG_REGISTRY
from ..parser_helpers import _collect_error_nodes

# One logger for the whole package, under the package's public name.
log = structlog.get_logger("repowise.core.ingestion.parser")

QUERIES_DIR = Path(__file__).parent.parent / "queries"


@cache
def _compile_query(lang: str, grammar_tag: str | None = None) -> tuple[object | None, str | None]:
    """Compile and return (Query, None), (None, error_str), or (Query, what it
    left out) when the grammar rejects some patterns.

    Cached process-wide so preflight and parsing workers never recompile the same query.
    """
    grammar = grammar_tag or lang
    language = _get_language(grammar)
    if language is None:
        return None, None

    # The spec names the query file, so a language can reuse another's
    # queries wholesale (svelte -> typescript.scm). Every other spec declares
    # ``<tag>.scm``, which is what the default preserves.
    query_lang = (
        "typescript" if grammar_tag in ("typescript", "tsx") and lang == "javascript" else lang
    )
    spec = _LANG_REGISTRY.get(query_lang)
    scm_name = (spec.scm_file if spec and spec.scm_file else None) or f"{query_lang}.scm"
    scm_path = QUERIES_DIR / scm_name
    if not scm_path.exists():
        log.debug("No .scm query file found", language=lang, path=str(scm_path))
        return None, None

    scm_text = scm_path.read_text(encoding="utf-8")
    # Grammar-variant-specific additions (e.g. JSX node captures that are
    # only valid against the ``tsx`` grammar but not the plain ``typescript``
    # one). Appended to the base SCM only when the variant scm file exists.
    if grammar_tag and grammar_tag != query_lang:
        extra_scm = QUERIES_DIR / f"{grammar_tag}.scm"
        if extra_scm.exists():
            scm_text = scm_text + "\n" + extra_scm.read_text(encoding="utf-8")
    from tree_sitter import Query  # type: ignore[attr-defined]

    try:
        return Query(language, _copy(scm_text)), None
    except Exception as exc:
        return _compile_accepted_patterns(Query, language, scm_text, str(exc))


def _copy(text: str) -> str:
    """A new string with *text*'s value.

    ``Query`` writes NULs over the newlines of a source it fails to compile,
    so a text that is read again afterwards is never handed to it.
    """
    return text.encode("utf-8").decode("utf-8")


def _compile_accepted_patterns(
    query_type: type, language: Language, scm_text: str, error: str
) -> tuple[object | None, str]:
    """The query without the patterns *language* rejects, and what was dropped.

    A grammar release can rename or remove a node type (tree-sitter-c-sharp
    0.25 removed ``tuple_pattern``), and one unknown node fails the whole
    query, which would leave every file of the language with no symbols. Each
    top-level pattern is compiled alone and only the rejected ones are left
    out, so the language keeps everything else. A rejected pattern raises
    ``QueryError``, a ``ValueError``.
    """
    patterns = _top_level_patterns(scm_text)
    kept: list[str] = []
    dropped: list[str] = []
    for pattern in patterns:
        try:
            query_type(language, _copy(pattern))
        except ValueError:
            dropped.append(" ".join(pattern.split())[:120])
        else:
            kept.append(pattern)
    if not kept or not dropped:
        return None, error
    try:
        query = query_type(language, _copy("\n".join(kept)))
    except ValueError:
        return None, error
    return query, f"dropped {len(dropped)} pattern(s) the grammar rejects: " + "; ".join(dropped)


def _is_bare_wildcard(scm_text: str, index: int) -> bool:
    """Whether the ``_`` at *index* is a wildcard pattern, not part of a capture name."""
    before = scm_text[index - 1] if index else " "
    after = scm_text[index + 1 : index + 2] or " "
    return before.isspace() and not (after.isalnum() or after in "_-.")


@cache
def parser_dependency_versions() -> str:
    """Installed tree-sitter bindings, grammar wheels and sqlglot, with versions.

    Their release changes what a file parses to, so caches of parse output key
    on it. A distribution whose metadata cannot be read is skipped.
    """
    from importlib.metadata import distributions

    rows: set[tuple[str, str]] = set()
    for dist in distributions():
        try:
            name = (dist.metadata["Name"] or "").lower().replace("_", "-")
            version = dist.version
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if name.startswith(_PARSER_DEPENDENCY_PREFIXES):
            rows.add((name, version))
    return repr(sorted(rows))


#: Distributions that decide what a file parses to.
_PARSER_DEPENDENCY_PREFIXES: tuple[str, ...] = ("tree-sitter", "repowise-grammars", "sqlglot")


def _top_level_patterns(scm_text: str) -> list[str]:
    """Each top-level pattern of a query, with the captures and quantifiers after it.

    A pattern opens with ``(``, ``[``, a quoted token (``"+" @operator``) or the
    ``_`` wildcard at depth 0 and runs to the next one. Comments (``;``) are skipped and a
    bracket inside a string does not count.
    """
    starts: list[int] = []
    depth = 0
    index = 0
    while index < len(scm_text):
        char = scm_text[index]
        if char == ";":
            end = scm_text.find("\n", index)
            index = len(scm_text) if end < 0 else end
            continue
        if char == '"':
            if depth == 0:
                starts.append(index)
            index += 1
            while index < len(scm_text) and scm_text[index] != '"':
                index += 2 if scm_text[index] == "\\" else 1
        elif char in "([" or (char == "_" and depth == 0 and _is_bare_wildcard(scm_text, index)):
            if depth == 0:
                starts.append(index)
            depth += char != "_"
        elif char in ")]":
            depth -= 1
        index += 1
    return [scm_text[a:b] for a, b in zip(starts, [*starts[1:], len(scm_text)], strict=True)]


@cache
def _load_compiled_query(lang: str, grammar_tag: str | None = None) -> object | None:
    """Process-wide cache of compiled tree-sitter Query objects.

    Compiling `.scm` queries is non-trivial; in process-pool parsing each worker
    would otherwise recompile per file. ``grammar_tag`` may differ from
    ``lang`` when a language reuses another's grammar at a different
    variant — e.g. ``.tsx`` files reuse ``typescript.scm`` but must bind
    to the JSX-aware ``tsx`` grammar so React components don't drown in
    ERROR nodes.
    """
    query, err = _compile_query(lang, grammar_tag)
    if err is not None and query is None:
        log.warning("Failed to compile query", language=lang, error=err)
    elif err is not None:
        log.warning("Compiled query without patterns the grammar rejects", language=lang, error=err)
    return query


# Languages that intentionally have no AST parser.  Derived from the
# centralised LanguageRegistry — only non-code passthrough languages are
# included (not the extra git-blame-only languages).

# Excludes "openapi" (handled by special_handlers) and "unknown".
_PASSTHROUGH_LANGUAGES: frozenset[str] = _LANG_REGISTRY.unparseable_data_languages()


# ---------------------------------------------------------------------------
# Language registry — maps language tag → tree-sitter Language object
# ---------------------------------------------------------------------------


# Downloads its grammars on first use rather than shipping them in a wheel.
_RUNTIME_DOWNLOAD_PACKAGE = "tree_sitter_language_pack"
# A pre-staged language-pack cache, for machines with no network.
GRAMMAR_DIR_ENV = "REPOWISE_GRAMMAR_DIR"
# Runtime grammars with no file language of their own, mapped to the languages
# whose files are read with them: Apex re-parses queries passed as string
# literals (``Database.query``, ``Search.query``) with them, and
# ``.soql`` files are read with the SOQL grammar.
EMBEDDED_RUNTIME_GRAMMARS: dict[str, tuple[str, ...]] = {
    "soql": ("apex", "soql"),
    "sosl": ("apex",),
}

# A transient download failure (5xx, timeout, reset) is tried this many times
# in all, about 3s of backoff, before the language is given up for the process.
# Only the parent's preflight retries: by the time the parse workers start it has
# either cached the grammar on disk or given up, so a worker tries once.
_DOWNLOAD_ATTEMPTS = 3
_DOWNLOAD_BACKOFF_S = 1.0
# "http status: 504" in the pack's DownloadError text; a 4xx other than these
# will fail the same way on every attempt.
_HTTP_STATUS = re.compile(r"status:?\s*(\d{3})", re.IGNORECASE)
_RETRYABLE_4XX = frozenset({408, 429})
# Local io failures that no retry fixes.
_LOCAL_IO_ERROR = re.compile(r"permission denied|read-only|no (?:storage|space)|quota", re.I)


def _is_transient_download_error(pack: object, exc: BaseException) -> bool:
    """A network failure worth another attempt: not a 4xx, not a load error."""
    if not isinstance(exc, getattr(pack, "DownloadError", ())):
        return False
    status = _HTTP_STATUS.search(str(exc))
    if status is None:
        # Connection reset, timeout, refused; not a full or read-only disk.
        return _LOCAL_IO_ERROR.search(str(exc)) is None
    code = int(status.group(1))
    return code >= 500 or code in _RETRYABLE_4XX


def _download_with_retry(
    pack: object, loader: str, *args: object, attempts: int = _DOWNLOAD_ATTEMPTS
) -> object:
    """``pack.<loader>(*args)``, retrying transient download failures with backoff."""
    if attempts <= 1:
        return getattr(pack, loader)(*args)
    from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

    retrying = Retrying(
        stop=stop_after_attempt(attempts),
        wait=wait_exponential(multiplier=_DOWNLOAD_BACKOFF_S, max=2 * _DOWNLOAD_BACKOFF_S),
        retry=retry_if_exception(lambda exc: _is_transient_download_error(pack, exc)),
        reraise=True,
    )
    return retrying(getattr(pack, loader), *args)


def runtime_grammar_warning(tag: str, reason: str, files: int) -> str:
    """The one line a run shows for a runtime grammar that would not load."""
    spec = _LANG_REGISTRY.get(tag)
    name = spec.display_name if spec else tag
    return (
        f"{name} grammar unavailable: {files:,} files indexed without symbols ({reason}). "
        "It downloads on first use; re-run with network access, or stage it with "
        f"'repowise grammars fetch <dir>' and set {GRAMMAR_DIR_ENV} to that dir."
    )


def failed_runtime_grammars() -> list[tuple[str, str]]:
    """``(tag, reason)`` for each runtime grammar this process tried and could not load."""
    return sorted(
        (tag, reason)
        for tag, reason in _GRAMMAR_FAILURES.items()
        if downloads_grammar_at_runtime(tag)
    )


def _load_language(tag: str, attempts: int = 1) -> Language | None:
    """Load *tag*'s grammar alone, so a repo never loads one it has no files for."""
    if tag == "tsx":
        # TypeScript's tsx variant: same package, different loader.
        try:
            import tree_sitter_typescript as _ts_mod

            return Language(_ts_mod.language_tsx())
        except Exception as exc:
            _GRAMMAR_FAILURES[tag] = str(exc)
            log.debug("tree-sitter language unavailable", language=tag, reason=str(exc))
            return None

    spec = _LANG_REGISTRY.get(tag)
    if spec is None:
        return None
    # Languages that share another's grammar (e.g. C -> cpp).
    if spec.shares_grammar_with:
        return _get_language(spec.shares_grammar_with)
    if not spec.grammar_package:
        return None

    if spec.grammar_package == _RUNTIME_DOWNLOAD_PACKAGE:
        return _load_runtime_grammar(tag, spec.grammar_loader, spec.grammar_loader_args, attempts)
    try:
        mod = __import__(spec.grammar_package)
        loaded = getattr(mod, spec.grammar_loader)(*spec.grammar_loader_args)
        # Standalone grammar wheels return a PyCapsule; shared grammar
        # packs may return the fully constructed Language directly.
        return loaded if isinstance(loaded, Language) else Language(loaded)
    except Exception as exc:
        _GRAMMAR_FAILURES[tag] = str(exc)
        log.debug("tree-sitter language unavailable", language=tag, reason=str(exc))
        return None


def _load_runtime_grammar(
    tag: str, loader: str, args: tuple[str, ...], attempts: int
) -> Language | None:
    """A language-pack grammar, read from ``$REPOWISE_GRAMMAR_DIR`` or the ``repowise-grammars`` wheel."""
    try:
        import tree_sitter_language_pack as pack

        _configure_grammar_dir(pack)
        _refuse_download_offline(pack, tag, args)
        loaded = _download_with_retry(pack, loader, *args, attempts=attempts)
        return loaded if isinstance(loaded, Language) else Language(loaded)
    except Exception as exc:
        _GRAMMAR_FAILURES[tag] = str(exc)
        # Once per process: the failure is cached, so no file retries it.
        log.warning(
            "runtime grammar unavailable",
            language=tag,
            reason=str(exc),
            fix=f"repowise grammars fetch <dir>, then set {GRAMMAR_DIR_ENV}",
        )
        return None


def get_embedded_grammar(name: str, attempts: int = 1) -> Language | None:
    """One of ``EMBEDDED_RUNTIME_GRAMMARS``, loaded once per process like any runtime grammar."""
    if name in _EMBEDDED_LOADED:
        return _EMBEDDED_LOADED[name]
    if name in _GRAMMAR_FAILURES:
        return None
    language = _load_runtime_grammar(name, "get_language", (name,), attempts)
    if language is not None:
        _EMBEDDED_LOADED[name] = language
    return language


@cache
def _bundled_grammar_dir(pack_version: str) -> str | None:
    """The ``repowise-grammars`` wheel's grammar cache, when it holds this pack version's libraries.

    ``None`` when the package is missing, was built from the sdist (no libraries)
    or was built for another pack release: the pack then downloads on first use.
    """
    try:
        import repowise_grammars
    except ImportError:
        return None
    libs = repowise_grammars.CACHE_DIR / "tree-sitter-language-pack" / f"v{pack_version}" / "libs"
    held = {path.name for path in libs.iterdir()} if libs.is_dir() else set()
    # Every grammar, so the pack never downloads a missing one into site-packages.
    for _tag, _loader, name in _runtime_grammars():
        if not any(f"tree_sitter_{name}." in file for file in held):
            return None
    return str(repowise_grammars.CACHE_DIR)


def _runtime_grammars() -> list[tuple[str, str, str]]:
    """``(tag, loader, name)`` for every grammar repowise loads from the language pack."""
    names = [
        (
            spec.tag,
            spec.grammar_loader,
            spec.grammar_loader_args[0] if spec.grammar_loader_args else spec.tag,
        )
        for spec in _LANG_REGISTRY.all_specs()
        if spec.grammar_package == _RUNTIME_DOWNLOAD_PACKAGE
    ]
    names.extend((name, "get_language", name) for name in EMBEDDED_RUNTIME_GRAMMARS)
    return names


def grammar_pack_mismatch() -> str:
    """Why the ``repowise-grammars`` wheel is not used, with the fix, or ``""``.

    Set when the wheel holds grammars, but for another language-pack release
    than the installed one: an upgrade keeps an older pack that satisfies the range.
    """
    if os.environ.get(GRAMMAR_DIR_ENV, "").strip():
        return ""
    try:
        import repowise_grammars
        import tree_sitter_language_pack as pack
    except ImportError:
        return ""
    root = repowise_grammars.CACHE_DIR / "tree-sitter-language-pack"
    built_for = [path.parent.name[1:] for path in root.glob("v*/libs")]
    if not built_for or pack.__version__ in built_for:
        return ""
    from repowise.core.extras import plan_packages

    package = "tree-sitter-language-pack"
    command = plan_packages(package, (f"{package}=={built_for[0]}",)).command
    return (
        f"The installed grammars are built for {package} {built_for[0]}, "
        f"but {pack.__version__} is installed. Run: {command}"
    )


def _refuse_download_offline(pack: ModuleType, tag: str, args: tuple[str, ...]) -> None:
    """Offline, fail before the pack downloads a grammar that is not on disk yet.

    The fix (``grammars fetch``, then the grammar dir) is in the warning the
    failure produces, so the error itself says why, and names the install that
    fixes it when the grammars wheel and the pack do not match.
    """
    name = args[0] if args else tag
    if is_offline() and name not in pack.downloaded_languages():
        spec = _LANG_REGISTRY.get(tag)
        require_online(
            f"The {spec.display_name if spec else name} grammar", grammar_pack_mismatch()
        )


def _configure_grammar_dir(pack: object) -> None:
    """Point the language pack at ``$REPOWISE_GRAMMAR_DIR``, else at the ``repowise-grammars`` wheel."""
    grammar_dir = os.environ.get(GRAMMAR_DIR_ENV, "").strip() or _bundled_grammar_dir(
        getattr(pack, "__version__", "")
    )
    if grammar_dir:
        pack.configure(pack.PackConfig(cache_dir=grammar_dir))  # type: ignore[attr-defined]


def downloads_grammar_at_runtime(tag: str) -> bool:
    """Whether *tag*'s grammar comes from the language pack's runtime download."""
    spec = _LANG_REGISTRY.get(tag)
    return spec is not None and spec.grammar_package == _RUNTIME_DOWNLOAD_PACKAGE


def runtime_grammar_cache(tag: str) -> tuple[bool, str]:
    """``(cached, cache_dir)`` for a runtime-downloaded grammar, with no network call."""
    import tree_sitter_language_pack as pack

    _configure_grammar_dir(pack)
    spec = _LANG_REGISTRY.get(tag)
    name = spec.grammar_loader_args[0] if spec and spec.grammar_loader_args else tag
    return name in pack.downloaded_languages(), str(pack.cache_dir())


def fetch_runtime_grammars(cache_dir: str) -> list[tuple[str, bool, str]]:
    """Download every runtime grammar into *cache_dir*: ``(tag, cached, error)`` for each."""
    import tree_sitter_language_pack as pack

    # Not $REPOWISE_GRAMMAR_DIR: this stages a cache for another machine.
    pack.configure(pack.PackConfig(cache_dir=cache_dir))
    results: list[tuple[str, bool, str]] = []
    for tag, loader, name in _runtime_grammars():
        try:
            _download_with_retry(pack, loader, name)
        except Exception as exc:
            # A cached file that will not load is still a failed fetch.
            results.append((tag, False, str(exc) or type(exc).__name__))
            continue
        results.append((tag, name in pack.downloaded_languages(), ""))
    return results


# Loaded grammars, filled one language at a time by ``_get_language``.
_LANGUAGE_REGISTRY: dict[str, Language] = {}
# Failed tags and why; a failure is not retried per file.
_GRAMMAR_FAILURES: dict[str, str] = {}
# Loaded ``EMBEDDED_RUNTIME_GRAMMARS``, kept apart from the per-language registry.
_EMBEDDED_LOADED: dict[str, Language] = {}

# Languages already reported as having a config but no installed grammar:
# one line per language per process, not one per file.
_MISSING_GRAMMAR_REPORTED: set[str] = set()


def missing_grammar_languages(language_tags: Iterable[str]) -> list[str]:
    """Of *language_tags*, those that parse via tree-sitter but have no grammar.

    Answers the question once, in the parent, before up to eight spawned
    workers each rediscover it and log their own copy of the answer at a level
    the CLI discards anyway.

    Deliberately uses ``find_spec`` rather than importing: the whole point is
    to stay cheap enough to run on every index. Building the real registry here
    would import every tree-sitter package into the parent process, which is
    memory the parse pool is about to need for something else.

    A tag with no :data:`LANGUAGE_CONFIGS` entry is not a gap — nothing claims
    to parse it — so it is skipped rather than reported.

    Ceiling: "importable" is not "loadable". A grammar whose compiled ABI does
    not match the installed ``tree_sitter`` imports fine and then raises inside
    ``Language()``, which this cannot see, so that case reports nothing here
    and stays a per-worker debug line. Reporting it properly means loading the
    grammars, which is the cost this function exists to avoid.
    """
    import importlib.util

    specs = {spec.tag: spec for spec in _LANG_REGISTRY.all_specs()}
    missing: list[str] = []
    for tag in language_tags:
        if tag not in LANGUAGE_CONFIGS:
            continue
        spec = specs.get(tag)
        if spec is None:
            continue
        package = spec.grammar_package
        if not package and spec.shares_grammar_with:
            shared = specs.get(spec.shares_grammar_with)
            package = shared.grammar_package if shared else None
        if not package:
            continue
        try:
            if importlib.util.find_spec(package) is None:
                missing.append(tag)
        except (ImportError, ValueError):
            missing.append(tag)
    return sorted(missing)


def failed_query_languages(language_tags: Iterable[str]) -> list[tuple[str, str]]:
    """Of *language_tags*, those whose tree-sitter queries fail to compile.

    A query that compiles without some patterns its grammar rejects is not
    listed: its symbols are still extracted, and the loader logs what it left
    out. Scoped to what traversal discovered in the repo. Only checks languages with
    a registered LanguageConfig and query file. Best-effort and bounded.
    """
    failed: list[tuple[str, str]] = []
    seen: set[str] = set()

    for tag in language_tags:
        if tag in seen or tag not in LANGUAGE_CONFIGS:
            continue
        seen.add(tag)

        query, err = _compile_query(tag)
        if query is None and err is not None:
            failed.append((tag, err))
            continue

        # Check grammar variants if applicable (e.g. tsx for typescript)
        if tag == "typescript":
            tsx_query, tsx_err = _compile_query("typescript", grammar_tag="tsx")
            if tsx_query is None and tsx_err is not None:
                failed.append((tag, f"tsx variant: {tsx_err}"))

    return sorted(failed, key=lambda x: x[0])


def unavailable_runtime_grammars(language_tags: Iterable[str]) -> list[tuple[str, str]]:
    """``(tag, reason)`` for each runtime-downloaded grammar in *language_tags* that fails to load.

    Loaded in the parent, which also fills the cache before the parse workers start.
    """
    failed: list[tuple[str, str]] = []
    tags = set(language_tags)
    for tag in sorted(tags):
        if (
            tag in LANGUAGE_CONFIGS
            and downloads_grammar_at_runtime(tag)
            and _get_language(tag, attempts=_DOWNLOAD_ATTEMPTS) is None
        ):
            failed.append((tag, _GRAMMAR_FAILURES.get(tag, "not loadable")))
    # Fill the cache for the query grammars too, so parse workers do not each
    # download them. A failure is logged by the loader, not listed here: the
    # callers count files per language and these grammars have none of their own.
    for grammar, languages in EMBEDDED_RUNTIME_GRAMMARS.items():
        if not tags.isdisjoint(languages):
            get_embedded_grammar(grammar, attempts=_DOWNLOAD_ATTEMPTS)
    return failed


def _get_language(tag: str, attempts: int = 1) -> Language | None:
    # Filled in place, never rebound: the package re-exports this dict.
    if tag in _LANGUAGE_REGISTRY:
        return _LANGUAGE_REGISTRY[tag]
    if tag in _GRAMMAR_FAILURES:
        return None
    language = _load_language(tag, attempts)
    if language is not None:
        _LANGUAGE_REGISTRY[tag] = language
    return language


def grammar_tag_for(language: str, path: str) -> str:
    """The grammar a file is read with, which is not always its language tag.

    A ``.tsx`` file arrives tagged ``typescript``, and tree-sitter-typescript's
    default grammar errors on every ``<Component />``. Only the grammar moves:
    the language tag keeps selecting dialects and vocabularies, several of
    which (``mocks/lexicon.py`` among them) carry no ``tsx`` row and would
    silently degrade if handed one.
    """
    # Case-folded, because the extension table that tagged the file is.
    if language == "typescript" and path.lower().endswith(".tsx"):
        return "tsx"
    return language


_FLOW_PARAM_ANNOTATION_RE = re.compile(
    rb"""(?:\bfunction\b[^(]*\([^)]*:[^)]*|\([a-zA-Z_$][\w$]*\s*:\s*[a-zA-Z_$][^)]*\)\s*=>)"""
)


_LEADING_SPACE = re.compile(rb"\s*")
_FLOW_PRAGMA = re.compile(rb"(?<![\w@])@flow\b")


def _leading_js_comment_end(source: bytes, start: int) -> int:
    if source.startswith(b"//", start):
        end = source.find(b"\n", start + 2)
    elif source.startswith(b"/*", start):
        close = source.find(b"*/", start + 2)
        end = -1 if close == -1 else close + 2
    else:
        return start
    return len(source) if end == -1 else end


def _has_flow_pragma(source: bytes) -> bool:
    """Look for a Flow pragma in comments before the first JavaScript statement."""
    pos = 0
    if source.startswith(b"#!"):
        newline = source.find(b"\n")
        if newline == -1:
            return False
        pos = newline + 1
    while space := _LEADING_SPACE.match(source, pos):
        start = space.end()
        end = _leading_js_comment_end(source, start)
        if end == start:
            return False
        if _FLOW_PRAGMA.search(source, start + 2, end):
            return True
        pos = end
    return False


def _has_flow_signal(source: bytes) -> bool:
    """True when *source* carries a Flow marker: leading @flow pragma or parameter type annotation."""
    return _has_flow_pragma(source) or bool(_FLOW_PARAM_ANNOTATION_RE.search(source))


def _parse_tree(
    lang: str, language: Language, grammar_tag: str, source: bytes
) -> tuple[Node, list[str], str, Language]:
    """``(root, parse errors, grammar tag, language)``; a JSX-bearing ``.ts`` retries as TSX."""
    parser = Parser(language)
    tree = parser.parse(source)
    root = tree.root_node

    parse_errors = _collect_error_nodes(root)

    # A .ts file (or a .vue render function) holding JSX errors under the
    # TypeScript grammar; retry as TSX and keep it only when it errors less.
    # A Flow-typed .js file holding Flow annotations similarly retries as TSX.
    # ``source`` is the markup-blanked projection, so the token test sees real JSX.
    if (
        parse_errors
        and grammar_tag != "tsx"
        and (
            (lang in ("typescript", "vue") and (b"/>" in source or b"</" in source))
            or (lang == "javascript" and _has_flow_signal(source))
        )
    ):
        tsx_language = _get_language("tsx")
        if tsx_language is not None:
            tsx_tree = Parser(tsx_language).parse(source)
            tsx_errors = _collect_error_nodes(tsx_tree.root_node)
            if len(tsx_errors) < len(parse_errors):
                tree = tsx_tree
                root = tree.root_node
                parse_errors = tsx_errors
                # The caller's query appends tsx.scm for the tsx tag, which
                # supplies the JSX component call sites, so both must change.
                grammar_tag = "tsx"
                language = tsx_language
    return root, parse_errors, grammar_tag, language


# Kotlin modifier words a declaration may carry between its annotations and its
# keyword. tree-sitter-kotlin also accepts most of them as identifiers, which is
# what lets ``private fun f() {}`` read as an infix call.
_KOTLIN_MODIFIER_WORDS = (
    "public|private|internal|protected|abstract|open|final|sealed|data|enum|annotation|"
    "inner|value|inline|noinline|crossinline|tailrec|operator|infix|external|suspend|"
    "override|lateinit|const|vararg|expect|actual|companion|fun"
)
_KOTLIN_DECLARATION_HEAD = re.compile(
    rb"(?:(?:" + _KOTLIN_MODIFIER_WORDS.encode() + rb")\s+)*"
    rb"(?:fun|class|interface|object|val|var)\b"
)


# Spans that send tree-sitter-kotlin into an ERROR swallowing the rest of the
# class body, each rewritten in place (same length, newlines kept):
# - a primary constructor on its own line under ``class X`` led by more than
#   one modifier or by ``actual`` (``internal actual constructor(``): blanked;
# - an annotated accessor of a property with no declared type (``val size``
#   then ``@JvmName("size") get() = ...``): the annotation blanked;
# - a statement ``get(x)`` right under a ``val``, read as its getter though a
#   getter takes no parameter: the last indent byte becomes ``;``;
# - an assignment to a property named like a modifier (``final``, ``open``,
#   ``override``, ...) at statement start, read as a class modifier: five
#   indent bytes become ``this.``;
# - a lambda whose first parameter is named like a modifier (``{ open ->``,
#   ``{ final: Int ->``): the first byte of the name becomes ``_``. The body
#   keeps its references, which parse as plain names.
_KOTLIN_MISPARSED_SPANS = re.compile(
    rb"(?m)^[ \t]*(?P<ctor>(?:(?:@[\w.]+|public|private|internal|protected|expect|actual)[ \t]+)+)"
    rb"constructor[ \t]*\("
    rb"|(?<![\w.])(?P<accessor>@[\w.]+(?:\([^()\n]*\))?)(?=\s*(?:get|set)[ \t]*\()"
    rb"|(?m:^[ \t]*va[lr][ \t][^\n]*\n[ \t]*)(?P<stmt>[ \t])(?=get[ \t]*\([ \t]*[^)\s])"
    rb"|(?m:^[ \t]*?)(?P<prop>[ \t]{5})"
    rb"(?=(?:final|open|abstract|sealed|override|lateinit|internal)\b[ \t]*[+\-*/%]?=(?!=))"
    rb"|(?<=\{)[ \t]*(?P<lparam>"
    rb"(?:public|private|internal|protected|abstract|open|final|sealed|inline|noinline|"
    rb"crossinline|tailrec|infix|external|suspend|override|lateinit|vararg)\b)"
    rb"(?=[ \t]*(?:[,:][^\n{}]*)?->)"
)


_KOTLIN_CLASS_PREFIX = re.compile(
    rb"[ \t]+|@(?:`[^`\r\n]+`|[\w.\x80-\xff])+[ \t]*|(?:"
    + _KOTLIN_MODIFIER_WORDS.encode()
    + rb")(?=[ \t])"
)
_KOTLIN_CLASS_KEYWORD = re.compile(rb"(?:class|interface|object)\b")
_KOTLIN_HEADER_DELIMITER = re.compile(rb"`[^`\r\n]+`|[(){}]")


def _kotlin_class_keyword_offset(line: bytes) -> int | None:
    """Step over each modifier and annotation, including its balanced argument list."""
    from ..lang_helpers.source_prep import _kotlin_close_paren_of

    offset = 0
    while prefix := _KOTLIN_CLASS_PREFIX.match(line, offset):
        offset = prefix.end()
        if prefix[0].startswith(b"@") and line.startswith(b"(", offset):
            close = _kotlin_close_paren_of(line, offset)
            if close < 0:
                return None
            offset = close + 1
    return offset if _KOTLIN_CLASS_KEYWORD.match(line, offset) else None


def _kotlin_class_body_start(line: bytes) -> int | None:
    """The first brace outside the constructor parameters and supertype arguments."""
    offset = _kotlin_class_keyword_offset(line)
    if offset is None:
        return None
    depth = 0
    for token in _KOTLIN_HEADER_DELIMITER.finditer(line, offset):
        if token[0] == b"(":
            depth += 1
        elif token[0] == b")":
            depth -= 1
        elif depth == 0 and token[0] == b"{":
            return token.end()
    return None


def _kotlin_member_separator(body: bytes) -> int | None:
    """Find a spare byte just before the class closes, past any nested blocks."""
    depth = 1
    for brace in re.finditer(rb"[{}]", body):
        depth += 1 if brace[0] == b"{" else -1
        if depth == 0:
            before = body[: brace.start()]
            if (
                before.endswith((b" ", b"\t"))
                and before.strip()
                and not before.rstrip().endswith(b";")
            ):
                return brace.start() - 1
            break
    return None


def _kotlin_comment_end(source: bytes, start: int) -> int:
    depth = 1
    for marker in re.compile(rb"/\*|\*/").finditer(source, start + 2):
        depth += 1 if marker[0] == b"/*" else -1
        if depth == 0:
            return marker.end()
    return len(source)


def _kotlin_class_code(source: bytes) -> bytes:
    """Hide literals and comments, including nested block comments, at their byte offsets."""
    from ..lang_helpers.source_prep import _KOTLIN_STRING_OR_COMMENT_RE

    code = bytearray(source)
    end = 0
    while token := _KOTLIN_STRING_OR_COMMENT_RE.search(source, end):
        start, end = token.span()
        if token[0].startswith(b"/*"):
            end = _kotlin_comment_end(source, start)
        fill = b" " if token[0].startswith(b"/") else b"x"
        code[start:end] = re.sub(rb"[^\r\n]", fill, source[start:end])
    return bytes(code)


def _kotlin_class_separators(source: bytes, errors: list[tuple[int, int]]) -> Iterable[int]:
    next_start = 0
    for row, line in enumerate(_kotlin_class_code(source).split(b"\n")):
        start = next_start
        next_start += len(line) + 1
        if b"{" not in line or not any(lo <= row <= hi for lo, hi in errors):
            continue
        body = _kotlin_class_body_start(line)
        if body is None:
            continue
        offset = _kotlin_member_separator(line[body:])
        if offset is None:
            continue
        pos = start + body + offset
        if source[pos] in b" \t":
            yield pos


def _recover_kotlin_misparsed_spans(
    language: Language, root: Node, source: bytes
) -> tuple[Node, bytes]:
    """Re-parse with those spans rewritten, when that clears errors."""
    if not root.has_error:
        return root, source
    # Only a span on a line an ERROR covers is rewritten: one that parsed keeps
    # its text. Lines, since the ERROR may open just past the span that caused it.
    errors = _error_rows(root)
    rewritten = bytearray(source)
    for pos in _kotlin_class_separators(source, errors):
        rewritten[pos] = ord(";")
    for m in _KOTLIN_MISPARSED_SPANS.finditer(source):
        start, end = m.span(m.lastgroup)
        row = source.count(b"\n", 0, start)
        if any(lo <= row <= hi for lo, hi in errors):
            if m.lastgroup == "stmt":
                rewritten[start:end] = b";"
            elif m.lastgroup == "prop":
                rewritten[start:end] = b"this."
            elif m.lastgroup == "lparam":
                rewritten[start : start + 1] = b"_"
            else:
                rewritten[start:end] = b" " * (end - start)
    if rewritten == source:
        return root, source
    new_root = Parser(language).parse(bytes(rewritten)).root_node
    if len(_collect_error_nodes(new_root)) >= len(_collect_error_nodes(root)):
        return root, source
    return new_root, bytes(rewritten)


def _error_rows(root: Node) -> list[tuple[int, int]]:
    """First and last rows of the outermost ERROR nodes under *root*."""
    ranges: list[tuple[int, int]] = []
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "ERROR":
            ranges.append((node.start_point[0], node.end_point[0]))
        elif node.has_error:
            pending.extend(node.children)
    return ranges


def _kotlin_leading_annotations(top: Node) -> tuple[list[Node], Node | None]:
    """Return annotations leading a top-level expression and the node after them."""
    node = top
    if (
        node.type == "assignment"
        and node.children
        and node.children[0].type == "annotated_expression"
    ):
        node = node.children[0]

    annotations: list[Node] = []
    while node is not None and node.type == "annotated_expression":
        annotations.extend(c for c in node.children if c.type == "annotation")
        node = next(
            (
                c
                for c in node.children
                if c.is_named and c.type not in ("annotation", "line_comment", "block_comment")
            ),
            None,
        )

    return (annotations, node) if annotations and node is not None else ([], None)


def _blank_kotlin_annotations(source: bytes, annotations: list[Node]) -> bytes:
    """Blank annotation bytes while preserving newlines and byte offsets."""
    blanked = bytearray(source)
    for node in annotations:
        for i in range(node.start_byte, node.end_byte):
            if blanked[i] not in (0x0A, 0x0D):
                blanked[i] = 0x20
    return bytes(blanked)


def _recover_kotlin_annotated_declarations(
    language: Language,
    root: Node,
    source: bytes,
) -> tuple[Node, bytes, dict[int, tuple[int, str]]]:
    """Re-parse top-level Kotlin declarations hidden by multi-annotation expressions."""
    found: list[tuple[list[Node], Node]] = []

    for top in root.children:
        if top.type not in ("annotated_expression", "assignment"):
            continue

        annotations, rest = _kotlin_leading_annotations(top)
        if rest is None:
            continue

        head = source[rest.start_byte : rest.start_byte + 160]
        if _KOTLIN_DECLARATION_HEAD.match(head):
            found.append((annotations, rest))

    if not found:
        return root, source, {}

    blanked = _blank_kotlin_annotations(
        source,
        [annotation for annotations, _ in found for annotation in annotations],
    )
    new_root = Parser(language).parse(blanked).root_node

    # Keep the original parse if blanking makes it worse.
    if len(_collect_error_nodes(new_root)) > len(_collect_error_nodes(root)):
        return root, source, {}

    by_start = {child.start_byte: child for child in new_root.children}
    recovered: dict[int, tuple[int, str]] = {}

    for annotations, rest in found:
        first = min(annotations, key=lambda annotation: annotation.start_byte)
        end = max(annotation.end_byte for annotation in annotations)

        decl = by_start.get(rest.start_byte)
        modifiers = (
            next((child for child in decl.children if child.type == "modifiers"), None)
            if decl
            else None
        )
        if modifiers is not None:
            end = max(end, modifiers.end_byte)

        text = source[first.start_byte : end].decode("utf-8", errors="replace")
        recovered[rest.start_point[0] + 1] = (
            first.start_point[0] + 1,
            text,
        )

    return new_root, blanked, recovered


# Valid HTML character references in JSX text and quoted attributes. Literal `&`
# characters outside these entity forms trigger false tree-sitter ERROR nodes in
# tree-sitter-typescript (tsx) and tree-sitter-javascript.
_HTML_ENTITY_RE = re.compile(rb"&(?:[A-Za-z][A-Za-z0-9]*|#[0-9]+|#[xX][0-9A-Fa-f]+);")
_JSX_TEXT_ANCHORS = frozenset(
    {
        "jsx_opening_element",
        "jsx_text",
        "jsx_element",
        "jsx_self_closing_element",
        "jsx_expression",
        "html_character_reference",
    }
)


def _is_literal_ampersand(source: bytes, pos: int) -> bool:
    """True if byte *pos* in *source* is a ``&`` not starting an HTML entity."""
    return 0 <= pos < len(source) and source[pos] == 0x26 and not _HTML_ENTITY_RE.match(source, pos)


def _attr_string_ampersands(source: bytes, start: int, end: int) -> list[int]:
    """Return literal ``&`` offsets inside an attribute string slice."""
    return [i for i in range(start, end) if _is_literal_ampersand(source, i)]


def _unclosed_jsx_attr_ampersands(source: bytes, start: int, end: int) -> list[int]:
    """Return literal ``&`` offsets inside unclosed attribute quotes of an ERROR tag."""
    if source[start : start + 1] != b"<":
        return []
    out: list[int] = []
    quote: int | None = None
    brace_depth = 0
    i = start + 1
    while i < end:
        byte = source[i]
        if quote is None:
            quote, brace_depth, closed = _advance_jsx_tag_state(byte, brace_depth)
            if closed:
                break
        elif byte == 0x5C:
            i += 2
            continue
        elif byte == quote:
            quote = None
        elif _is_literal_ampersand(source, i):
            out.append(i)
        i += 1
    return out


def _advance_jsx_tag_state(byte: int, brace_depth: int) -> tuple[int | None, int, bool]:
    """Update quote/brace/tag-end state for a non-quoted byte inside a JSX tag."""
    if byte == 0x7B:
        return None, brace_depth + 1, False
    if byte == 0x7D and brace_depth > 0:
        return None, brace_depth - 1, False
    if brace_depth == 0:
        if byte in (0x22, 0x27):
            return byte, brace_depth, False
        if byte == 0x3E:
            return None, brace_depth, True
    return None, brace_depth, False


def _child_anchor_ampersands(node: Node, source: bytes) -> list[int]:
    """Return literal ``&`` offsets right after JSX child anchors inside an ERROR node."""
    offsets: list[int] = []
    for child in node.children:
        if child.type not in _JSX_TEXT_ANCHORS:
            continue
        pos = child.end_byte
        while pos < len(source) and source[pos] in (0x20, 0x09, 0x0A, 0x0D):
            pos += 1
        if _is_literal_ampersand(source, pos):
            offsets.append(pos)
    return offsets


def _error_jsx_ampersands(node: Node, source: bytes) -> list[int]:
    """Return literal JSX ``&`` byte offsets flagged by one ``ERROR`` node."""
    parent = node.parent
    if parent is None:
        return []
    grandparent = parent.parent
    if parent.type == "string" and grandparent is not None and grandparent.type == "jsx_attribute":
        return _attr_string_ampersands(source, node.start_byte, node.end_byte)
    if parent.type == "jsx_element" and _is_literal_ampersand(source, node.start_byte):
        return [node.start_byte]
    return _unclosed_jsx_attr_ampersands(
        source, node.start_byte, node.end_byte
    ) + _child_anchor_ampersands(node, source)


def _collect_jsx_ampersand_offsets(root: Node, source: bytes) -> list[int]:
    """Collect byte offsets of literal JSX ``&`` characters causing ERROR nodes."""
    offsets: set[int] = set()
    pending = [root]
    while pending:
        node = pending.pop()
        if not node.has_error:
            continue
        if node.type == "ERROR":
            offsets.update(_error_jsx_ampersands(node, source))
        pending.extend(child for child in node.children if child.has_error)
    return sorted(offsets)


def _recover_jsx_ampersands(language: Language, root: Node, source: bytes) -> tuple[Node, bytes]:
    """Re-parse JSX/TSX after replacing unescaped literal ``&`` bytes with spaces."""
    if not root.has_error or b"&" not in source:
        return root, source

    current_root = root
    rewritten = bytearray(source)
    parser = Parser(language)
    while current_root.has_error:
        offsets = _collect_jsx_ampersand_offsets(current_root, bytes(rewritten))
        if not offsets:
            break
        for idx in offsets:
            rewritten[idx] = 0x20
        current_root = parser.parse(bytes(rewritten)).root_node

    candidate = bytes(rewritten)
    if candidate == source or len(_collect_error_nodes(current_root)) >= len(
        _collect_error_nodes(root)
    ):
        return root, source
    return current_root, candidate


def _maybe_recover_jsx_ampersands(
    grammar_tag: str,
    language: Language,
    root: Node,
    parse_errors: list[str],
    source: bytes,
) -> tuple[Node, list[str], bytes]:
    """Apply literal JSX ampersand recovery for JSX-capable grammars when needed."""
    if grammar_tag not in ("tsx", "javascript") or not root.has_error or b"&" not in source:
        return root, parse_errors, source
    recovered_root, recovered_source = _recover_jsx_ampersands(language, root, source)
    if recovered_root is root:
        return root, parse_errors, source
    return recovered_root, _collect_error_nodes(recovered_root), recovered_source
