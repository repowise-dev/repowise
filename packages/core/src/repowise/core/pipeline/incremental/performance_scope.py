"""Which files' performance findings an edit can change.

A performance finding reads its own file, the calls that leave it, the I/O those
calls reach and the repository's data models. So an edit reaches another file's
findings only through a call edge that came or went, a function that started or
stopped doing I/O, or a model. Everything else in the edited file is its own.
"""

from __future__ import annotations

from typing import Any

from repowise.core.analysis.execution_graph import ExecutionGraphIndex

#: Past this many edited files the two texts of each are not worth reading: the
#: wide answer is close to the narrow one, and it leaves the walks to the pool.
_MAX_EDITED_FILES = 50
#: What declares a column, a relation or an eager-loading manager in Python.
_PYTHON_MODEL_HINTS = (
    b"ForeignKey(",
    b"OneToOneField(",
    b"ManyToManyField(",
    b"get_queryset",
    b"relationship(",
    b"relation(",
    b"mapped_column(",
    b"Column(",
    b"Mapped[",
    b"Table(",
)


def affected_by_moved_symbols(
    index: ExecutionGraphIndex,
    stored_calls: set[tuple[str, str]],
    file_diffs: list[Any],
    old_texts: dict[str, bytes],
    analyzer: Any,
) -> set[str] | None:
    """Files whose findings the edit can change, or None when that is not known.

    *stored_calls* are the execution edges the stored findings were computed
    with, *old_texts* each edited file's text at that time, by its path then.
    *analyzer* is the pass's ``HealthAnalyzer``, whose walks are cached.
    Shortcut: a call that moved between two functions its caller already called
    is not seen. Its caller would have to be unedited for that to matter.
    """
    if len(file_diffs) > _MAX_EDITED_FILES:
        return None
    calls = {(source, target) for source, ts in index.forward.items() for target in ts}
    moved = {symbol for edge in calls ^ stored_calls for symbol in edge}
    for diff in file_diffs:
        new, old_path = diff.new_parsed, diff.old_path or diff.path
        if diff.status == "deleted" or new is None:
            continue  # its symbols are gone, and the edges to them with them
        old_text = old_texts.get(old_path)
        if old_text is None and diff.status != "added":
            return None
        texts = (old_text or b"", analyzer.read_source(new.file_info.abs_path) or b"")
        if _moves_a_model(diff, texts):
            return None
        before, now = (analyzer.sinks_outside_loops(new, text) for text in texts)
        for name in now.keys() | before.keys():
            if now.get(name) != before.get(name):
                moved |= _symbols_named(index, diff.path, name)
    return index.files_reaching(moved)


def _symbols_named(index: ExecutionGraphIndex, path: str, name: str | None) -> set[str]:
    """The symbols of *path* called *name*, or all of them when none is."""
    declared = set(index.declares.get(path, ()))
    return {symbol for symbol in declared if index.name.get(symbol) == name} or declared


def _moves_a_model(diff: Any, texts: tuple[bytes, bytes]) -> bool:
    """Whether the edit may change a type that findings in other files read."""
    new, old = diff.new_parsed, diff.old_parsed
    language = new.file_info.language
    if language == "python":
        return _parents(new) != _parents(old) or any(
            hint in text for text in texts for hint in _PYTHON_MODEL_HINTS
        )
    if language == "java":
        return (
            _parents(new) != _parents(old)
            or _types(new) != _types(old)
            or any(kind == "interface" for _name, kind, *_annotations in _types(new))
        )
    return False


def _parents(parsed: Any | None) -> list[tuple[str, str]]:
    return sorted((h.child_name, h.parent_name) for h in parsed.heritage) if parsed else []


def _types(parsed: Any | None) -> list[tuple[str, ...]]:
    kinds = ("class", "interface", "enum")
    symbols = parsed.symbols if parsed else ()
    return sorted((s.name, s.kind, *s.decorators) for s in symbols if s.kind in kinds)
