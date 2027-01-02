"""Rebuild the repo graph and re-index git metadata for the changed files."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import Any

from repowise.core.gc_pause import cyclic_gc_paused
from repowise.core.pipeline.phase_timing import PhaseTimings, timed

from ._common import LogFn, _noop_log, logger
from .changes import (
    FAILED,
    NO_SNAPSHOT,
    REPAIR,
    SHORT_GRAPH,
    GraphDelta,
    Unknown,
    compare_graphs,
    moved_counts,
)
from .loaders import rank_fresh_git_rows


def _with_macro_reparsed(
    changed_paths: set[str] | None, macro_reparsed: set[str]
) -> set[str] | None:
    """*changed_paths* plus the multi-arm files whose parse changed with the facts, not their bytes."""
    if changed_paths is None or not macro_reparsed:
        return changed_paths
    return set(changed_paths) | macro_reparsed


def persisted_paths(file_diffs: list, graph_builder: Any) -> list[str]:
    """The diffed paths, plus each multi-arm file the update re-parsed for new macro facts.

    Such a file's ``#define`` arm can move with an edit to another header or to
    the compilation database, so its stored symbols are rewritten with the diff's.
    """
    paths = [fd.path for fd in file_diffs]
    moved = getattr(graph_builder, "macro_reparsed_paths", frozenset()) - set(paths)
    return paths + sorted(moved)


def build_filtered_changed_paths(file_diffs: list, exclude_patterns: list[str]) -> list[str]:
    """Extract paths from file_diffs, filtering out excluded patterns."""
    paths = [fd.path for fd in file_diffs]
    if not exclude_patterns:
        return paths
    excluded = _excluded_path_filter(exclude_patterns)
    return [p for p in paths if not excluded(p)]


def _excluded_path_filter(exclude_patterns: list[str]):
    """A membership predicate for the walk's exclude patterns; never matches when empty."""
    if not exclude_patterns:
        return lambda _path: False
    import pathspec

    spec = pathspec.PathSpec.from_lines("gitwildmatch", exclude_patterns)
    return lambda path: spec.match_file(path)


def _record_structural_episodes(repo_path: Any, traverser: Any) -> None:
    """Best-effort structural episodes from the walk, without the formatter check."""
    try:
        from repowise.core.precedent.structural import record_structural_episodes

        record_structural_episodes(repo_path, traverser, allow_formatter_check=False)
    except Exception:
        pass


def _report_unavailable_grammars(to_parse: list, log: LogFn) -> None:
    """Name each runtime grammar the misses need that will not load, once, before the pool.

    Loading here also fills the grammar cache before the parse workers start.
    Best-effort: a reporting failure must not stop an update.
    """
    from collections import Counter

    try:
        from repowise.core.ingestion.parser import unavailable_runtime_grammars
        from repowise.core.ingestion.parser.grammars import runtime_grammar_warning

        counts = Counter(item[0].language for _idx, item, _hash in to_parse)
        for tag, reason in unavailable_runtime_grammars(counts):
            log(f"[yellow]{runtime_grammar_warning(tag, reason, counts[tag])}[/yellow]")
    except Exception:
        logger.debug("update_grammar_preflight_failed", exc_info=True)


def _parse_misses(
    cached_hits: dict[int, Any],
    to_parse: list,
    parse_cache: Any,
    timings: PhaseTimings | None,
    log: LogFn = _noop_log,
    macro_facts: Any = None,
) -> dict[int, Any]:
    """Parse the parse-cache misses and merge them over the cached hits by index.

    Misses go through init's deadline pool, so one file that never finishes
    parsing costs this update one deadline instead of hanging it. An update
    whose files are all cached starts no pool.
    """
    from repowise.core.pipeline.phases.ingestion import (
        _cache_parsed,
        parse_guarded,
        report_parse_failures,
    )

    merged: dict[int, Any] = dict(cached_hits)
    _report_unavailable_grammars(to_parse, log)
    with timed(timings, "rebuild.parse"):
        results = parse_guarded(to_parse, macro_facts=macro_facts)
    for (idx, _item, content_hash), parsed in zip(to_parse, results, strict=True):
        if isinstance(parsed, tuple | BaseException):
            continue
        parsed.content_hash = content_hash
        merged[idx] = parsed
        if content_hash:
            _cache_parsed(parse_cache, parsed, content_hash)
    message = report_parse_failures(to_parse, results)
    if message:
        log(f"[yellow]{message}[/yellow]")
    return merged


def _add_parsed_files(
    graph_builder: Any,
    fi_and_bytes: list,
    merged: dict[int, Any],
    collect_sources: bool,
) -> tuple[list, dict[str, bytes], int]:
    """Add every parsed file to the graph, in read order.

    Returns ``(parsed_files, source_map, unparsed)``, where ``unparsed`` counts
    the read files that have no parse result.
    """
    parsed_files: list = []
    source_map: dict[str, bytes] = {}
    unparsed = 0
    for idx, (fi, source) in enumerate(fi_and_bytes):
        parsed = merged.get(idx)
        if parsed is None:
            unparsed += 1
            continue
        parsed_files.append(parsed)
        if collect_sources:
            source_map[fi.path] = source
        graph_builder.add_file(parsed)
    return parsed_files, source_map, unparsed


def _manifest_sources(file_bytes: list, merged: dict[int, Any]) -> dict[str, bytes]:
    """The bytes of every parsed JSON file: the manifests that map imports to paths."""
    return {
        fi.path: source
        for idx, (fi, source) in enumerate(file_bytes)
        if (parsed := merged.get(idx)) is not None and parsed.file_info.language == "json"
    }


def _add_synthetic_edges(
    repo_path: Any,
    graph_builder: Any,
    file_infos: list,
    source_map: dict[str, bytes],
    log: LogFn,
    timings: PhaseTimings | None,
) -> None:
    """Add the framework-aware and dynamic-hint edges to a built graph.

    Sets ``graph_builder.synthetic_edges_complete`` to whether both passes ran,
    so the edge write knows the graph is missing their edges this time.
    """
    graph_builder.synthetic_edges_complete = True
    # Add framework-aware synthetic edges (conftest, Django, FastAPI, Flask).
    # Best-effort, but not silent: the update path has to report the failure the
    # init path reports, or an index degrades differently depending on how it
    # was built and nothing says which.
    try:
        from repowise.core.ingestion.tech_stack import detect_tech_stack

        with timed(timings, "rebuild.framework"):
            tech_items = detect_tech_stack(repo_path, graph_builder.build_units)
            fw_count = graph_builder.add_framework_edges([item.name for item in tech_items])
        if fw_count:
            log(f"Framework edges added: [cyan]{fw_count}[/cyan]")
    except Exception as fw_exc:
        graph_builder.synthetic_edges_complete = False
        logger.warning("framework_edges_failed", error=str(fw_exc))
        log(
            f"[yellow]Framework edge detection skipped: {fw_exc}; framework-invoked "
            "symbols will have no callers in the graph and may read as dead.[/yellow]"
        )

    # Add dynamic-hint edges, mirroring the init pipeline's ingestion phase.
    # Without this the update-built graph was missing every dynamic edge the
    # init graph had: metrics computed on update diverged from init's, and
    # the first post-init update could never hit the centrality cache.
    try:
        from repowise.core.ingestion.dynamic_hints import HintRegistry

        with timed(timings, "rebuild.dynamic_hints"):
            dynamic_edges = HintRegistry().extract_all(
                Path(repo_path),
                dotnet_index=graph_builder.dotnet_index,
                file_paths=[fi.path for fi in file_infos],
                source_map=source_map or None,
                cache_dir=getattr(graph_builder, "_cache_dir", None),
            )
            graph_builder.add_dynamic_edges(dynamic_edges)
        if dynamic_edges:
            log(f"Dynamic hint edges added: [cyan]{len(dynamic_edges)}[/cyan]")

    except Exception as exc:
        graph_builder.synthetic_edges_complete = False
        logger.warning("dynamic_hints_extraction_failed", error=str(exc))
        log(
            f"[yellow]Dynamic hint extraction failed: {exc}. Dynamic edges "
            "will be missing from this update.[/yellow]"
        )


def _plan_graph_patch(
    repo_path: Any,
    graph_builder: Any,
    *,
    patch_requested: bool,
    seed_edges: Any | None,
    parse_cache: Any,
    parsed_files: list[Any],
    merged: dict[int, Any],
    to_parse: list[tuple[int, tuple, str]],
    changed_paths: set[str] | None,
    traversed_paths: set[str],
    manifest_sources: dict[str, bytes],
    presence_changed: set[str] | None = None,
    current_inputs: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, tuple] | None]:
    """Return the safe patch plan and restored-import cache, if eligible."""
    from dataclasses import replace

    from .resolution_cache import load_cache
    from .surface import PatchPlan, plan_patch

    if not patch_requested:
        return PatchPlan(False, reason="feature disabled"), None
    if seed_edges is None:
        return PatchPlan(False, reason="no valid persisted graph snapshot"), None
    if parse_cache is None:
        return PatchPlan(False, reason="no parse cache"), None

    changed = _fresh_changes(parse_cache, merged, to_parse)
    saved = load_cache(Path(repo_path) / ".repowise")
    settled = _settled_paths(parsed_files, saved.resolutions or {})
    unparsed = _unparsed_changes(
        parse_cache, parsed_files, changed, changed_paths, traversed_paths, settled
    )
    if unparsed is None:
        return (
            PatchPlan(
                False,
                reason="detected changes include unparsed files or do not match the parse cache",
            ),
            None,
        )
    # Whether the walk indexes other files than the last build did, beyond
    # the ones the diff added, deleted or renamed.
    indexed = {pf.file_info.path for pf in parsed_files}
    moved = indexed ^ parse_cache.known_paths()
    index_moved = presence_changed is None or bool(moved - presence_changed)
    refusal, cleared = _checked_non_source(
        repo_path,
        graph_builder,
        unparsed,
        changed,
        parse_cache,
        presence_changed,
        current_inputs=current_inputs,
        saved=saved,
        moved=moved,
        index_moved=index_moved,
    )
    if refusal is not None:
        return PatchPlan(False, reason=refusal), None

    patch_plan = plan_patch(
        parse_cache=parse_cache,
        parsed_files=parsed_files,
        changed=changed,
        traversed_paths=traversed_paths,
        seed_nodes=seed_edges.get("nodes", ()),
        cleared=cleared,
        manifest_sources=manifest_sources,
    )
    if not patch_plan.eligible:
        return patch_plan, None

    # An import may land on a file added or removed outside the index, so the
    # plan refreshes before it resolves the unchanged files' imports again.
    if unparsed.intersection(presence_changed or ()):
        patch_plan = replace(patch_plan, refresh=True, unindexed_moved=True)
    patch_plan, kept = _plan_with_resolutions(
        repo_path,
        graph_builder,
        patch_plan,
        saved,
        parsed_files=parsed_files,
        seed_edges=seed_edges,
    )
    return _refreshed_for_non_source(patch_plan, bool(unparsed or cleared)), kept


def _fresh_changes(
    parse_cache: Any, merged: dict[int, Any], to_parse: list[tuple[int, tuple, str]]
) -> dict[str, Any]:
    """The parse-cache misses whose parse differs from the last run's, by path.

    A file whose grammar is unavailable misses on every run so that it parses
    properly once the grammar loads. While it still has none and its bytes
    are those the last run saw, its parse is the last run's: not a change.
    """
    changed: dict[str, Any] = {}
    for idx, (fi, _source), content_hash in to_parse:
        parsed = merged.get(idx)
        if parsed is None:
            continue
        if parsed.grammar_missing and parse_cache.was_unparsed(fi.path, content_hash):
            continue
        changed[fi.path] = parsed
    return changed


def _settled_paths(parsed_files: list[Any], resolutions: dict[str, tuple]) -> set[str]:
    """The files the seed graph already holds at their current content.

    A diff is taken against a commit, so it reports an uncommitted edit again
    on every update after the one that indexed it, and once more when it is
    committed. The parse cache alone cannot tell: a build that never saved its
    graph fills it too. Resolutions can: they are never saved beside an older
    graph snapshot.
    """
    return {
        pf.file_info.path
        for pf in parsed_files
        if pf.content_hash
        and (entry := resolutions.get(pf.file_info.path)) is not None
        and entry[0] == pf.content_hash
    }


def _unparsed_changes(
    parse_cache: Any,
    parsed_files: list[Any],
    changed: dict[str, Any],
    changed_paths: set[str] | None,
    traversed_paths: set[str],
    settled: set[str],
) -> set[str] | None:
    """Detected changes the walk did not index now or before; ``None`` on a mismatch.

    A mismatch is a parse miss the diff did not report, or a detected change
    to an indexed file that has no fresh parse and is not *settled*.
    """
    known = parse_cache.known_paths()
    detected = set(changed) if changed_paths is None else set(changed_paths)
    # A deleted file has no parse; plan_patch decides whether its removal is safe.
    detected -= known - {pf.file_info.path for pf in parsed_files}
    unparsed = detected - set(changed) - settled
    if set(changed) - detected or unparsed & (traversed_paths | known):
        return None
    return unparsed


def _checked_non_source(*args: Any, **kwargs: Any) -> tuple[str | None, frozenset[str]]:
    """:func:`_plan_non_source`, where a checker bug costs a full build, not the update."""
    try:
        return _plan_non_source(*args, **kwargs)
    except Exception as exc:
        logger.warning("graph_patch_config_check_failed", error=str(exc))
        return f"config check failed: {exc}", frozenset()


def _refreshed_for_non_source(patch_plan: Any, non_source: bool) -> Any:
    """*patch_plan*, refreshing when the update cleared config, data or unindexed files.

    The framework and dynamic-hint edges are then re-derived over the whole
    graph rather than trusted from the seed: a config reader the gate does
    not know of costs a slower patch, not a stale edge.
    """
    from dataclasses import replace

    if not (patch_plan.eligible and non_source) or patch_plan.refresh:
        return patch_plan
    return replace(patch_plan, refresh=True)


def _plan_non_source(
    repo_path: Any,
    graph_builder: Any,
    unparsed: set[str],
    changed: dict[str, Any],
    parse_cache: Any,
    presence_changed: set[str] | None,
    *,
    current_inputs: dict[str, Any] | None,
    saved: Any,
    moved: set[str],
    index_moved: bool = True,
) -> tuple[str | None, frozenset[str]]:
    """Check the update's config, data and unindexed files (:mod:`.config_inputs`).

    *moved* are the paths indexed now or by the last build, but not both; *saved* is
    what that build left (:class:`~.resolution_cache.SavedBuild`).
    """
    from repowise.core.ingestion.cpp_active_arms import database_reads

    from .config_inputs import config_like_refusal, decides_from_folders, plan_non_source_changes

    root = Path(repo_path)
    if read := database_reads(root, {*unparsed, *changed, *(presence_changed or ())}):
        return f"{min(read)}: a compile database reads this file", frozenset()
    resolver = getattr(graph_builder, "_tsconfig_resolver", None)
    config_reads = set(saved.build_reads)
    for path in getattr(resolver, "read_paths", ()):
        try:
            config_reads.add(Path(path).resolve().relative_to(root.resolve()).as_posix())
        except ValueError:
            continue
    # A reader may spell a path in another case than git does, where the disk allows it.
    folded = {path.casefold() for path in config_reads}
    config_reads.update(
        p for p in {*unparsed, *changed, *(presence_changed or ())} if p.casefold() in folded
    )
    folders_decide = decides_from_folders(
        pf.file_info.language for pf in graph_builder._parsed_files.values()
    )
    refusal, cleared = plan_non_source_changes(
        unparsed=unparsed,
        changed=changed,
        previous_parse=lambda path, parsed: parse_cache.previous_entry(
            path, exclude_hash=parsed.content_hash
        ),
        presence_changed=presence_changed,
        config_reads=config_reads,
        current=current_inputs,
        record=saved.config_inputs,
        index_moved=index_moved,
        root=root,
        folders_decide=folders_decide,
    )
    if refusal is None:
        removed = {p: parse_cache.previous_entry(p, exclude_hash="") for p in moved - set(changed)}
        refusal = config_like_refusal(
            {p: parsed.file_info.language for p, parsed in {**removed, **changed}.items() if parsed},
            moved,
            config_reads,
            presence_changed,
            root,
            folders_decide,
        )
    return refusal, (frozenset() if refusal else cleared)


def _with_field_changes(graph_builder: Any, patch_plan: Any, resolutions: dict) -> Any:
    """*patch_plan*, made refreshing when an edit changed the field types a class declares.

    Another file's ``obj.field.method()`` is typed from those declarations,
    which no parse surface records: the files that spell a changed field must
    be re-resolved too.
    """
    from dataclasses import replace

    from .affected import changed_field_names
    from .surface import PatchPlan

    parsed_files = graph_builder._parsed_files
    paths = (*patch_plan.scope, *patch_plan.removed)
    c_paths = [p for p in paths if p in parsed_files and parsed_files[p].file_info.language in ("c", "cpp")]
    names = changed_field_names(parsed_files, graph_builder._source_map, c_paths, resolutions)
    others = changed_field_names(
        parsed_files, graph_builder._source_map, [p for p in paths if p not in c_paths], resolutions
    )
    if names is None or others is None:
        return PatchPlan(
            False, reason="an edited file's field record cannot be compared or scoped by name"
        )
    if not names and not others:
        return patch_plan
    # A C/C++ file's fields and facts are read through source text only by
    # C/C++ files (see ``PatchPlan.include_only``).
    include_only = (patch_plan.include_only | names) - others - (patch_plan.names - patch_plan.include_only)
    return replace(
        patch_plan, refresh=True, names=patch_plan.names | names | others, include_only=include_only
    )


def _refined_plan(
    graph_builder: Any,
    patch_plan: Any,
    seed_edges: Any,
    resolutions: dict[str, tuple],
    engine_reads: bytes | None,
) -> Any:
    """*patch_plan* checked for retyped fields and, when refreshing, widened to its reach.

    Either way it is then widened to the files whose package calls a changed
    set of top-level names reaches.

    A failure here is a planner bug: it costs a full build, not the update.
    """
    from dataclasses import replace

    from .affected import expand_scope, with_root_changes
    from .surface import PatchPlan

    try:
        patch_plan = _with_field_changes(graph_builder, patch_plan, resolutions)
        if patch_plan.refresh:
            patch_plan = expand_scope(
                graph_builder,
                patch_plan,
                seed=seed_edges,
                resolutions=resolutions,
                engine_reads=engine_reads,
            )
        patch_plan = replace(patch_plan, engine_reads=engine_reads)
        return with_root_changes(graph_builder, patch_plan, resolutions, engine_reads)
    except Exception as exc:
        logger.warning("graph_patch_scope_failed", error=str(exc))
        return PatchPlan(False, reason=f"patch planning failed: {exc}")


def _plan_with_resolutions(
    repo_path: Any,
    graph_builder: Any,
    patch_plan: Any,
    saved: Any,
    *,
    parsed_files: list[Any],
    seed_edges: Any,
) -> tuple[Any, dict[str, tuple] | None]:
    """Accept an eligible plan only when saved resolutions cover every unchanged file.

    A refreshing plan is then widened to every file its edit reaches.
    """
    from repowise.core.ingestion.build_reads import paths_inside, recording_opens

    from .resolution_cache import covers
    from .surface import PatchPlan

    resolutions = saved.resolutions
    if covers(resolutions, parsed_files, patch_plan.scope):
        # The resolvers keep what they read here, so the build may not open it again.
        with recording_opens() as opened:
            patch_plan = _refined_plan(
                graph_builder, patch_plan, seed_edges, resolutions, saved.engine_reads
            )
        graph_builder.build_reads |= paths_inside(repo_path, opened)
        return patch_plan, (resolutions if patch_plan.eligible else None)
    if resolutions is None:
        return PatchPlan(False, reason="no import resolution cache from this parser version"), None

    missing_path = next(
        (
            pf.file_info.path
            for pf in parsed_files
            if pf.file_info.path not in patch_plan.scope
            and (
                pf.file_info.path not in resolutions
                or resolutions[pf.file_info.path][0] != pf.content_hash
            )
        ),
        None,
    )
    reason = "saved import resolutions do not cover every unchanged file"
    if missing_path:
        reason = f"{missing_path}: {reason}"
    return PatchPlan(False, reason=reason), None


def _wire_graph_builder(
    graph_builder: Any,
    repo_path: Any,
    *,
    include_submodules: bool,
    include_nested_repos: bool,
    source_map: dict[str, bytes],
    pytest_roots: Any,
) -> None:
    """Attach repo-wide resolvers and source context needed by either build path."""
    from repowise.core.ingestion import wire_tsconfig_resolver

    wire_tsconfig_resolver(
        graph_builder,
        repo_path,
        include_submodules=include_submodules,
        include_nested_repos=include_nested_repos,
    )
    graph_builder.set_source_map(source_map)
    graph_builder.set_pytest_roots(pytest_roots)


def _build_graph_with_plan(
    graph_builder: Any,
    *,
    patch_plan: Any,
    resolutions: dict[str, tuple] | None,
    parsed_files: list[Any],
    seed_edges: Any | None,
    timings: PhaseTimings | None,
    log: LogFn,
) -> None:
    """Run the scoped or full resolver build and record its specific timing."""
    if patch_plan.eligible:
        from .resolution_cache import restore_resolutions

        with timed(timings, "rebuild.graph.patch"):
            restore_resolutions(
                resolutions, parsed_files, patch_plan.scope, graph_builder.import_resolutions
            )
            seeded = graph_builder.seed_graph_snapshot(
                seed_edges, drop_paths=patch_plan.removed, scope=patch_plan.scope
            )
            log(
                f"Patching the graph: re-resolving {len(patch_plan.scope)} file(s), "
                f"reusing {seeded:,} edges"
            )
            graph_builder.build(scope=patch_plan.scope, refresh_global=patch_plan.refresh)
        return

    with timed(timings, "rebuild.graph.full"):
        if seed_edges is not None:
            widest = f" (widest name: {patch_plan.widest_name})" if patch_plan.widest_name else ""
            log(f"[yellow]Full graph rebuild: {patch_plan.reason}{widest}[/yellow]")
        graph_builder.build()


def _opened_verdict(graph_builder: Any, presence_changed: Collection[str] | None) -> Any:
    """A refusal when the patch opened an added or removed file that is not source.

    The last build could not have recorded it: a step found it some other way
    than by trying to open it, and may owe the unchanged files a new answer.
    """
    from .config_inputs import is_config_like
    from .include_reach import ReachVerdict

    parsed_files = graph_builder._parsed_files
    folded = {path.casefold() for path in graph_builder.build_reads}
    for path in sorted(p for p in presence_changed or () if p.casefold() in folded):
        parsed = parsed_files.get(path)
        if parsed is None or is_config_like(parsed.file_info.language):
            return ReachVerdict(f"{path}: the graph build opens this file, which was added or removed")
    return None


def _include_reach_verdict(graph_builder: Any, seed_edges: Any, plan: Any) -> Any:
    """What a patched graph needs to equal a full build (:mod:`.include_reach`).

    A checker failure is a refusal: it costs a full build, not a wrong graph.
    """
    from .affected import _scope_refusal
    from .include_reach import ReachVerdict, include_reach_verdict

    parsed_files, scope = graph_builder._parsed_files, plan.scope
    try:
        verdict = include_reach_verdict(
            graph_builder._graph, seed_edges, parsed_files, scope, plan.engine_reads
        )
        too_wide = verdict.widen and _scope_refusal({*scope, *verdict.widen}, parsed_files)
        return ReachVerdict(too_wide) if too_wide else verdict
    except Exception as exc:
        logger.warning("graph_patch_reach_check_failed", error=str(exc))
        return ReachVerdict(f"include reach check failed: {exc}")


def _next_graph_attempt(
    verdict: Any, widen: frozenset[str], log: LogFn
) -> tuple[str | None, frozenset[str]] | None:
    """``(refusal, widen)`` for the next build after *verdict*, or ``None`` when done.

    A moved include reach is answered by one wider patch, else a full build.
    """
    if verdict is None or (verdict.refusal is None and not verdict.widen):
        return None
    if verdict.refusal is None and not widen:
        count = len(verdict.widen)
        log(f"Re-patching with {count} file(s) that resolve into a file whose includes moved")
        return None, verdict.widen
    return verdict.refusal or "include reach moved again after widening the patch", widen


def _traverse_repo(
    repo_path: Any,
    exclude_patterns: list[str],
    *,
    include_submodules: bool,
    include_nested_repos: bool,
    read_only: bool,
    timings: PhaseTimings | None,
) -> tuple[Any, list[Any], Any, list[str]]:
    """Walk once, build file metadata, and derive repo structure.

    Also returns every walked path, indexed or not, relative to the repo.
    """
    import os

    from repowise.core.ingestion import FileTraverser

    traverser = FileTraverser(
        repo_path,
        extra_exclude_patterns=exclude_patterns or None,
        include_submodules=include_submodules,
        include_nested_repos=include_nested_repos,
        records_dir=None if read_only else Path(repo_path) / ".repowise",
    )
    with timed(timings, "rebuild.traverse"):
        all_paths = list(traverser._walk())
        file_infos = [info for info in traverser.describe(all_paths) if info is not None]
        repo_structure = traverser.get_repo_structure(file_infos)
    # ``_walk`` joins every path onto the root, so slicing the root off is
    # ``relative_to`` without building a Path per walked file.
    cut = len(str(traverser.repo_root).rstrip(os.sep)) + 1
    walked = [str(path)[cut:].replace(os.sep, "/") for path in all_paths]
    return traverser, file_infos, repo_structure, walked


def _read_and_parse_misses(
    repo_path: Any,
    file_infos: list[Any],
    stats: Any,
    *,
    read_only: bool,
    timings: PhaseTimings | None,
    log: LogFn,
) -> tuple[Any, list[tuple], dict[int, Any], list[tuple[int, tuple, str]]]:
    """Read sources, split cache hits/misses, then parse only the misses.

    A document whose Markdown is over the ceiling leaves *file_infos* in place,
    so it drops out of the index scope like a file the walk skipped.
    """
    from repowise.core.pipeline.phases.ingestion import (
        _read_sources,
        _skipped_source_line,
        _split_cached,
        drop_skipped_documents,
        macro_facts_of,
        write_skipped_files_report,
    )

    with timed(timings, "rebuild.read"):
        file_bytes = _read_sources(file_infos, None)
        # The same facts init computes: a change re-keys exactly the files that read them.
        macro_facts = macro_facts_of(Path(repo_path), file_bytes)
        parse_cache, cached_hits, to_parse, skipped = _split_cached(
            Path(repo_path), file_bytes, None, write_cache=not read_only, macro_facts=macro_facts
        )
    drop_skipped_documents(file_infos, stats, skipped)
    for record in skipped:
        log(f"[yellow]{_skipped_source_line(record).strip()}[/yellow]")
    if read_only:
        parse_cache = None
    else:
        write_skipped_files_report(Path(repo_path), stats)
    merged = _parse_misses(
        cached_hits, to_parse, parse_cache, timings, log, macro_facts=macro_facts
    )
    # A multi-arm file that missed the cache (new bytes or new facts) re-picked its arm.
    facts_files = macro_facts.files if macro_facts is not None else frozenset()
    macro_reparsed = {
        fi.path
        for _idx, (fi, _source), content_hash in to_parse
        if fi.path in facts_files
        or (parse_cache is not None and parse_cache.keyed_on_facts_before(fi.path, content_hash))
    }
    return parse_cache, file_bytes, merged, to_parse, macro_reparsed


def _new_update_graph_builder(
    repo_path: Any,
    exclude_patterns: list[str],
    *,
    read_only: bool,
    include_submodules: bool,
    include_nested_repos: bool,
    traverser: Any,
    file_infos: list[Any],
) -> Any:
    """Create the graph builder and attach traversal metadata used downstream."""
    from repowise.core.ingestion import GraphBuilder
    from repowise.core.workspace.update import get_head_commit

    builder = GraphBuilder(
        repo_path,
        exclude_patterns=exclude_patterns,
        centrality_cache_dir=None if read_only else Path(repo_path) / ".repowise",
        head_commit=get_head_commit(Path(repo_path)),
        include_submodules=include_submodules,
        include_nested_repos=include_nested_repos,
    )
    builder.console_scripts = traverser.console_script_names
    builder.traversal_stats = traverser.stats
    builder.traversed_file_paths = {file_info.path for file_info in file_infos}
    # What ``PipelineResult.walk_excludes`` is to a full index.
    builder.walk_excludes = (
        None if include_submodules or include_nested_repos else list(exclude_patterns or ())
    )
    return builder


# Nodes, edges and resolver indexes outlive the build: a collection finds no cycle to free.
@cyclic_gc_paused()
def _build_update_graph(
    repo_path: Any,
    graph_builder: Any,
    traverser: Any,
    file_bytes: list[tuple],
    merged: dict[int, Any],
    to_parse: list[tuple[int, tuple, str]],
    *,
    collect_sources: bool,
    include_submodules: bool,
    include_nested_repos: bool,
    parse_cache: Any,
    patch_requested: bool,
    seed_edges: Any | None,
    changed_paths: set[str] | None,
    presence_changed: set[str] | None,
    current_inputs: dict[str, Any] | None,
    timings: PhaseTimings | None,
    log: LogFn,
    refusal: str | None = None,
    widen: frozenset[str] = frozenset(),
) -> tuple[list[Any], dict[str, bytes], int, Any]:
    """Parse/build/resolve one update graph, preserving the patch/full timings.

    *refusal* skips the patch planning and builds in full for that reason;
    *widen* adds files to an eligible patch's scope. The last value returned
    is what a patched graph needs to equal a full build after all
    (:class:`~.include_reach.ReachVerdict`), or ``None`` for a full build.
    """
    if timings is not None:
        timings.start("rebuild.graph")
    try:
        parsed_files, source_map, unparsed = _add_parsed_files(
            graph_builder, file_bytes, merged, collect_sources
        )
        # Wired before planning: a patch that adds or removes files re-resolves
        # unchanged files' imports with the same resolvers the build uses.
        _wire_graph_builder(
            graph_builder,
            repo_path,
            include_submodules=include_submodules,
            include_nested_repos=include_nested_repos,
            source_map=source_map,
            pytest_roots=traverser.pytest_roots,
        )
        if refusal is None:
            patch_plan, resolutions = _plan_graph_patch(
                repo_path,
                graph_builder,
                patch_requested=patch_requested,
                seed_edges=seed_edges,
                parse_cache=parse_cache,
                parsed_files=parsed_files,
                merged=merged,
                to_parse=to_parse,
                changed_paths=changed_paths,
                traversed_paths=graph_builder.traversed_file_paths,
                presence_changed=presence_changed,
                current_inputs=current_inputs,
                manifest_sources=_manifest_sources(file_bytes, merged),
            )
            if widen and patch_plan.eligible:
                from dataclasses import replace

                patch_plan = replace(patch_plan, scope=tuple(sorted({*patch_plan.scope, *widen})))
        else:
            from .surface import PatchPlan

            patch_plan, resolutions = PatchPlan(False, reason=refusal), None
        graph_builder.patch_plan = patch_plan
        _build_graph_with_plan(
            graph_builder,
            patch_plan=patch_plan,
            resolutions=resolutions,
            parsed_files=parsed_files,
            seed_edges=seed_edges,
            timings=timings,
            log=log,
        )
        verdict = (
            _opened_verdict(graph_builder, presence_changed)
            or _include_reach_verdict(graph_builder, seed_edges, patch_plan)
            if patch_plan.eligible
            else None
        )
        return parsed_files, source_map, unparsed, verdict
    finally:
        if timings is not None:
            timings.stop("rebuild.graph")


def build_repo_graph(
    repo_path: Any,
    exclude_patterns: list[str],
    *,
    collect_sources: bool = False,
    include_submodules: bool = False,
    include_nested_repos: bool = False,
    log: LogFn | None = None,
    timings: PhaseTimings | None = None,
    read_only: bool = False,
    seed_edges: Any | None = None,
    changed_paths: set[str] | None = None,
    patch_requested: bool = False,
    cache_resolutions: bool = False,
    presence_changed: set[str] | None = None,
) -> tuple[list, dict[str, bytes], Any, Any, int]:
    """Traverse + parse the repo and build the graph (+ framework-aware edges).

    Shared by the incremental rebuild path (:func:`rebuild_graph_and_git`),
    the config-triggered re-score path and the commands that analyze the
    working tree live, so all of them build the same graph from the same
    parser and the same synthetic edge steps.

    ``read_only`` is for those live commands: the parse cache is read but
    never written, and no structural episodes or centrality cache are kept.

    Files that fail to read/parse are skipped and reported as a count rather than
    swallowed silently. ``source_map`` is populated only when ``collect_sources``
    is set; every path that persists the graph sets it, since the framework-edge
pass reads the sources.

    ``seed_edges`` is the last full graph snapshot. ``patch_requested`` says
    the incremental graph feature is enabled, including when a cache miss forces
    the safe full-build fallback. ``cache_resolutions`` opts into writing the
    supporting per-file import cache. ``changed_paths`` is the
    complete source/config diff from the update detector; deleted files and
    edits an earlier update indexed aside, it must exactly match the parsed
    cache misses before a patch is considered.
    This also catches changed manifests or excluded/unparsed files, which the
    parse cache alone cannot see; ``presence_changed`` names its added, deleted
    and renamed paths (``None``: unknown), which an unindexed file must not be
    among for its edit to patch (:mod:`.config_inputs`). If the changed files'
    cross-file surface is untouched
    (:func:`~.surface.plan_patch`), only those files are re-resolved; otherwise
    the full build runs. The decision is left on ``graph_builder.patch_plan``.

    ``timings`` is the run's shared :class:`PhaseTimings` table; each step
    below records into it under a ``rebuild.*`` name. ``None`` records nothing.

    Returns ``(parsed_files, source_map, graph_builder, repo_structure,
    file_count)``.
    """
    log = log or _noop_log

    traverser, file_infos, repo_structure, walked = _traverse_repo(
        repo_path,
        exclude_patterns,
        include_submodules=include_submodules,
        include_nested_repos=include_nested_repos,
        read_only=read_only,
        timings=timings,
    )

    # What the build is about to read from its manifests, taken before it reads
    # them: an edit racing the build then leaves the record older, not newer.
    current_inputs = None
    if not read_only and (patch_requested or cache_resolutions):
        from .config_inputs import record_inputs

        current_inputs = record_inputs(
            Path(repo_path),
            walked,
            prune_nested_git=not (include_submodules or include_nested_repos),
        )

    # Structural episodes, minus the formatter check: this path is the hot one
    # (every update, plus the config-triggered re-score), so it derives only
    # what the walk has already paid for and never spawns a subprocess.
    if not read_only:
        _record_structural_episodes(repo_path, traverser)

    # Thread-pool source reads + content-hash parse cache split, shared with
    # the init parse phase: only changed files need a tree-sitter parse.
    # Cache failures degrade to all-miss (full parse), as before.
    parse_cache, fi_and_bytes, merged, to_parse, macro_reparsed = _read_and_parse_misses(
        repo_path,
        file_infos,
        traverser.stats,
        read_only=read_only,
        timings=timings,
        log=log,
    )
    changed_paths = _with_macro_reparsed(changed_paths, macro_reparsed)
    refusal, widen = None, frozenset()
    # Over every attempt: a reader with a cache opens a file in the first one alone.
    build_reads: set[str] = set()
    while True:
        # Built after the read, which can still drop a document from file_infos.
        graph_builder = _new_update_graph_builder(
            repo_path,
            exclude_patterns,
            read_only=read_only,
            include_submodules=include_submodules,
            include_nested_repos=include_nested_repos,
            traverser=traverser,
            file_infos=file_infos,
        )
        parsed_files, source_map, unparsed, verdict = _build_update_graph(
            repo_path,
            graph_builder,
            traverser,
            fi_and_bytes,
            merged,
            to_parse,
            collect_sources=collect_sources,
            include_submodules=include_submodules,
            include_nested_repos=include_nested_repos,
            parse_cache=parse_cache,
            patch_requested=patch_requested,
            seed_edges=seed_edges,
            changed_paths=changed_paths,
            presence_changed=presence_changed,
            current_inputs=current_inputs,
            timings=timings,
            log=log,
            refusal=refusal,
            widen=widen,
        )
        build_reads |= graph_builder.build_reads
        retry = _next_graph_attempt(verdict, widen, log)
        if retry is None:
            break
        refusal, widen = retry
    # The update persists these files' symbols beside the diffed ones.
    graph_builder.macro_reparsed_paths = frozenset(macro_reparsed)
    skipped = len(file_infos) - len(fi_and_bytes) + unparsed
    if not read_only and cache_resolutions:
        from .resolution_cache import save_resolutions

        save_resolutions(
            Path(repo_path) / ".repowise",
            parsed_files,
            graph_builder.import_resolutions,
            source_map,
            config_inputs=current_inputs,
            engine_reads=graph_builder.engine_reads,
            build_reads=build_reads,
        )
    if parse_cache is not None:
        with timed(timings, "rebuild.cache_save"):
            parse_cache.save()

    if skipped:
        log(f"[yellow]Skipped {skipped} file(s) that failed to parse.[/yellow]")

    _add_synthetic_edges(repo_path, graph_builder, file_infos, source_map, log, timings)
    # A refreshing patch set aside re-resolved files' co-change edges; a full
    # build adds them after every other edge, so they go back only now.
    graph_builder.restore_co_change_edges()

    # The flag init sets after its graph build, so an update renders and keeps
    # a route-declaring file's api_contract page instead of demoting it.
    from repowise.core.generation import detect_code_api_contracts

    detect_code_api_contracts(parsed_files)

    return parsed_files, source_map, graph_builder, repo_structure, len(file_infos)


async def _index_git_metadata(
    repo_path: Any,
    file_diffs: list,
    cfg: dict,
    exclude_patterns: list[str],
    graph_builder: Any,
    source_map: dict[str, bytes],
    *,
    git_tier: str | None,
    force_full_git: bool,
    retry_prune: bool,
    git_summary_sink: list[Any] | None,
    idle_decay_sink: dict[str, dict] | None,
    log: LogFn,
    timings: PhaseTimings | None,
) -> dict[str, dict]:
    """Reindex changed-file history and restore complete co-change graph edges."""
    from repowise.core.ingestion.git_indexer import GitIndexer
    from repowise.core.ingestion.git_indexer.index_paths import folder_prefix
    from repowise.core.ingestion.git_indexer.tiers import GitIndexTier
    from repowise.core.issues.sync import stored_tracker_fixes
    from repowise.core.pipeline.phases.git import label_co_change_structure

    git_meta_map: dict[str, dict] = {}
    if timings is not None:
        timings.start("rebuild.git")
    try:
        try:
            tier = GitIndexTier(git_tier) if git_tier else GitIndexTier.FULL
        except ValueError:
            tier = GitIndexTier.FULL
        prefix = folder_prefix(repo_path) if force_full_git else ""
        git_indexer = GitIndexer(
            repo_path,
            commit_limit=cfg.get("commit_limit"),
            follow_renames=cfg.get("follow_renames", False),
            exclude_patterns=exclude_patterns or None,
            tier=tier,
            tracker_fixes=await stored_tracker_fixes(repo_path),
            # A full walk of a subfolder also re-keys the episodes stored under
            # the repository's paths; elsewhere the commit capture writes them.
            record_episodes=bool(prefix),
        )
        if force_full_git:
            summary, updated_meta = await git_indexer.index_repo(
                repo_path.name, on_warning=log
            )
            # A subfolder's walk that read nothing leaves the stored history as it
            # is, still marked stale, rather than replace it with none.
            if git_summary_sink is not None and (updated_meta or not prefix):
                git_summary_sink.append(summary)
            git_meta_map = {meta["file_path"]: meta for meta in updated_meta}
            label_co_change_structure(graph_builder, git_meta_map)
            graph_builder.update_co_change_edges(git_meta_map)
            graph_builder.co_change_edges_complete = True
        else:
            git_meta_map = await _index_changed_git_files(
                git_indexer,
                file_diffs,
                exclude_patterns,
                graph_builder,
                source_map,
                idle_decay_sink=idle_decay_sink,
                log=log,
                timings=timings,
            )
    except Exception as exc:
        log(f"[yellow]Git re-index skipped: {exc}[/yellow]")
        if retry_prune:
            from .prune import PruneHoldError

            raise PruneHoldError(["Git re-index"]) from exc
        if force_full_git:
            raise
    finally:
        if timings is not None:
            timings.stop("rebuild.git")
    return git_meta_map


async def _index_changed_git_files(
    git_indexer: Any,
    file_diffs: list,
    exclude_patterns: list[str],
    graph_builder: Any,
    source_map: dict[str, bytes],
    *,
    idle_decay_sink: dict[str, dict] | None,
    log: LogFn,
    timings: PhaseTimings | None,
) -> dict[str, dict]:
    """Update changed-file git rows and rebuild co-change edges for the repo."""
    from repowise.core.pipeline.phases.git import label_co_change_structure

    changed_paths = build_filtered_changed_paths(file_diffs, exclude_patterns)
    co_change_full: dict[str, list[dict]] = {}
    updated_meta = await git_indexer.index_changed_files(
        changed_paths,
        all_files=set(source_map.keys()),
        co_change_sink=co_change_full,
        idle_decay_sink=idle_decay_sink,
        on_warning=log,
        timings=timings,
    )
    git_meta_map = {meta["file_path"]: meta for meta in updated_meta}
    with timed(timings, "rebuild.git.ranks"):
        try:
            await rank_fresh_git_rows(
                git_indexer.repo_path,
                git_meta_map,
                {} if idle_decay_sink is None else idle_decay_sink,
                file_diffs,
            )
        except Exception as exc:  # the rows are good without a rank, and persist ranks them
            log(f"[yellow]Changed files scored without their hotspot rank: {exc}[/yellow]")
    label_co_change_structure(graph_builder, git_meta_map)
    if idle_decay_sink:
        # Idle rows carry the same column and are persisted on their own path.
        label_co_change_structure(graph_builder, idle_decay_sink)
    if co_change_full:
        graph_builder.update_co_change_edges(
            {
                path: {"co_change_partners_json": partners}
                for path, partners in co_change_full.items()
            }
        )
        graph_builder.co_change_edges_complete = True
    else:
        graph_builder.update_co_change_edges(git_meta_map)
    return git_meta_map


def _graph_update_decision(
    *, enabled: bool, seed_edges: Any | None, patch_plan: Any
) -> dict[str, Any]:
    """Persistable summary of why this update patched or rebuilt the graph."""
    if not enabled:
        return {
            "enabled": False,
            "mode": "full",
            "reason": "feature disabled",
            "files": [],
        }
    if seed_edges is None:
        return {
            "enabled": True,
            "mode": "full",
            "reason": "no valid persisted graph snapshot",
            "files": [],
        }
    if getattr(patch_plan, "eligible", False) is True:
        return {
            "enabled": True,
            "mode": "patch",
            "reason": (
                "re-resolved every file the edit reaches"
                if getattr(patch_plan, "refresh", False)
                else "dependency surface unchanged"
            ),
            "files": list(patch_plan.scope),
        }
    decision = {
        "enabled": True,
        "mode": "full",
        "reason": getattr(patch_plan, "reason", None) or "patch plan unavailable",
        "files": [],
    }
    # A name from the user's code: in a field of its own, never in the reason.
    if widest := getattr(patch_plan, "widest_name", None):
        decision["widest_name"] = widest
    return decision


async def _load_update_seed(
    repo_path: Any,
    *,
    enabled: bool,
    timings: PhaseTimings | None,
    log: LogFn,
) -> tuple[Any | None, Any | None, bool]:
    """Load and invalidate the optional seed before any update write that uses it.

    The last value says whether the loaded snapshot was set aside for the save
    to put back (:func:`~.graph_seed.invalidate_seed_edge_cache`).
    """
    from .graph_seed import (
        invalidate_seed_edge_cache,
        load_seed_edges,
        load_seed_edges_for_reconciliation,
    )

    if not enabled:
        # Nor may a later update trust it: this one saves none.
        invalidate_seed_edge_cache(repo_path)
        return None, None, False
    with timed(timings, "rebuild.seed_load"):
        seed_edges = await load_seed_edges(repo_path)
        previous_seed_edges = seed_edges or await load_seed_edges_for_reconciliation(repo_path)
    if seed_edges is None:
        log("[yellow]Full graph rebuild: no valid persisted edge snapshot[/yellow]")
    # A valid snapshot is set aside, not deleted: if the graph comes out equal
    # to it, the save puts it back instead of writing it again.
    kept = invalidate_seed_edge_cache(repo_path, keep=seed_edges is not None)
    return seed_edges, previous_seed_edges, kept


async def _prime_graph_metrics(
    graph_builder: Any, timings: PhaseTimings | None, log: LogFn
) -> None:
    """Refresh global metrics without failing an otherwise valid update."""
    try:
        with timed(timings, "rebuild.metrics"):
            await graph_builder.compute_metrics_parallel()
    except Exception as exc:
        log(f"[yellow]Metric pre-computation skipped: {exc}[/yellow]")


def _replay_graph_metrics(
    repo_path: Any, graph_builder: Any, timings: PhaseTimings | None, log: LogFn
) -> bool:
    """Prime the metrics from the snapshot's memo when the graph came out the same.

    Every metric is a function of the graph, so an unchanged graph replays the
    values the last run computed and stored, and the node rows need no write
    (``graph_metrics_reused``). A full re-score always computes afresh, and
    any error here only costs the shortcut.
    """
    from .graph_seed import confirm_kept_snapshot

    graph_builder.graph_metrics_reused = False
    try:
        with timed(timings, "rebuild.snapshot_match"):
            memo = confirm_kept_snapshot(repo_path, graph_builder)
        if memo is None or graph_builder.fresh_communities:
            return False
        restore = getattr(graph_builder, "restore_metric_memo", None)
        if restore is None or not restore(memo):
            return False
    except Exception as exc:
        graph_builder.kept_snapshot_match = False
        log(f"[yellow]Graph metrics recomputed: the snapshot check failed: {exc}[/yellow]")
        return False
    graph_builder.graph_metrics_reused = True
    log("Graph unchanged: reusing the last run's graph metrics")
    return True


def _graph_delta(
    repo_path: Any,
    graph_builder: Any,
    parsed_files: list,
    *,
    seeded: bool,
    retry_prune: bool,
    log: LogFn,
) -> GraphDelta | Unknown:
    """What this update moved in the graph (:mod:`.changes`).

    *seeded* says that the snapshot passed every check a patch needs; one read
    only to put rows back did not. In an update that repairs an earlier range the
    comparison holds for the graph alone, and other tables may lag it by more.
    """
    from ...workspace.update.state import read_repo_state
    from ..persist.graph import _graph_is_complete

    # First: a graph that stays short is never saved, and that is the reason to name.
    if not _graph_is_complete(graph_builder, parsed_files):
        return Unknown(SHORT_GRAPH)
    previous = getattr(graph_builder, "previous_seed_edges", None)
    if not seeded or previous is None:
        return Unknown(NO_SNAPSHOT)
    if retry_prune or read_repo_state(Path(repo_path)).get("pending_repair"):
        return Unknown(REPAIR)
    if graph_builder.graph_unmoved:
        return GraphDelta()
    try:
        return compare_graphs(graph_builder.graph(), previous)
    except Exception as exc:
        # The update is good without it: every reader has a full pass.
        log(f"[yellow]Graph comparison skipped: {exc}[/yellow]")
        return Unknown(FAILED)


async def rebuild_graph_and_git(
    repo_path: Any,
    file_diffs: list,
    cfg: dict,
    exclude_patterns: list[str],
    *,
    git_tier: str | None = None,
    include_submodules: bool = False,
    include_nested_repos: bool = False,
    idle_decay_sink: dict[str, dict] | None = None,
    force_full_git: bool = False,
    retry_prune: bool = False,
    git_summary_sink: list[Any] | None = None,
    log: LogFn | None = None,
    timings: PhaseTimings | None = None,
    patch_graph: bool = False,
    fresh_communities: bool = False,
) -> tuple[list, dict[str, bytes], Any, Any, int, dict[str, dict]]:
    """Re-traverse + parse the repo, rebuild the graph (+ framework edges), and
    re-index git metadata for the changed files.

    ``patch_graph`` tries to reuse the persisted edges and re-resolve only the
    changed files; see :func:`build_repo_graph`. It falls back to the full
    rebuild whenever the change is not provably local.

    ``timings`` records the whole step as ``rebuild`` plus one ``rebuild.*``
    row per sub-step, so a slow update names the stage that made it slow.

    ``idle_decay_sink``, when provided, is filled with a decay-only partial
    metadata row for every idle (unchanged) file whose time-decayed history
    fields the anchor advance moved (issue #728). These rows are for the git
    persist step only — they are deliberately kept out of the returned
    ``git_meta_map`` so the partial health analysis (whose repo-wide aggregates
    read every entry) is unaffected.

    ``git_tier`` is the persisted ``state.json:git_tier`` value: a fast-mode
    (ESSENTIAL) repo must not pay per-file blame on every update for signals
    its index never had. Unknown/missing values fall back to FULL, matching
    the historical behavior for legacy state files.

    ``include_submodules`` / ``include_nested_repos`` are likewise read from
    state.json: a repo indexed with ``init --include-submodules`` must not
    silently drop its submodule files on every incremental update. Missing
    keys fall back to False (legacy behavior).

    ``force_full_git`` is reserved for changes to Git-history/traversal
    configuration.  Those settings invalidate every per-file row, not merely
    files in the commit diff.  The optional sink carries the resulting summary
    to persistence so per-commit/fix-event rows can be replaced from the same
    walk.

    Returns ``(parsed_files, source_map, graph_builder, repo_structure,
    file_count, git_meta_map)``.
    """
    log = log or _noop_log
    if timings is not None:
        timings.start("rebuild")

    seed_edges, previous_seed_edges, seed_kept = await _load_update_seed(
        repo_path, enabled=patch_graph, timings=timings, log=log
    )

    # Excluded paths are dropped before the patch gate (#5944): an
    # add/delete/rename of a path the walk never indexes would otherwise
    # read as "an unindexed file was added or removed" and force a full
    # graph rebuild on almost every commit.
    _excluded = _excluded_path_filter(exclude_patterns)

    # Full re-ingest for graph (needed for cascade analysis)
    parsed_files, source_map, graph_builder, repo_structure, file_count = build_repo_graph(
        repo_path,
        exclude_patterns,
        collect_sources=True,
        include_submodules=include_submodules,
        include_nested_repos=include_nested_repos,
        log=log,
        timings=timings,
        seed_edges=seed_edges,
        patch_requested=patch_graph,
        cache_resolutions=patch_graph,
        changed_paths={
            path
            for fd in file_diffs
            for path in (getattr(fd, "path", None), getattr(fd, "old_path", None))
            if path and not _excluded(path)
        },
        # Only a plain in-place edit proves the file existed before and after.
        presence_changed={
            path
            for fd in file_diffs
            if getattr(fd, "status", None) != "modified"
            or getattr(fd, "old_path", None) not in (None, getattr(fd, "path", None))
            for path in (getattr(fd, "path", None), getattr(fd, "old_path", None))
            if path and not _excluded(path)
        },
    )
    graph_builder.seed_snapshot_kept = seed_kept
    if previous_seed_edges is not None:
        graph_builder.previous_seed_edges = previous_seed_edges
        if not getattr(getattr(graph_builder, "patch_plan", None), "eligible", False):
            from .graph_seed import restore_unparsed_graph_rows

            with timed(timings, "rebuild.seed_reconcile"):
                restore_unparsed_graph_rows(
                    graph_builder,
                    previous_seed_edges,
                    {pf.file_info.path for pf in parsed_files},
                )
    else:
        from .graph_seed import stored_unparsed_rows

        graph_builder.rebuilt_without_snapshot = patch_graph
        graph_builder.stored_unparsed_rows = await stored_unparsed_rows(
            repo_path,
            graph_builder.traversed_file_paths,
            {pf.file_info.path for pf in parsed_files},
        )

    git_meta_map = await _index_git_metadata(
        repo_path,
        file_diffs,
        cfg,
        exclude_patterns,
        graph_builder,
        source_map,
        git_tier=git_tier,
        force_full_git=force_full_git,
        retry_prune=retry_prune,
        git_summary_sink=git_summary_sink,
        idle_decay_sink=idle_decay_sink,
        log=log,
        timings=timings,
    )

    # Global metrics must reflect the patched graph; the persistence upsert gate
    # avoids rewriting unchanged rows, but the metric values must still be fresh.
    # A full re-score detects communities afresh rather than reusing a drifted partition.
    graph_builder.fresh_communities = fresh_communities
    reused = _replay_graph_metrics(repo_path, graph_builder, timings, log)
    if not reused:
        await _prime_graph_metrics(graph_builder, timings, log)
    with timed(timings, "rebuild.graph_delta"):
        graph_builder.graph_delta = _graph_delta(
            repo_path,
            graph_builder,
            parsed_files,
            seeded=seed_edges is not None,
            retry_prune=retry_prune,
            log=log,
        )
    # Nothing after this point changes the graph, so the metrics describe the
    # graph the snapshot will hold (init primes them before its co-change
    # edges go in, and so never stores a memo).
    graph_builder.metrics_on_final_graph = True

    graph_builder.incremental_graph_decision = _graph_update_decision(
        enabled=patch_graph,
        seed_edges=seed_edges,
        patch_plan=getattr(graph_builder, "patch_plan", None),
    )
    graph_builder.incremental_graph_decision |= {
        "edited_files": sum(not _excluded(fd.path) for fd in file_diffs),
        "indexed_files": len(parsed_files),
        "moved": moved_counts(graph_builder.graph_delta),
    }
    if reused:
        graph_builder.incremental_graph_decision["metrics"] = "reused"

    from ..held_routes import hold_routes_of_update

    with timed(timings, "rebuild.routes"):
        await hold_routes_of_update(
            repo_path, file_diffs, graph_builder, parsed_files, source_map
        )

    if timings is not None:
        timings.stop("rebuild")
    return parsed_files, source_map, graph_builder, repo_structure, file_count, git_meta_map
