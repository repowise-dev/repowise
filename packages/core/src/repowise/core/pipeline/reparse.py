"""Re-parse a repo for ASTs + source bytes without rebuilding the graph.

The scoped-generation and upgrade flows rehydrate the dependency graph from SQL
(no re-resolution, no centrality recompute) but still need live ``ParsedFile``
ASTs and the raw source bytes the generator consumes. This is the one
unavoidable re-work: parsing is parse-cache-backed, so unchanged files skip
tree-sitter. The parse and document caches are only read here, never written:
scoped generation runs this in a worker thread that can overlap an ``update``
saving the same caches, and the later save would discard the other's entries.

Kept env-agnostic — the traversal flags are passed in rather than read from
``.repowise/state.json`` here, so the OSS CLI, the OSS server, and hosted can each
resolve those flags their own way and share this parser.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def reparse_repo(
    repo_path: Path,
    exclude_patterns: list[str],
    *,
    include_submodules: bool = False,
    include_nested_repos: bool = False,
) -> tuple[list[Any], dict[str, bytes], Any]:
    """Parse files for ASTs + source bytes WITHOUT building/resolving the graph.

    Returns ``(parsed_files, source_map, repo_structure)``. Unreadable or
    unparseable files are skipped, exactly as ``repowise init`` does.

    ``include_submodules`` / ``include_nested_repos`` must match the semantics of
    the original index — a fast index built with ``--include-submodules`` must
    not drop submodule files from the docs re-parse.
    """
    from repowise.core.ingestion import FileTraverser
    from repowise.core.pipeline.phases.ingestion import (
        _collect_parsed,
        _merge_parse_results,
        _read_sources,
        _split_cached,
        macro_facts_of,
        parse_guarded,
        report_parse_failures,
    )

    traverser = FileTraverser(
        repo_path,
        extra_exclude_patterns=exclude_patterns or None,
        include_submodules=include_submodules,
        include_nested_repos=include_nested_repos,
    )
    file_infos = list(traverser.traverse())
    # The same FileInfo objects: the structure stamps launchers onto them.
    repo_structure = traverser.get_repo_structure(file_infos)

    fi_and_bytes = _read_sources(file_infos, None)
    # Read init/update's extractor-aware caches; leave writing them to those runs.
    macro_facts = macro_facts_of(Path(repo_path), fi_and_bytes)
    _cache, cached_hits, to_parse, _skipped = _split_cached(
        repo_path, fi_and_bytes, None, write_cache=False, macro_facts=macro_facts
    )
    results = parse_guarded(to_parse, macro_facts=macro_facts)
    report_parse_failures(to_parse, results)
    merged = _merge_parse_results(cached_hits, to_parse, results, None)
    # Unreadable / unparseable files are skipped, as in init.
    parsed_files, source_map = _collect_parsed(fi_and_bytes, merged)
    return parsed_files, source_map, repo_structure
