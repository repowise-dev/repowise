"""Unified AST parser — one class for all languages.

Architecture
============
Per-language differences live in two places:
  1. ``packages/core/queries/<lang>.scm``  — tree-sitter S-expression queries
     that capture symbols and imports using consistent capture-name conventions.
  2. ``LANGUAGE_CONFIGS`` (``language_configs.py``) — a ``LanguageConfig`` per
     language that maps node types to symbol kinds, defines visibility rules,
     and names its import extractor (``extractors/imports/<lang>.py``).

The package splits one parse into its passes: ``grammars`` (grammar and query
loading, the tree-sitter parse), ``symbols`` and ``symbol_rules``, ``imports``,
``calls`` and ``references``. Every name the old single module defined is
re-exported here.

Capture-name conventions (shared across ALL .scm files):
  @symbol.def       — the full definition node (line numbers, kind lookup)
  @symbol.name      — name identifier
  @symbol.params    — parameter list (optional)
  @symbol.modifiers — decorators / visibility modifiers (optional)
  @symbol.receiver  — Go method receiver (optional, used for parent detection)
  @import.statement — full import node
  @import.module    — module path being imported
"""

# ruff: noqa: F401

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tree_sitter import Language

from ..celery_jobs import celery_names, task_uses, uses_a_task_method
from ..extractors import extract_heritage, extract_module_docstring
from ..extractors.imports.dart import _dart_import
from ..extractors.imports.elixir import _elixir_imports
from ..extractors.imports.fsharp import _fsharp_imports
from ..extractors.imports.generic import _generic_import
from ..extractors.imports.pascal import _pascal_imports
from ..extractors.imports.php import _php_imports
from ..extractors.imports.rust import (
    _rust_inline_mod_depth,
    _rust_mod_path_attribute,
    _rust_use_imports,
    _strip_inline_super,
)
from ..extractors.imports.scala import _scala_imports
from ..extractors.imports.ts_js import _cjs_imports, _is_dynamic_esm_import
from ..extractors.visibility import ts_export_aliases
from ..lang_helpers import swift
from ..lang_helpers.jvm_header import jvm_module_name
from ..lang_helpers.preproc_twins import outside_dropped, without_inactive_arm_twins
from ..lang_helpers.python import is_local_definition
from ..language_configs import LANGUAGE_CONFIGS, LanguageConfig
from ..models import CallSite, FileInfo, Import, ParsedFile, Symbol, compute_content_hash
from ..parser_helpers import _collect_error_nodes, _run_query
from ..python_local_refs import (
    LocalDefinition,
    local_ref_key,
    local_refs_from_tree,
    parse_python_module,
)
from ..python_registrars import registering_functions
from ..salesforce_soql import apex_schema_refs
from ..sfc_source import component_call_sites, prepare_source, scan
from ..source_mask import drop_jvm_comments
from ..special_handlers import SPECIAL_HANDLER_LANGUAGES, parse_special

if TYPE_CHECKING:
    from ..cpp_active_arms import MacroFacts

from .calls import (
    _DOTTED_PATH,
    _PATH_RECEIVERS,
    _call_receiver_from_node,
    _dart_argument_count,
    _dart_call_receiver,
    _dedupe_calls,
    _extract_calls,
    _fold_receiverless_twins,
    _is_bare,
    _jsx_supplied_props,
    _objc_call_target,
    _receiver_text,
)
from .enclosing import Enclosing
from .flow import flow_facts
from .grammars import (
    _LANGUAGE_REGISTRY,
    _MISSING_GRAMMAR_REPORTED,
    _PASSTHROUGH_LANGUAGES,
    QUERIES_DIR,
    _compile_query,
    _get_language,
    _load_compiled_query,
    _maybe_recover_jsx_ampersands,
    _parse_tree,
    _recover_jsx_ampersands,
    _recover_kotlin_annotated_declarations,
    _recover_kotlin_misparsed_spans,
    failed_query_languages,
    grammar_tag_for,
    log,
    missing_grammar_languages,
    unavailable_runtime_grammars,
)
from .imports import _extract_imports
from .references import (
    _NAMED_BINDING_LANGUAGES,
    _REFERENCE_LANGUAGES,
    _bare_reference_names,
    _extract_references,
    _extract_type_mentions,
    _extract_type_refs,
)
from .symbol_rules import (
    _DART_FUNCTION_NODE_TYPES,
    _FSHARP_BINDING_NODE_TYPES,
    _TS_JS_LANGUAGES,
    _TS_OVERLOAD_SIGNATURES,
    _attribute_decorators,
    _dart_function_end_line,
    _dart_mixin_parent,
    _declared_modifiers,
    _drop_swift_extensions_of_local_types,
    _is_declaration,
    _is_fsharp_binding,
    _is_split_annotation_chain,
    _keep_ts_overloads_beside_a_body,
    _kotlin_detached_annotation,
    _language_symbol_name,
    _leading_child_attributes,
    _module_binding_kind,
    _node_text,
    _refine_symbol_kind,
    _refine_visibility,
    _restore_kotlin_annotations,
    _rust_outer_attributes,
    _symbol_end_line,
)
from .symbols import (
    _MODULE_ANCHORED_NODE_TYPES,
    _extract_symbols,
    _finalize_symbols,
    _java_enum_constant,
    _match_identity,
    _nesting_parent,
    _normalize_newlines,
    _parent_type_name,
)

# A file with more symbols than this is almost certainly generated; warn, never truncate.
_SYMBOL_COUNT_WARN_THRESHOLD = 500

# ``parse_file`` was given no macro facts: read the repo's own (``ASTParser._facts_of_repo``).
_REPO_FACTS: Any = object()


class ASTParser:
    """Unified AST parser — works for all languages via .scm query files.

    Usage::

        parser = ASTParser()
        parsed = parser.parse_file(file_info, source_bytes)

    Adding a new language:
    1. Write ``packages/core/queries/<lang>.scm``
    2. Add one entry to ``LANGUAGE_CONFIGS``
    That's it.  No Python class, no new module.
    """

    def __init__(self) -> None:
        # {(repo root, its database's stat): MacroFacts}, for a caller that passes none.
        self._repo_facts: dict[tuple[str, tuple], MacroFacts | None] = {}

    def _macro_facts_for(self, file_info: FileInfo, given: Any) -> Callable[[], Any]:
        """What the twin pass calls for the facts: *given*, or the repo's when none were."""
        if given is _REPO_FACTS:
            return lambda: self._facts_of_repo(file_info)
        return lambda: given

    def _facts_of_repo(self, file_info: FileInfo) -> MacroFacts | None:
        """The :class:`MacroFacts` of *file_info*'s repo, read from disk.

        Re-read when the compilation database changes. Ceiling: a long-lived
        parser keeps the facts it read across an edit to a header that decides
        an arm; the pipeline passes fresh facts on every run instead.
        """
        from ..cpp_active_arms import database_signature, repo_macro_facts

        abs_path = Path(file_info.abs_path).as_posix()
        if not file_info.path or not abs_path.endswith("/" + file_info.path):
            return None
        root = abs_path[: -len(file_info.path) - 1]
        key = (root, database_signature(Path(root)))
        if key not in self._repo_facts:
            self._repo_facts[key] = repo_macro_facts(Path(root)) if key[1] else None
        return self._repo_facts[key]

    def parse_imports(self, file_info: FileInfo, source: bytes) -> list[Import]:
        """Only *source*'s imports: :meth:`parse_file`'s grammar, query and import pass.

        Symbols, calls and references are not extracted, which is most of a
        parse. A language without a tree-sitter path takes the full parse.
        """
        lang = file_info.language
        config = LANGUAGE_CONFIGS.get(lang)
        grammar_tag = grammar_tag_for(lang, file_info.path)
        language = _get_language(grammar_tag)
        if (
            lang in SPECIAL_HANDLER_LANGUAGES
            or config is None
            or language is None
            or _is_fsharp_signature(file_info)
        ):
            return self.parse_file(file_info, source).imports
        original_source = source
        source = prepare_source(lang, source, path=file_info.path)
        root, _, grammar_tag, language = _parse_tree(lang, language, grammar_tag, source)
        query = _load_compiled_query(lang, grammar_tag)
        matches = _run_query(query, root) if query is not None else []
        src = source.decode("utf-8", errors="replace")
        imports = _extract_imports(matches, config, file_info, src)
        return imports + _masked_imports(lang, original_source)

    def parse_file(
        self, file_info: FileInfo, source: bytes, macro_facts: Any = _REPO_FACTS
    ) -> ParsedFile:
        """Parse *source* bytes and return a fully populated ParsedFile.

        *macro_facts* picks the ``#define`` arm a multi-arm macro keeps
        (:mod:`..cpp_active_arms`): the pipeline passes the facts it computed, or
        None for today's first live arm. Left out, they are computed once per repo,
        and only when a file has a multi-arm macro.
        """
        lang = file_info.language
        content_hash = compute_content_hash(source)

        # Non-tree-sitter formats (OpenAPI, Dockerfile, Makefile, SQL) carry no
        # LanguageConfig, so they are routed before the no-grammar fallback.
        if lang in SPECIAL_HANDLER_LANGUAGES:
            parsed = parse_special(file_info, source, lang)
            parsed.content_hash = content_hash
            return parsed

        config = LANGUAGE_CONFIGS.get(lang)
        grammar_tag = grammar_tag_for(lang, file_info.path)
        language = _get_language(grammar_tag)
        if config is None or language is None or _is_fsharp_signature(file_info):
            return _parse_without_grammar(file_info, source, config, language, content_hash)

        # An SFC (.svelte, .vue, .razor, .astro) is blanked to its script at
        # byte-identical offsets; ``content_hash`` above keeps hashing the
        # original bytes.
        original_source = source
        source = prepare_source(lang, source, path=file_info.path)

        root, parse_errors, grammar_tag, language = _parse_tree(lang, language, grammar_tag, source)

        recovered_annotations: dict[int, tuple[int, str]] = {}
        if lang == "kotlin":
            parsed_root = root
            root, source = _recover_kotlin_misparsed_spans(language, root, source)
            root, source, recovered_annotations = _recover_kotlin_annotated_declarations(
                language,
                root,
                source,
            )
            if recovered_annotations or root is not parsed_root:
                parse_errors = _collect_error_nodes(root)
        root, parse_errors, source = _maybe_recover_jsx_ampersands(
            grammar_tag, language, root, parse_errors, source
        )

        src = source.decode("utf-8", errors="replace")
        if grammar_tag == "tsx" and lang == "javascript":
            config = LANGUAGE_CONFIGS.get("typescript", config)

        # Execute the compiled query ONCE per file; every pass below reads
        # the same capture dicts.
        query = _load_compiled_query(lang, grammar_tag)
        matches = _run_query(query, root) if query is not None else []

        places: list[tuple[Symbol, int, int]] = []
        extracted, dropped = without_inactive_arm_twins(
            lang,
            _extract_symbols(matches, config, file_info, src, original_source, places),
            source,
            original=original_source,
            macro_facts=self._macro_facts_for(file_info, macro_facts),
        )
        symbols = _finalize_symbols(extracted, root, src, file_info)
        imports = _extract_imports(matches, config, file_info, src)
        imports.extend(_masked_imports(lang, original_source))
        enclosing = Enclosing(symbols, places)
        calls = _extract_calls(matches, config, file_info, src, symbols, enclosing)
        # An SFC's markup tags (``<Foo />``) are component calls the TS buffer lost.
        calls.extend(component_call_sites(lang, original_source, symbols))
        calls.extend(_masked_call_sites(lang, original_source, symbols))
        references = (
            _extract_references(matches, file_info, src, symbols, imports)
            if lang in _REFERENCE_LANGUAGES
            else []
        )
        local_refs, registrars, celery, celery_calls = _module_facts(lang, src, symbols, calls)
        flow, lowered_calls = flow_facts(
            lang, file_info.path, root, source, symbols, dropped, calls, enclosing, original_source
        )
        # The lowering finds a declaration at the line it has without them.
        _restore_kotlin_annotations(symbols, recovered_annotations)
        calls.extend(lowered_calls)
        calls, references = outside_dropped(calls, dropped), outside_dropped(references, dropped)
        _warn_symbol_bloat(file_info, symbols)

        return ParsedFile(
            file_info=file_info,
            symbols=symbols,
            imports=imports,
            exports=_derive_exports(symbols),
            module_name=_module_name(lang, file_info.path, root, src),
            export_aliases=ts_export_aliases(src) if lang in _TS_JS_LANGUAGES else {},
            calls=calls,
            heritage=extract_heritage(matches, config, file_info, src),
            docstring=_normalize_newlines(extract_module_docstring(root, src, lang)),
            parse_errors=parse_errors,
            content_hash=content_hash,
            type_refs=_extract_type_refs(matches, src, lang),
            type_mentions=_extract_type_mentions(matches, src, lang),
            local_refs=local_refs,
            registrars=registrars,
            celery_names=celery,
            task_uses=celery_calls,
            references=references,
            # SOQL/SOSL, DML and trigger targets, bound to SObject metadata later.
            schema_refs=(apex_schema_refs(root, symbols, file_info.path) if lang == "apex" else []),
            grammar_tag=grammar_tag,
            flow=flow,
        )


def _module_name(lang: str, path: str, root: Any, src: str) -> str | None:
    """What the file's header names it to other files, in the languages that have one."""
    if lang == "go":
        return _go_package_name(root)
    if lang in ("java", "kotlin", "scala"):
        return jvm_module_name(path, drop_jvm_comments(src)) or None
    return None


def _go_package_name(root: Any) -> str | None:
    """Return the Go package clause, which participates in import resolution."""
    for node in root.named_children:
        if node.type != "package_clause":
            continue
        for child in node.named_children:
            if child.type == "package_identifier":
                return child.text.decode("utf-8", errors="replace")
    return None


def _is_fsharp_signature(file_info: FileInfo) -> bool:
    """An F# ``.fsi`` signature file needs a grammar the spec does not load.

    Read with the implementation grammar, its ``val`` signatures land in
    ERROR recovery; the regex tier still gives it its ``open`` imports.
    """
    return file_info.language == "fsharp" and file_info.path.endswith(".fsi")


def _parse_without_grammar(
    file_info: FileInfo,
    source: bytes,
    config: LanguageConfig | None,
    language: Language | None,
    content_hash: str,
) -> ParsedFile:
    """Regex-tier imports and no symbols, for a file with no usable grammar."""
    lang = file_info.language
    if config is not None and language is None and lang not in _MISSING_GRAMMAR_REPORTED:
        # Once per language, not once per file: the fact is about the environment.
        _MISSING_GRAMMAR_REPORTED.add(lang)
        log.debug("tree-sitter grammar unavailable", language=lang)
    from ..lightweight_imports import extract_lightweight_imports

    return ParsedFile(
        file_info=file_info,
        symbols=[],
        imports=extract_lightweight_imports(file_info, source),
        exports=[],
        docstring=None,
        parse_errors=[],
        content_hash=content_hash,
        grammar_missing=config is not None and language is None,
    )


def _masked_imports(lang: str, original_source: bytes) -> list[Import]:
    """Imports ``prepare_source`` masked from the grammar, read from the original bytes."""
    if lang == "cobol":
        from ..cobol.facts import cobol_imports

        return cobol_imports(original_source)
    if lang == "astro":
        return _astro_markup_imports(original_source)
    return []


def _astro_markup_imports(original_source: bytes) -> list[Import]:
    """An Astro page's markup ``<script src>`` / ``<link href>``, as imports.

    Astro bundles a ``<script>`` whose only attribute is ``src`` as ``import "<src>"``,
    so its value is kept as written, like a frontmatter import: an alias or a package
    resolves. Any other value is a URL the browser fetches, page-relative as in HTML,
    so a bare one (``favicon.ico``) gains ``./``. The resolver tries it beside the
    page, then under the nearest ``public/``.
    """
    from ..lightweight_imports.html import ref_imports

    markup: list[Import] = []
    for tag, value, bundled in scan("astro", original_source).asset_refs:
        for imp in ref_imports([(tag, value)]):
            if not bundled and not imp.module_path.startswith((".", "/")):
                imp.module_path = f"./{imp.module_path}"
            markup.append(imp)
    return markup


def _masked_call_sites(lang: str, original_source: bytes, symbols: list[Symbol]) -> list:
    """Call sites ``prepare_source`` masked from the grammar (COBOL ``EXEC CICS``)."""
    if lang == "cobol":
        from ..cobol.facts import cobol_call_sites

        return cobol_call_sites(original_source, symbols)
    return []


def _warn_symbol_bloat(file_info: FileInfo, symbols: list[Symbol]) -> None:
    # COBOL's only children are level-88 condition names: values of one data
    # item, not declarations. Methods still count, so a generated class warns.
    counted = sum(1 for s in symbols if not (s.language == "cobol" and s.parent_name))
    if counted > _SYMBOL_COUNT_WARN_THRESHOLD:
        log.warning(
            "parser.symbol_bloat",
            path=file_info.path,
            language=file_info.language,
            symbol_count=counted,
            threshold=_SYMBOL_COUNT_WARN_THRESHOLD,
        )


def _derive_exports(symbols: list[Symbol]) -> list[str]:
    """Top-level public symbol names.

    TS/JS visibility was already refined to "exported" during symbol extraction.
    """
    return [s.name for s in symbols if s.visibility == "public" and s.parent_name is None]


_DEFAULT_PARSER: ASTParser | None = None


_ModuleFacts = tuple[
    frozenset[str], frozenset[str], frozenset[tuple[str, str, str]], list[CallSite]
]


def _module_facts(
    lang: str, src: str, symbols: list[Symbol], calls: list[CallSite]
) -> _ModuleFacts:
    """``(local_refs, registrars, celery_names, task_uses)`` of a file.

    The first are names used in their own module outside a call or import, stamped so
    dead-code can rescue them. Only Python has the others.
    """
    if lang == "python":
        return _python_module_facts(src, symbols, calls)
    local_refs = swift.local_refs(symbols, src) if lang == "swift" else frozenset()
    return local_refs, frozenset(), frozenset(), []


def _python_module_facts(src: str, symbols: list[Symbol], calls: list[CallSite]) -> _ModuleFacts:
    """``(local_refs, registrars, celery_names, task_uses)`` for a Python module, from one
    ``ast`` parse.

    See ``python_local_refs``, ``python_registrars`` and ``celery_jobs``.
    """
    top_level_names = {s.name for s in symbols if s.name and not s.parent_name}
    # ``app = Celery()`` or ``task.delay()`` alone is a module without a function or class.
    read = top_level_names or "elery" in src or uses_a_task_method(calls)
    tree = parse_python_module(src) if read else None
    if tree is None:
        return frozenset(), frozenset(), frozenset(), []
    nested_classes = {
        (s.parent_name, s.name)
        for s in symbols
        if s.kind == "class" and s.parent_name and not is_local_definition(s)
    }
    return (
        local_refs_from_tree(tree, top_level_names, nested_classes, _local_definitions(symbols)),
        registering_functions(tree),
        celery_names(tree),
        task_uses(tree, calls),
    )


def _local_definitions(symbols: list[Symbol]) -> list[LocalDefinition]:
    """What the functions of a Python file define, methods of local classes aside."""
    found: list[LocalDefinition] = []
    scope = (0, 0)
    for symbol in sorted(symbols, key=lambda s: (s.start_line, -s.end_line)):
        lines = (symbol.start_line, symbol.end_line)
        if not is_local_definition(symbol):
            if symbol.kind in ("function", "method"):
                scope = lines
        elif symbol.kind != "method":
            key = local_ref_key(symbol.parent_name, symbol.name)
            found.append(LocalDefinition(key, symbol.name, lines, scope))
    return found


def parse_file(file_info: FileInfo, source: bytes, macro_facts: Any = _REPO_FACTS) -> ParsedFile:
    """Module-level convenience: parse a file using the default ASTParser."""
    global _DEFAULT_PARSER
    if _DEFAULT_PARSER is None:
        _DEFAULT_PARSER = ASTParser()
    return _DEFAULT_PARSER.parse_file(file_info, source, macro_facts)
