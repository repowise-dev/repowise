"""Remember how each file's imports resolved, so a patch can skip re-resolving them.

Resolving an import writes its result back onto the parsed file
(``Import.resolved_file``, ``NamedBinding.source_file``), and later passes read
it: the JVM type-reference pass builds its candidate files from it. The parse
cache deliberately stores a file *before* the build mutates it, so a patched
update, which re-resolves only the changed files, would hand those passes
unresolved imports for every other file and pick different targets than a full
build.

This side cache records the resolved values after each build, keyed like the
parse cache by path and content hash, and puts them back on the files a patch
does not re-resolve. Its entries are only trusted for a file whose content hash
still matches; anything else sends the update to the full rebuild.

It also records every file each import resolved to, which a patch that adds or
removes files compares against to find the unchanged files it re-routes, and
the field types each file's classes declare, which another file's chained
calls read from its source (``obj.field.method()``): an edit that changes them
reaches every file that spells the field. A Go named container type's
container and its package variables are recorded beside them. A C/C++ file's record also holds
the other facts resolving another file reads from its source
(:mod:`repowise.core.ingestion.cpp_cross_file_facts`).

Beside the files it keeps what the typed calls of each file rest on
(:mod:`repowise.core.ingestion.type_engine.stored_reads`), which is only true
of the import targets of the same build, and which files outside the parses the
build opened (:mod:`repowise.core.ingestion.build_reads`).
"""

from __future__ import annotations

import contextlib
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Any, NamedTuple

import structlog

from repowise.core.cache_seal import dump_sealed_pickle, load_sealed_pickle
from repowise.core.ingestion.type_engine.stored_reads import Rows, pack_rows, unpack_rows

log = structlog.get_logger(__name__)

_FILENAME = "resolved_imports.pkl"
_VERSION = 8

_Entry = tuple[str | None, tuple[str | None, ...], tuple[str, ...]]


FieldTypes = dict[str, dict[str, str | None]]


def _resolver_text(source: bytes) -> str:
    """*source* decoded the way the resolver reads a file (``Path.read_text``)."""
    return source.decode("utf-8", errors="ignore").replace("\r\n", "\n").replace("\r", "\n")


#: The pseudo-field a Go named container type's record keeps its container
#: under (``type methodTrees []methodTree``); no real field spells it.
GO_CONTAINER_FIELD = "<container>"

#: The pseudo-class a Go file's package variables are recorded under, each with
#: what types it. No symbol id spells it.
GO_PACKAGE_VARIABLES = "<package>"

#: The pseudo-class a Go file's build constraint is recorded under. A call
#: reaches every variant of a function its own file can be built with.
GO_BUILD_CONSTRAINT = "<build>"


def field_types(parsed: Any, source: bytes | None) -> FieldTypes | None:
    """The field types *parsed*'s classes declare, or ``None`` without its source.

    A Go named container type records its container under
    :data:`GO_CONTAINER_FIELD`: a range in another file of the package walks it. So does a
    type that stands for another one, as ``= B`` for an alias (``type A = B``) and as ``B``
    for a defined type (``type A B``).
    A Go file's package variables are fields of :data:`GO_PACKAGE_VARIABLES`, and
    its constraint lines are the one field of :data:`GO_BUILD_CONSTRAINT`.
    """
    from repowise.core.ingestion.call_receiver_typing import (
        class_field_types,
        go_named_containers,
    )
    from repowise.core.ingestion.languages.go_scoped_receivers import declared_shapes
    from repowise.core.ingestion.languages.go_selector_types import package_variable_types
    from repowise.core.ingestion.resolvers.go_workspace import go_build_lines

    if source is None:
        return None
    text = _resolver_text(source)
    out: FieldTypes = class_field_types(parsed, text)
    for type_id, container in go_named_containers(parsed, text).items():
        out.setdefault(type_id, {})[GO_CONTAINER_FIELD] = container
    if parsed.file_info.language == "go":
        shapes, containers = declared_shapes(text)
        for name, shape in shapes.items():
            held = out.setdefault(f"{parsed.file_info.path}::{name}", {})
            held.setdefault(GO_CONTAINER_FIELD, shape)
        for (name, field), container in containers.items():
            out.setdefault(f"{parsed.file_info.path}::{name}", {}).setdefault(field, container)
        if variables := package_variable_types(text):
            out[GO_PACKAGE_VARIABLES] = variables
        if lines := go_build_lines(text):
            out[GO_BUILD_CONSTRAINT] = {GO_BUILD_CONSTRAINT: "\n".join(lines)}
    return out


def cpp_facts(parsed: Any, source: bytes | None) -> Any:
    """A C/C++ file's cross-file text facts; ``None`` without its source or for another language."""
    from repowise.core.ingestion.cpp_cross_file_facts import cpp_cross_file_facts

    if source is None:
        return None
    return cpp_cross_file_facts(parsed, _resolver_text(source))


class SavedBuild(NamedTuple):
    """What the last build left for the next patch; ``None`` where unrecorded."""

    #: Per file, its content hash, resolved imports, field types and C/C++ facts.
    resolutions: dict[str, tuple] | None = None
    #: What it read from its manifests.
    config_inputs: dict[str, Any] | None = None
    #: Per file of an engine's language, what its typed calls rest on, packed.
    engine_reads: bytes | None = None
    #: The repository files it opened or tried to.
    build_reads: frozenset[str] = frozenset()


def _snapshot(
    parsed: Any, targets: list[tuple[str, ...]], record: tuple[FieldTypes | None, Any]
) -> tuple[str, list[_Entry], FieldTypes | None, Any]:
    return (
        parsed.content_hash,
        [
            (imp.resolved_file, tuple(b.source_file for b in imp.bindings), tuple(found))
            for imp, found in zip(parsed.imports, targets, strict=True)
        ],
        *record,
    )


def _text_record_for(
    parsed: Any, source_map: dict[str, bytes], previous: dict[str, tuple] | None
) -> tuple[FieldTypes | None, Any]:
    """``(field types, C/C++ facts)`` for one file, reused while its content is unchanged."""
    entry = (previous or {}).get(parsed.file_info.path)
    if entry is not None and entry[0] == parsed.content_hash and entry[2] is not None:
        return entry[2], entry[3]
    source = source_map.get(parsed.file_info.path)
    return field_types(parsed, source), cpp_facts(parsed, source)


def save_resolutions(
    index_dir: Path,
    parsed_files: Iterable[Any],
    import_targets: dict[str, list[tuple[str, ...]]],
    source_map: dict[str, bytes] | None = None,
    config_inputs: dict[str, Any] | None = None,
    engine_reads: Rows | None = None,
    build_reads: Collection[str] = (),
) -> None:
    """Write the resolved imports and class field types of every built file. Best effort.

    *config_inputs* is what the build read from its manifests
    (:func:`~.config_inputs.record_inputs`), saved with the rest so the two
    always describe the same build.

    *engine_reads* are the rows of the files this build resolved; an unchanged
    file it did not resolve keeps the row it had.

    *build_reads* are added to the ones already saved: a patch opens only what
    its files need, and a reader that caches by path skips a file it knows.

    *import_targets* is the build's ``{path: targets of each import}``; a
    file missing from it is left out, so the next patch falls back for it.
    A file whose source is not in *source_map* is saved with no field record,
    which the next patch also treats as unknown.

    A graph snapshot still on disk belongs to an earlier build, and an update
    would trust it for the files these resolutions describe
    (:func:`~.graph._settled_paths`). The caller drops it first; if that failed,
    nothing is saved.
    """
    from repowise.core.ingestion.graph_fingerprint import graph_fingerprint

    from .graph_seed import _CACHE_NAME

    try:
        if (Path(index_dir) / _CACHE_NAME).exists():
            raise RuntimeError("an earlier build's graph snapshot is still in place")
        last = load_cache(Path(index_dir))
        previous = last.resolutions
        files = {}
        for pf in parsed_files:
            targets = import_targets.get(pf.file_info.path)
            if targets is not None and len(targets) == len(pf.imports):
                record = _text_record_for(pf, source_map or {}, previous)
                files[pf.file_info.path] = _snapshot(pf, targets, record)
        payload = {
            "version": _VERSION,
            "fingerprint": graph_fingerprint(),
            "files": files,
            "config_inputs": config_inputs,
            "engine_reads": pack_rows(_merged_rows(engine_reads or {}, last, files)),
            "build_reads": last.build_reads.union(build_reads),
        }
        dump_sealed_pickle(Path(index_dir) / _FILENAME, payload, domain=_FILENAME)
    except Exception as exc:
        log.debug("resolved_imports_save_failed", error=str(exc))
        # An older payload would pair its record with this build's snapshot.
        with contextlib.suppress(OSError):
            (Path(index_dir) / _FILENAME).unlink(missing_ok=True)


def _merged_rows(fresh: Rows, last: SavedBuild, files: dict[str, tuple]) -> Rows:
    """*fresh* with the rows of *last* for the files whose content is the same."""
    before = last.resolutions or {}
    kept = {
        path: row
        for path, row in (unpack_rows(last.engine_reads) if last.engine_reads else {}).items()
        if path not in fresh and path in files and path in before and files[path][0] == before[path][0]
    }
    return {**kept, **fresh}


def _load_payload(index_dir: Path) -> dict[str, Any] | None:
    from repowise.core.ingestion.graph_fingerprint import graph_fingerprint

    try:
        payload = load_sealed_pickle(Path(index_dir) / _FILENAME, domain=_FILENAME)
    except Exception:
        return None
    if payload.get("version") != _VERSION or payload.get("fingerprint") != graph_fingerprint():
        return None
    return payload


def load_resolutions(index_dir: Path) -> dict[str, tuple] | None:
    """The saved snapshot, or ``None`` when absent, stale or unverifiable."""
    payload = _load_payload(index_dir)
    return None if payload is None else payload.get("files")


def load_config_inputs(index_dir: Path) -> dict[str, Any] | None:
    """What the last build read from its manifests, or ``None`` when unrecorded."""
    return load_cache(index_dir).config_inputs


def load_cache(index_dir: Path) -> SavedBuild:
    """Everything the last build saved, from one read of the payload."""
    payload = _load_payload(index_dir)
    if payload is None:
        return SavedBuild()
    return SavedBuild(
        payload.get("files"),
        payload.get("config_inputs"),
        payload.get("engine_reads"),
        payload["build_reads"],
    )


def covers(saved: dict[str, tuple] | None, parsed_files: Iterable[Any], skip: Collection[str]) -> bool:
    """Whether *saved* holds a matching snapshot for every file not in *skip*."""
    if saved is None:
        return False
    for pf in parsed_files:
        path = pf.file_info.path
        if path in skip:
            continue
        entry = saved.get(path)
        if entry is None or entry[0] != pf.content_hash or len(entry[1]) != len(pf.imports):
            return False
        if any(len(bindings) != len(imp.bindings) for imp, (_, bindings, _t) in zip(pf.imports, entry[1], strict=True)):
            return False
    return True


def restore_resolutions(
    saved: dict[str, tuple],
    parsed_files: Iterable[Any],
    skip: Collection[str],
    import_targets: dict[str, list[tuple[str, ...]]] | None = None,
) -> None:
    """Put the saved resolved values back on every file not in *skip*.

    *import_targets*, when given, gets each restored file's import targets.
    """
    for pf in parsed_files:
        path = pf.file_info.path
        if path in skip:
            continue
        entries = saved[path][1]
        for imp, (resolved, sources, _targets) in zip(pf.imports, entries, strict=True):
            imp.resolved_file = resolved
            for binding, source in zip(imp.bindings, sources, strict=True):
                binding.source_file = source
        if import_targets is not None:
            import_targets[path] = [targets for _r, _s, targets in entries]
