"""Java and Kotlin imports that only a comment uses.

``import a.b.Config;`` written for a ``{@link Config}`` or a KDoc ``[Config]``
is linked like any import, though no code depends on ``Config``. Its edge gets
``hint_source="doc_comment"``: the target stays reachable, and the edge is no
use of it and closes no cycle.

Only imports of types are read: a lower-case Kotlin name can be used with no
mention in the code (``getValue`` behind a ``by``). Scala is left out for the
same reason, as an implicit class is used without its name.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from ..cohesion import DOC_COMMENT_HINT
from ..source_mask import split_jvm_comments

if TYPE_CHECKING:
    import networkx as nx

    from ..models import ParsedFile

_LANGUAGES = frozenset({"java", "kotlin"})
_IMPORT_RE = re.compile(r"^[ \t]*import\s[^;\n]*", re.MULTILINE)
_WORD_RE = re.compile(r"\w+")


def mark_comment_only_imports(
    graph: nx.DiGraph, parsed_files: dict[str, ParsedFile], texts: dict[str, str]
) -> int:
    """Hint the import edges out of each file of *texts* that only its comments
    use. Returns how many were hinted."""
    marked = 0
    for path, text in texts.items():
        edges = _type_import_edges(graph, parsed_files, path)
        if not edges:
            continue
        code, comments = split_jvm_comments(text)
        mentioned = set(_WORD_RE.findall(comments))
        used = set(_WORD_RE.findall(_IMPORT_RE.sub("", code)))
        for target, names in edges:
            # A sibling of the imported type, declared in the same file, may
            # be used through a wildcard or the package.
            in_target = {s.name for s in parsed_files[target].symbols if s.parent_name is None}
            if names & mentioned and used.isdisjoint(names | in_target):
                graph[path][target]["hint_source"] = DOC_COMMENT_HINT
                marked += 1
    return marked


def _type_import_edges(
    graph: nx.DiGraph, parsed_files: dict[str, ParsedFile], path: str
) -> list[tuple[str, set[str]]]:
    """``(target, names)`` of each unhinted import edge from *path* to a repo
    file that names types only. An aliased type is named by both its names."""
    parsed = parsed_files[path]
    if parsed.file_info.language not in _LANGUAGES or path not in graph:
        return []
    aliases: dict[str, set[str]] = {}
    for binding in (b for imp in parsed.imports for b in imp.bindings):
        aliases.setdefault(binding.exported_name or "", set()).add(binding.local_name)
    edges = []
    for _, target, data in graph.out_edges(path, data=True):
        names = data.get("imported_names") or []
        if target in parsed_files and _is_plain_import(data) and _all_types(names):
            edges.append((target, set(names).union(*(aliases.get(n, ()) for n in names))))
    return edges


def _is_plain_import(data: dict[str, Any]) -> bool:
    return data.get("edge_type") == "imports" and not data.get("hint_source")


def _all_types(names: Iterable[str]) -> bool:
    return bool(names) and all(name[:1].isupper() for name in names)
