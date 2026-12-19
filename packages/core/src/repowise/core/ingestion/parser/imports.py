"""Import extraction: the shared dedup loop over a file's import matches.

What each statement yields is the language's ``LanguageConfig.import_extractor``
(``extractors.imports``); this loop only dedupes and stamps load kinds.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from tree_sitter import Node

if TYPE_CHECKING:
    from ..models import Symbol

from ..extractors import node_text
from ..extractors.tcl import is_tcl_switch_arm, unwrap_word
from ..language_configs import LanguageConfig
from ..models import FileInfo, Import, combine_load_kinds
from ..parser_helpers import (
    collect_type_checking_aliases,
    import_load_kind,
    python_bound_module_name,
    python_import_scope,
    python_load_time_names,
)


def _python_type_checking_aliases(
    matches: list[dict], language: str, src: str
) -> frozenset[str] | None:
    if language != "python":
        return None
    for capture_dict in matches:
        stmt_nodes = capture_dict.get("import.statement", [])
        if stmt_nodes:
            return collect_type_checking_aliases(stmt_nodes[0], src)
    return frozenset()


_DOC_ONLY_LANGUAGES = frozenset({"java", "kotlin"})
_JVM_COMMENT_TYPES = frozenset({"line_comment", "block_comment"})
_JVM_SKIP_TYPES = frozenset(
    {"import_declaration", "import", "package_declaration", "package_header"}
)
_JVM_IDENT_TYPES = frozenset({"identifier", "type_identifier", "simple_identifier"})
_WORD_RE = re.compile(r"\b[A-Za-z_]\w*\b")


def _root_node(node: Node) -> Node:
    while node.parent is not None:
        node = node.parent
    return node


def _is_wildcard_import(imp: Import) -> bool:
    if "*" in imp.imported_names:
        return True
    raw = imp.raw_statement.rstrip("; \t\r\n")
    return raw.endswith(".*") or imp.module_path.endswith(".*")


def _mark_doc_only_imports(
    imports: list[Import],
    root: Node,
    src: str,
    symbols: Iterable[Symbol] | None = None,
) -> None:
    """Flag Java/Kotlin imports whose local names appear only in comments."""
    candidates = [imp for imp in imports if imp.local_names and not _is_wildcard_import(imp)]
    if not candidates:
        return

    code_idents: set[str] = set()
    comment_idents: set[str] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        kind = node.type
        if kind in _JVM_COMMENT_TYPES:
            comment_idents.update(_WORD_RE.findall(node_text(node, src)))
        elif kind in _JVM_SKIP_TYPES:
            continue
        elif kind in _JVM_IDENT_TYPES:
            code_idents.add(node_text(node, src))
        else:
            stack.extend(node.children)

    if symbols:
        # Kotlin multi-annotation recovery blanks annotations out of ``src``
        # and restores them onto ``Symbol.decorators``.
        for sym in symbols:
            for dec in sym.decorators:
                code_idents.update(_WORD_RE.findall(dec))

    for imp in candidates:
        names = imp.local_names
        if all(name not in code_idents and name in comment_idents for name in names):
            imp.doc_only = True


def _extract_imports(
    matches: list[dict],
    config: LanguageConfig,
    file_info: FileInfo,
    src: str,
    *,
    symbols: Iterable[Symbol] | None = None,
) -> list[Import]:
    language = file_info.language
    rules = config.import_extractor
    imports: list[Import] = []
    # Statement key -> the Imports it produced, so a repeat folds its load
    # kind into them rather than adding a duplicate.
    seen_imports: dict[str, list[Import]] = {}
    seen_own: set[str] = set()
    # Python: names module-level code mentions at load, read once per file.
    load_names: list[frozenset[str]] = []
    first_stmt_node: Node | None = None
    type_checking_aliases = _python_type_checking_aliases(matches, language, src)

    for capture_dict in matches:
        stmt_nodes = capture_dict.get("import.statement", [])
        module_nodes = capture_dict.get("import.module", [])

        if not stmt_nodes or not module_nodes:
            continue

        stmt_node = stmt_nodes[0]
        if first_stmt_node is None:
            first_stmt_node = stmt_node
        # A Tcl switch arm parses as a command named by its pattern.
        if language == "tcl" and is_tcl_switch_arm(stmt_node):
            continue
        if language == "tcl" and module_nodes[0].type == "quoted_word" and module_nodes[0].named_children:
            continue
        if rules.deduped is not None:
            imports.extend(rules.deduped(stmt_node, module_nodes[0], src, seen_own))
            continue

        raw = node_text(stmt_node, src).strip()
        dedup_key = rules.dedup_key(stmt_node, raw, src) if rules.dedup_key else raw
        if rules.per_module:
            # The module's offset in the statement tells ``import a, b``'s two
            # matches apart while a repeat of the statement still folds.
            dedup_key += f"\0{module_nodes[0].start_byte - stmt_node.start_byte}"
        kind = import_load_kind(
            stmt_node, language, src, type_checking_aliases=type_checking_aliases
        )
        scopes = python_import_scope(stmt_node) if language == "python" else None
        if dedup_key in seen_imports:
            # A lazy copy must not hide a load-time twin: runtime wins.
            for imp in seen_imports[dedup_key]:
                imp.type_only, imp.deferred, imp.guarded = combine_load_kinds(
                    (imp.type_only, imp.deferred, imp.guarded), kind
                )
                # The same statement in another function binds there too; a
                # module-level copy binds it file-wide.
                imp.scopes = (
                    imp.scopes + scopes if imp.scopes is not None and scopes is not None else None
                )
            continue
        seen_imports[dedup_key] = []

        module_text = node_text(module_nodes[0], src).strip().strip("\"'` ")
        if language == "tcl" and module_nodes[0].type == "braced_word":
            module_text = unwrap_word(module_text)
        if not module_text:
            continue

        found = rules.statement(stmt_node, module_nodes[0], module_text, raw, language, src)
        module_form = language == "python" and _is_module_form(
            stmt_node, module_nodes[0], src, load_names
        )
        for imp in found:
            imp.type_only, imp.deferred, imp.guarded = kind
            imp.scopes = scopes
            imp.module_form = module_form
            imp.line = stmt_node.start_point[0] + 1
        seen_imports[dedup_key] = found
        imports.extend(found)

    if rules.finalize is not None:
        imports = rules.finalize(imports)
    if language in _DOC_ONLY_LANGUAGES and imports and first_stmt_node is not None:
        _mark_doc_only_imports(imports, _root_node(first_stmt_node), src, symbols=symbols)
    return imports


def _is_module_form(
    stmt_node: Node, module_node: Node, src: str, load_names: list[frozenset[str]]
) -> bool:
    """``import b`` whose bound name no module-level code mentions at load.

    *load_names* caches the file's load-time names after the first call.
    """
    if stmt_node.type != "import_statement":
        return False
    if not load_names:
        root = stmt_node
        while root.parent is not None:
            root = root.parent
        load_names.append(python_load_time_names(root, src))
    return python_bound_module_name(module_node, src) not in load_names[0]
