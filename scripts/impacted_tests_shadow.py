"""Compare a recorded test selection with the full test run beside it.

CI runs every test. This records what ``repowise impacted-tests`` would have
chosen, how much test time that choice would have saved, and whether any
failing test file fell outside it. It never fails a job: any problem becomes a
note in the job summary and it exits 0.

    python scripts/impacted_tests_shadow.py --selection selection.json \
        --selection-from-map selection-from-map.json \
        --meta selector.json --junit shard-1.xml --junit shard-2.xml \
        --out impacted-shadow.json

``--selection`` is ``impacted-tests --format json --runner pytest
--prioritize`` output, ``--meta`` the selector job's own facts (base, exit
code, seconds, index cache match, the commit its per-test map was measured
at) and each ``--junit`` one pytest
``--junitxml`` report, one per shard. Any of them may be missing; the record
then says which. A failure outside the selection is
recorded, not judged: whether that test was already red on main is decided
later, from main's own records.

``--selection-from-map`` is the same command's answer for ``<map
commit>...HEAD``: what merged since the per-test map was measured plus the
change itself, whose old side is numbered like the map. The record keeps it
under ``from_map``, beside the answer for the change alone.

    python scripts/impacted_tests_shadow.py --map-commit .repowise/wiki.db

prints the commit the index's per-test map was measured at (nothing when it
has none), for the selector job to put in ``--meta``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sqlite3
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from repowise.core.ci.github import append_step_summary, notice
from repowise.core.ci.markdown import ROW_LIMIT, code, details, more_line, plural
from repowise.core.forges.ci import detect_ci

#: Record layout version, bumped when a field changes meaning. 4: adds
#: ``from_map`` and ``map_distance``. 3: adds
#: ``map_commit`` and ``map_at_base``, and ``index_cache`` may be ``ancestor``.
#: 2: ``index_cache`` is ``full``, ``early``, ``older`` or ``none``; version 1
#: said ``exact`` for the base's own index, saved once with its per-test map
#: when there was one.
RECORD_VERSION = 4


def split_classname(dotted: str) -> tuple[str, list[str]]:
    """``tests.unit.test_x.TestY`` -> (``tests/unit/test_x.py``, ``["TestY"]``).

    pytest's default report has no ``file`` attribute. Trailing capitalised
    parts are taken as classes; a collection error names the module alone.
    """
    parts = dotted.split(".")
    module = len(parts)
    while module > 1 and parts[module - 1][:1].isupper():
        module -= 1
    return "/".join(parts[:module]) + ".py", parts[module:]


def node_id(case: ET.Element) -> str:
    """The pytest node id of a JUnit ``testcase``; the file alone for a collection error."""
    classname = case.get("classname") or ""
    path, classes = split_classname(classname or case.get("name") or "")
    path = (case.get("file") or path).replace("\\", "/")
    return "::".join([path, *classes, case.get("name") or ""]) if classname else path


def read_junit(xml_text: str) -> tuple[dict[str, float], set[str]]:
    """Seconds per test file a JUnit report ran, and the node ids that failed or errored."""
    ran: dict[str, float] = {}
    failing: set[str] = set()
    for case in ET.fromstring(xml_text).iter("testcase"):
        node = node_id(case)
        path = file_of(node)
        ran[path] = ran.get(path, 0.0) + float(case.get("time") or 0)
        if any(child.tag in ("failure", "error") for child in case):
            failing.add(node)
    return ran, failing


def merge_junit(
    reports: Iterable[tuple[dict[str, float], set[str]]],
) -> tuple[dict[str, float], set[str]] | None:
    """One run from the shards' reports; ``None`` when there is none."""
    ran: dict[str, float] = {}
    failing: set[str] = set()
    seen = False
    for shard_ran, shard_failing in reports:
        seen = True
        for path, seconds in shard_ran.items():
            ran[path] = ran.get(path, 0.0) + seconds
        failing |= shard_failing
    return (ran, failing) if seen else None


def file_of(test: str) -> str:
    """The file part of a pytest node id."""
    return test.split("::", 1)[0]


def picks(selection: Mapping[str, Any]) -> tuple[set[str], set[str]]:
    """``(whole files, node ids)`` the selection runs.

    ``tests`` holds node ids where coverage named them, else files;
    ``test_files`` are the files behind both, so a file picked only through
    node ids is not a whole-file pick.
    """
    sel = selection.get("selected") or {}
    nodes = {t for t in sel.get("tests", ()) if "::" in t}
    node_files = {file_of(t) for t in nodes}
    whole = {t for t in sel.get("tests", ()) if "::" not in t}
    whole |= set(sel.get("always_run", ())) | (set(sel.get("test_files", ())) - node_files)
    return whole, nodes


def selected_by(node: str, whole: set[str], nodes: set[str]) -> bool:
    """Whether a failing *node* ran in the selection: its file whole, or it, its
    unparametrized form or an enclosing class named. A file-level failure (a
    collection error) counts when any test of the file is picked."""
    path = file_of(node)
    if path in whole:
        return True
    if node == path:
        return any(file_of(n) == path for n in nodes)
    parts = node.split("[", 1)[0].split("::")
    return node in nodes or any("::".join(parts[:i]) in nodes for i in range(2, len(parts) + 1))


def run_order(args: Iterable[str]) -> list[str]:
    """Distinct test files in the order the prioritized arguments list them."""
    return list(dict.fromkeys(file_of(a) for a in args))


def first_rank(order: list[str], failing: set[str]) -> int | None:
    """1-based position of the first failing file in *order*, ``None`` when none is listed."""
    return next((i for i, path in enumerate(order, 1) if path in failing), None)


def from_map_selection(
    selection: Mapping[str, Any] | None,
    from_map: Mapping[str, Any] | None,
    meta: Mapping[str, Any],
) -> Mapping[str, Any]:
    """The selection for ``<map commit>...HEAD``, or a full run saying why it cannot be trusted.

    With the map measured at the base both ranges are the same, so *selection*
    answers and the selector does not run twice.
    """
    measured = meta.get("map_commit")
    if not measured:
        return _run_everything("The index has no per-test map.")
    if measured == meta.get("base") and selection is not None:
        return selection
    if measured != meta.get("base") and not meta.get("map_in_history"):
        # ``map...HEAD`` would start at their merge-base, whose lines are not the map's.
        return _run_everything(
            f"The per-test map's commit {measured[:8]} is not an ancestor of the change, "
            "or not in this clone."
        )
    if from_map is None:
        return _run_everything(f"The selector gave no answer for {measured[:8]}...HEAD.")
    if not (from_map.get("run_all") or from_map.get("map_current")):
        return _run_everything(f"The selector did not match the map at its commit {measured[:8]}.")
    return from_map


def _run_everything(reason: str) -> dict[str, Any]:
    return {"run_all": True, "reasons": [reason]}


def outcome(
    selection: Mapping[str, Any], ran: Mapping[str, float], failing_nodes: Collection[str]
) -> dict[str, Any]:
    """What running only *selection* would have kept of the run, and the failures it leaves out."""
    whole, nodes = picks(selection)
    run_all = bool(selection.get("run_all"))
    outside = (
        [] if run_all else sorted(n for n in failing_nodes if not selected_by(n, whole, nodes))
    )
    kept = set(ran) if run_all else ran.keys() & (whole | {file_of(n) for n in nodes})
    # Whole files: a file picked through one node id counts all its time, so
    # the saving is a floor.
    kept_seconds = round(sum(ran[path] for path in kept), 1)
    return {
        "run_all": run_all,
        "reasons": list(selection.get("reasons") or ()),
        "selected_ran_files": len(kept),
        "selected_seconds": kept_seconds,
        "estimated_seconds_saved": round(round(sum(ran.values()), 1) - kept_seconds, 1),
        "missed": sorted({file_of(n) for n in outside}),
        "missed_tests": outside,
    }


def build_record(
    selection: Mapping[str, Any] | None,
    meta: Mapping[str, Any],
    junit: tuple[dict[str, float], set[str]] | None,
    context: Mapping[str, Any],
    *,
    from_map: Mapping[str, Any] | None = None,
    junit_expected: int = 1,
    junit_lost: Sequence[str] = (),
) -> dict[str, Any]:
    """The one-line record kept per run. Missing inputs leave their fields ``None``.

    *from_map* is the selector's answer for ``<map commit>...HEAD``.
    *junit_expected* is how many shard reports the run should have and
    *junit_lost* those that could not be read; with either short, the record
    is ``complete: false`` and its misses cover only the reports read.
    """
    ran, failing_nodes = junit if junit is not None else ({}, set())
    junit_read = junit_expected - len(junit_lost) if junit is not None else 0
    failing = {file_of(n) for n in failing_nodes}
    record: dict[str, Any] = {
        "version": RECORD_VERSION,
        **context,
        **{k: meta.get(k) for k in ("base", "selector_exit", "selector_seconds", "index_cache")},
        # The measured tier narrows only on a map taken at the base (or head).
        "map_commit": meta.get("map_commit") or None,
        "map_at_base": (
            (meta.get("map_commit") or None) == meta["base"] if meta.get("base") else None
        ),
        # Commits on main from the map to the base.
        "map_distance": meta.get("map_distance"),
        "from_map": outcome(from_map_selection(selection, from_map, meta), ran, failing_nodes),
        "has_selection": selection is not None,
        "has_junit": junit is not None,
        "junit_expected": junit_expected,
        "junit_read": junit_read,
        "junit_lost": list(junit_lost),
        "complete": selection is not None and junit is not None and junit_read == junit_expected,
        "ran_files": len(ran),
        "total_seconds": round(sum(ran.values()), 1),
        "failing_files": sorted(failing),
        "run_all": None,
        "reasons": [],
        "indexed_commit": None,
        "selected_ran_files": None,
        "selected_seconds": None,
        "estimated_seconds_saved": None,
        "missed": [],
        "missed_tests": [],
        "first_failing_rank": None,
        "order_length": None,
    }
    if selection is None:
        return record
    order = run_order(selection.get("args") or ())
    record.update(
        outcome(selection, ran, failing_nodes),
        indexed_commit=selection.get("indexed_commit"),
        first_failing_rank=first_rank(order, failing),
        order_length=len(order),
    )
    return record


def _selection_line(record: Mapping[str, Any]) -> str:
    if not record["has_selection"]:
        return f"- No selection was recorded (selector exit {record.get('selector_exit')})."
    if record["run_all"]:
        return f"- Selection: run everything ({plural(len(record['reasons']), 'reason')})."
    return (
        f"- Selection: {record['selected_ran_files']} of "
        f"{plural(record['ran_files'], 'test file')} that ran."
    )


def _saving_lines(record: Mapping[str, Any]) -> list[str]:
    total = record.get("total_seconds")
    saved = record.get("estimated_seconds_saved")
    if not total or saved is None:
        return []
    return [
        f"- Estimated test time saved: {saved:.0f} of {total:.0f} s summed over "
        f"tests ({100 * saved / total:.0f}%), counting a file picked by any of "
        "its tests as run whole."
    ]


def _failure_lines(record: Mapping[str, Any]) -> list[str]:
    if not record["has_junit"]:
        return ["- No test report was found, so failures could not be compared."]
    lines = []
    partial = record["junit_read"] < record["junit_expected"]
    if partial:
        lost = ", ".join(code(p) for p in record["junit_lost"]) or "not uploaded"
        lines.append(
            f"- **Incomplete:** read {record['junit_read']} of "
            f"{plural(record['junit_expected'], 'shard report')} (lost: {lost}). "
            "Failures in a lost shard are not compared."
        )
    lines.append(f"- Failing test files: {len(record['failing_files'])}.")
    if not record["has_selection"]:
        return lines
    missed = record["missed"]
    scope = " in the reports read" if partial else ""
    shown = ", ".join(code(m) for m in missed[:ROW_LIMIT]) or "none"
    rest = more_line(len(missed) - ROW_LIMIT, "files")
    lines.append(f"- Failing outside the selection{scope}: {shown}{', ' + rest if rest else '.'}")
    if record["first_failing_rank"] is not None:
        lines.append(
            f"- First failing file in the prioritized order: "
            f"{record['first_failing_rank']} of {record['order_length']}."
        )
    return lines


def render_summary(record: Mapping[str, Any]) -> str:
    """Markdown for the job summary."""
    lines = [
        "### Test selection, recorded beside the full run",
        "",
        "Every test ran; nothing below changed which tests ran or how they passed.",
        "",
        _selection_line(record),
        *_saving_lines(record),
        *_failure_lines(record),
    ]
    if record.get("index_cache") == "older":
        lines.append(
            "- The index predates the base, so the pick may be smaller than a current "
            "index would make it."
        )
    elif record.get("index_cache") == "early":
        lines.append(
            "- The index is the base's, saved before its per-test map: the map is an "
            "earlier commit's."
        )
    elif record.get("index_cache") == "ancestor":
        lines.append(
            "- The base had no index in time, so this is the nearest earlier commit's "
            "with its per-test map."
        )
    lines.append(_map_line(record))
    # The range from the map's commit is another range only when the map is older.
    older_map = bool(record.get("map_commit")) and not record.get("map_at_base")
    if older_map:
        lines.append(_from_map_line(record))
    if record.get("selector_seconds") is not None:
        lines.append(
            f"- Selector time: {record['selector_seconds']} s "
            f"(index cache: {record.get('index_cache') or 'none'})."
        )
    lines += [
        "",
        "A failure outside the selection is recorded, not judged: whether it was "
        "already red on main is decided later, from main's own records.",
        "",
        *details("Selection reasons", [code(r) for r in record["reasons"]]),
        *details(
            "Selection reasons, from the map's commit",
            [code(r) for r in record["from_map"]["reasons"]] if older_map else [],
        ),
    ]
    return "\n".join(lines)


def _map_line(record: Mapping[str, Any]) -> str:
    measured, base = record.get("map_commit"), record.get("base")
    if not measured:
        return "- Per-test map: none in the index."
    if record.get("map_at_base"):
        return f"- Per-test map: measured at the base ({code(measured[:8])})."
    where = f", not the base {code(base[:8])}" if base else ""
    return f"- Per-test map: measured at {code(measured[:8])}{where}."


def _from_map_line(record: Mapping[str, Any]) -> str:
    """The answer for the range starting at the map's commit."""
    found = record["from_map"]
    if found["run_all"]:
        picked = f"run everything ({plural(len(found['reasons']), 'reason')})"
    else:
        picked = f"{found['selected_ran_files']} of {plural(record['ran_files'], 'test file')}"
    if total := record["total_seconds"]:
        picked += f", saving {100 * found['estimated_seconds_saved'] / total:.0f}% of test time"
    missed = ", ".join(code(m) for m in found["missed"][:ROW_LIMIT]) or "none"
    rest = more_line(len(found["missed"]) - ROW_LIMIT, "files")
    return (
        f"- Selecting for everything since the map's commit: {picked}. "
        f"Failing outside it: {missed}{', ' + rest if rest else '.'}"
    )


def map_commit(db: str) -> str | None:
    """The commit the newest per-test map in the index at *db* was measured at.

    Read straight from the table: the selection's JSON does not carry it.
    ``None`` when the index is missing, unreadable or has no map.
    """
    try:
        with contextlib.closing(
            sqlite3.connect(f"{Path(db).resolve().as_uri()}?mode=ro", uri=True)
        ) as con:
            row = con.execute(
                "SELECT ingested_commit_sha FROM test_coverage_sources "
                "ORDER BY ingested_at DESC LIMIT 1"
            ).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row and row[0] else None


def _load(path: str | None, parse: Callable[[str], Any]) -> Any:
    """*parse* of the file at *path*; ``None`` when it is missing or does not parse."""
    try:
        return parse(Path(path).read_text(encoding="utf-8")) if path else None
    except Exception:  # one bad input must not cost the record the others
        return None


def _load_selection(path: str | None) -> dict[str, Any] | None:
    """The selector's answer at *path*; ``None`` for the error document it writes when it has none."""
    found = _load(path, json.loads)
    return found if isinstance(found, dict) and "error" not in found else None


def _context(env: Mapping[str, str]) -> dict[str, Any]:
    ci = detect_ci(env)
    # HEAD_SHA is the pull request's own head; the CI's head is its merge commit.
    return {
        "event": env.get("GITHUB_EVENT_NAME"),
        "sha": env.get("HEAD_SHA") or ci.head_sha,
        "pr": ci.change_number,
        "run_id": env.get("GITHUB_RUN_ID"),
    }


def compare(args: argparse.Namespace, env: Mapping[str, str]) -> dict[str, Any]:
    meta = _load(args.meta, json.loads)
    paths = args.junit or []
    reports = [_load(path, read_junit) for path in paths]
    lost = [path for path, report in zip(paths, reports, strict=True) if report is None]
    # A shard whose report never uploaded has no path at all.
    expected = max(args.expect_junit or 0, len(paths))
    lost += ["(not uploaded)"] * (expected - len(paths))
    return build_record(
        _load_selection(args.selection),
        meta if isinstance(meta, dict) else {},
        merge_junit(r for r in reports if r is not None),
        _context(env),
        from_map=_load_selection(args.selection_from_map),
        junit_expected=expected,
        junit_lost=lost,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("selection", "selection-from-map", "meta", "out"):
        parser.add_argument(f"--{name}")
    parser.add_argument("--junit", action="append", help="a JUnit report; repeat per shard")
    parser.add_argument("--expect-junit", type=int, help="how many shard reports the run has")
    parser.add_argument("--map-commit", metavar="DB", help="print the index's per-test map commit")
    args = parser.parse_args(argv)
    if args.map_commit:
        print(map_commit(args.map_commit) or "")
        return 0
    # Recorded only: whatever goes wrong here becomes a note, never a failed job.
    try:
        record = compare(args, os.environ)
        summary = render_summary(record)
    except Exception as exc:
        record = {"version": RECORD_VERSION, **_context(os.environ), "error": repr(exc)}
        summary = f"Test selection comparison could not run: {exc!r}"
        print(notice(summary))
    if args.out:
        with contextlib.suppress(OSError):
            Path(args.out).write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
    append_step_summary(summary)
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
