"""Coverage artifact discovery + report-path resolution.

Two jobs that make ingested coverage *actually line up* with the repo:

1. **Discovery** — find coverage report files on disk. The file traverser
   blocks ``coverage/``, ``htmlcov/``, ``target/`` and friends, so report
   artifacts never appear in the indexed file set; we glob the filesystem
   directly with a curated, bounded set of patterns.

2. **Resolution** — reconcile the file paths *inside* a report (lcov ``SF:``
   records, Cobertura ``filename`` attrs, ...) to repowise's canonical file
   key, which is **repo-relative, forward-slash POSIX** (set in
   ``ingestion/traverser.py`` via ``abs_path.relative_to(repo_root).as_posix()``).

   Almost no coverage tool emits that key: lcov / nyc / c8 / cargo-llvm-cov
   write absolute paths; Cobertura writes paths relative to its own
   ``<source>`` root. Mapping them back is the most common reason coverage
   appears to "silently show 0%". We resolve by **longest trailing-segment
   overlap** against the indexed tree, so no per-report path-rewrite config
   is needed, and we report unmatched files **loudly** rather than rendering
   a silent 0%.
"""

from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import chain
from pathlib import Path
from typing import Any

import pathspec

from repowise.core.config_text import load_json
from repowise.core.fs_walk import PRUNED_DIRS, WalkSnapshot, iter_glob
from repowise.core.settings.model import flag, parse_flag
from repowise.core.test_paths import dotted_module_paths, nodeid_test_file

from .alignment import Alignment, drop_misaligned
from .contexts import COVERAGE_DATA_FILE_NOTE, is_coverage_data_file, read_report_text
from .detector import detect_format
from .detector import parse as parse_coverage
from .model import (
    ContextCoverageReport,
    CoverageReport,
    FileCoverage,
    TestCoverage,
    coverage_map_entry,
)

# Default glob patterns, relative to the repo root. Ordered roughly by how
# canonical/common the location is. Kept curated (not a blind ``**/*.info``)
# so discovery stays fast and doesn't wander into ``node_modules``.
DEFAULT_DISCOVERY_GLOBS: tuple[str, ...] = (
    "coverage/lcov.info",
    "coverage/**/lcov.info",
    "lcov.info",
    "coverage.lcov",
    "coverage/cobertura.xml",
    "coverage/cobertura-coverage.xml",
    "**/cobertura.xml",
    "**/cobertura-coverage.xml",
    "coverage.xml",
    "coverage/coverage.xml",
    "coverage/clover.xml",
    "**/clover.xml",
    "target/llvm-cov/**/*.lcov",
    "target/nextest/**/*.xml",
    "coverage.out",
    "cover.out",
    "target/site/jacoco/jacoco.xml",
    "**/target/site/jacoco*/jacoco.xml",
    # Root module only: ``build`` is pruned under ``**``, so a nested
    # module's report is passed explicitly.
    "build/reports/jacoco/**/*.xml",
    # Salesforce: the VS Code extension's results dir, and any
    # ``sf apex run test --code-coverage --output-dir``.
    ".sfdx/tools/testresults/apex/test-result-codecoverage.json",
    "**/test-result-codecoverage.json",
    # DelphiCodeCoverage: ``-od <dir> -xml -xmllines``.
    "**/CodeCoverage_Summary.xml",
)

# Directories we never descend into when expanding ``**`` patterns — heavy,
# vendored, or irrelevant. The shared junk set plus derived-output names;
# NOT ``coverage``/``target`` (that is where the reports live). Applied at
# traversal time via the shared pruned walk, and post-hoc as a safety net
# for the non-recursive glob paths. A pruned name spelled literally in a
# pattern (``build/reports/...``, ``**/build/reports/...``) is an explicit
# opt-in and is not pruned for that pattern.
_PRUNE_DIRS = PRUNED_DIRS | frozenset({"dist", "build"})

# Hard cap on discovered artifacts — a sane upper bound that still covers
# polyglot monorepos with several per-package reports.
_MAX_ARTIFACTS = 50


@dataclass(frozen=True)
class PathGate:
    """One ``coverage.gates`` entry: a patch-coverage gate over the files its globs match.

    *paths* are gitignore-style globs, like ``coverage.ignore``. Without
    *fail_under* the gate is reported but judges nothing; an *informational*
    gate is judged but never fails the change.
    """

    name: str
    paths: tuple[str, ...]
    fail_under: float | None = None
    informational: bool = False


_PATH_GATE_KEYS = ("name", "paths", "fail_under", "informational")


@dataclass
class CoverageConfig:
    """The ``coverage:`` block of ``.repowise/config.yaml``.

    All fields are optional; the defaults give zero-config auto-discovery.
    """

    auto_discover: bool = True
    # Override the default discovery globs entirely.
    artifacts: tuple[str, ...] = ()
    # Explicit report paths or globs (relative to repo root); bypass discovery.
    paths: tuple[str, ...] = ()
    # Per-report prefix: a ``paths`` entry written as a mapping
    # ``{path: ..., path_prefix: ...}``, keyed by that entry's path or glob.
    # Overrides ``path_prefix`` for every report the entry matches.
    path_prefixes: dict[str, str] = field(default_factory=dict)
    # Gitignore-style globs (repo-relative) for files coverage leaves out:
    # changed files before patch coverage, report entries before storing.
    ignore: tuple[str, ...] = ()
    # Force a parser instead of content-sniffing.
    format: str | None = None
    # Remove this leading prefix from report paths before matching.
    strip_prefix: str | None = None
    # Prepend this prefix to report paths before matching.
    path_prefix: str | None = None
    # Re-read reports on ``repowise update``: ``True`` every time, ``False``
    # never (keep the stored rows), unset when one was written after the last
    # ingest (:meth:`reingest`).
    reingest_on_update: bool | None = None
    # Patch-coverage gate for ``repowise coverage check`` (percent, 0-100).
    fail_under: float | None = None
    # Small-change tolerance: a change with fewer changed executable lines
    # than this never fails the gate.
    min_coverable_lines: int | None = None
    # Path-scoped gates (``coverage.gates``): the valid entries, and one
    # message per invalid entry. ``coverage check`` refuses to run on any
    # message; read-only surfaces evaluate the valid entries.
    gates: tuple[PathGate, ...] = ()
    gate_errors: tuple[str, ...] = ()
    # The stricter gate over risky files only (``coverage check --fail-under-risky``).
    fail_under_risky: float | None = None
    # Most project coverage may fall from the change's base, in percentage
    # points (``coverage check --max-drop``).
    max_drop: float | None = None
    # Least share of branches taken on changed lines (``--fail-under-branches``).
    fail_under_branches: float | None = None

    @classmethod
    def from_repo_config(cls, repo_config: dict | None) -> CoverageConfig:
        block = (repo_config or {}).get("coverage")
        if not isinstance(block, dict):
            return cls()

        def _strs(val: object) -> tuple[str, ...]:
            if isinstance(val, str):
                return (val,)
            if isinstance(val, (list, tuple)):
                return tuple(str(v) for v in val if v)
            return ()

        paths, path_prefixes = _report_entries(block.get("paths"))
        gates, gate_errors = _path_gates(block.get("gates"))
        return cls(
            auto_discover=flag(block.get("auto_discover"), True),
            artifacts=_strs(block.get("artifacts")),
            paths=paths,
            path_prefixes=path_prefixes,
            ignore=_strs(block.get("ignore")),
            format=block.get("format") or None,
            strip_prefix=block.get("strip_prefix") or None,
            path_prefix=block.get("path_prefix") or None,
            reingest_on_update=_optional_flag(block.get("reingest_on_update")),
            fail_under=_percent(block.get("fail_under")),
            min_coverable_lines=_line_count(block.get("min_coverable_lines")),
            gates=gates,
            gate_errors=gate_errors,
            fail_under_risky=_percent(block.get("fail_under_risky")),
            max_drop=_percent(block.get("max_drop")),
            fail_under_branches=_percent(block.get("fail_under_branches")),
        )

    def reingest(
        self,
        newest_report_mtime: float | None,
        last_ingest_at: datetime | None,
        now: float | None = None,
    ) -> bool:
        """Whether ``update`` re-reads the reports instead of keeping the stored rows.

        *newest_report_mtime* is the newest report's modification time (epoch
        seconds, ``None`` with no report); *last_ingest_at* is when coverage was
        last stored (naive means UTC, ``None`` when never); *now* defaults to
        the clock. Unset, a report written after the last ingest, or any report
        before a first ingest, is re-read. A time later than *now* (clock skew,
        an unpacked artifact) proves nothing, or every update would re-read it.
        """
        if self.reingest_on_update is not None:
            return self.reingest_on_update
        if newest_report_mtime is None:
            return False
        if last_ingest_at is None:
            return True
        if last_ingest_at.tzinfo is None:
            last_ingest_at = last_ingest_at.replace(tzinfo=UTC)
        now = time.time() if now is None else now
        return last_ingest_at.timestamp() < newest_report_mtime <= now

    def reports(self, repo_root: Path) -> dict[Path, str | None]:
        """Each report this config names, mapped to its per-report prefix (or ``None``).

        Explicit ``paths`` (globs expanded; a missing file is skipped), else
        discovery when on. Passed to :func:`build_coverage_map` as both the
        report list and ``report_prefixes``.
        """
        if self.paths:
            out: dict[Path, str | None] = {}
            for pattern in self.paths:
                for path in expand_report_patterns([pattern], repo_root):
                    out.setdefault(path, self.path_prefixes.get(pattern))
            return out
        if self.auto_discover:
            return dict.fromkeys(discover_artifacts(repo_root, globs=self.artifacts or None))
        return {}

    def watched_reports(self, repo_root: Path) -> list[Path]:
        """The reports whose age ``update`` checks: :meth:`reports` without a tree walk.

        Explicit ``paths`` as written; else the glob-free discovery entries,
        each a single stat. Ceiling: a report only a wildcard glob finds is not
        watched, since the walk costs seconds on a large repository on every
        update; name it in ``coverage.paths`` to have it watched.
        """
        if self.paths:
            return list(self.reports(repo_root))
        if not self.auto_discover:
            return []
        literal = [g for g in self.artifacts or DEFAULT_DISCOVERY_GLOBS if not _has_magic(g)]
        return [repo_root / g for g in literal if (repo_root / g).is_file()]


def configured_coverage(repo_root: Path | str) -> CoverageConfig:
    """*repo_root*'s ``coverage:`` config, the defaults when it cannot be read.

    For the surfaces that read stored coverage (REST, agent tools), so their
    patch coverage leaves out the same files and evaluates the same
    path-scoped gates the CLI gate does.
    """
    from repowise.core.repo_config import RepoConfigError, load_repo_config

    try:
        return CoverageConfig.from_repo_config(load_repo_config(repo_root))
    except (RepoConfigError, OSError):
        return CoverageConfig()


def _path_gates(value: object) -> tuple[tuple[PathGate, ...], tuple[str, ...]]:
    """``coverage.gates``: the valid entries, and why each invalid one is not."""
    if value is None:
        return (), ()
    if not isinstance(value, list):
        return (), ("coverage.gates must be a list of {name, paths} entries.",)
    gates: list[PathGate] = []
    errors: list[str] = []
    for i, entry in enumerate(value):
        gate = _parse_path_gate(entry, {g.name for g in gates})
        if isinstance(gate, PathGate):
            gates.append(gate)
            continue
        name = entry.get("name") if isinstance(entry, dict) else None
        where = f"coverage.gates[{i}]" + (f" ({name!r})" if isinstance(name, str) else "")
        errors.append(f"{where}: {gate}")
    return tuple(gates), tuple(errors)


class _InvalidGateError(Exception):
    """Why one ``coverage.gates`` entry cannot be used; the message says so."""


def _parse_path_gate(entry: object, taken: set[str]) -> PathGate | str:
    """One ``coverage.gates`` entry, or what is wrong with it (the first problem found)."""
    try:
        fields = _gate_fields(entry)
        return PathGate(
            _gate_name(fields.get("name"), taken),
            _gate_paths(fields.get("paths")),
            _gate_threshold(fields.get("fail_under")),
            _gate_informational(fields.get("informational", False)),
        )
    except _InvalidGateError as exc:
        return str(exc)


def _gate_fields(entry: object) -> dict:
    if not isinstance(entry, dict):
        raise _InvalidGateError("must be a mapping with name and paths.")
    unknown = sorted(str(k) for k in entry if k not in _PATH_GATE_KEYS)
    if unknown:
        raise _InvalidGateError(
            f"unknown key {', '.join(unknown)}; expected {', '.join(_PATH_GATE_KEYS)}."
        )
    return entry


def _gate_name(name: object, taken: set[str]) -> str:
    if not isinstance(name, str) or not name.strip():
        raise _InvalidGateError("name must be a non-empty string.")
    if name in taken:
        raise _InvalidGateError("duplicate name; each gate needs its own.")
    return name


def _gate_paths(raw: object) -> tuple[str, ...]:
    paths = (raw,) if isinstance(raw, str) else raw
    if not isinstance(paths, (list, tuple)) or not paths:
        raise _InvalidGateError("paths must be a non-empty list of globs.")
    if not all(isinstance(p, str) and p.strip() for p in paths):
        raise _InvalidGateError("paths must be a non-empty list of globs.")
    try:
        spec = pathspec.PathSpec.from_lines("gitwildmatch", paths)
    except ValueError as exc:
        raise _InvalidGateError(f"invalid glob in paths: {exc}") from exc
    if not any(p.include for p in spec.patterns):
        # Only comments or ``!`` exclusions: the gate could never match a file.
        raise _InvalidGateError("paths must include a glob that is not a comment or a ! exclusion.")
    return tuple(paths)


def _gate_threshold(raw: object) -> float | None:
    threshold = _percent(raw)
    if raw is not None and threshold is None:
        raise _InvalidGateError(f"fail_under must be a number from 0 to 100, got {raw!r}.")
    return threshold


def _gate_informational(raw: object) -> bool:
    if not isinstance(raw, bool):
        raise _InvalidGateError(f"informational must be true or false, got {raw!r}.")
    return raw


def _report_entries(value: object) -> tuple[tuple[str, ...], dict[str, str]]:
    """``coverage.paths``: each entry a path or glob, or ``{path, path_prefix}``."""
    entries = value if isinstance(value, (list, tuple)) else [value]
    paths: list[str] = []
    prefixes: dict[str, str] = {}
    for entry in entries:
        if isinstance(entry, dict):
            path = entry.get("path")
            if not path:
                continue
            paths.append(str(path))
            if entry.get("path_prefix"):
                prefixes[str(path)] = str(entry["path_prefix"])
        elif entry:
            paths.append(str(entry))
    return tuple(paths), prefixes


def _percent(value: object) -> float | None:
    """A 0-100 percentage from config, ``None`` when absent or not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 <= value <= 100 else None


def _line_count(value: object) -> int | None:
    """A non-negative whole number from config, ``None`` when absent or not one."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def expand_report_patterns(patterns: Iterable[str], base: Path) -> list[Path]:
    """The report files *patterns* name, relative to *base*.

    A pattern is a literal path or a glob, used by both ``--report`` (relative
    to cwd) and ``coverage.paths`` (relative to the repo root). A path that
    exists as written is taken literally, even when it holds ``[``; anything
    else is expanded like discovery's globs (``**`` through the pruned walk,
    so ``**/lcov.info`` never reaches ``node_modules``). Its leading literal
    directories, absolute ones included, become the walk's root. A glob's
    matches are sorted; files are de-duplicated across patterns, first
    mention first. A pattern that names no file adds nothing.
    """
    snapshots: dict[Path, WalkSnapshot] = {}
    seen: set[Path] = set()
    out: list[Path] = []
    for pattern in patterns:
        if (base / pattern).is_file():
            found = [base / pattern]
        else:
            parts = Path(pattern).parts
            first = next((i for i, part in enumerate(parts) if _has_magic(part)), len(parts))
            root = base.joinpath(*parts[:first])
            rest = "/".join(parts[first:])
            found = sorted(_expand_pattern(root, rest, snapshots)) if rest else []
        for path in found:
            key = path.resolve()
            if key not in seen:
                seen.add(key)
                out.append(path)
    return out


def expand_report_args(args: Iterable[str], base: Path) -> dict[Path, str | None]:
    """Report arguments given on a command line, each mapped to its prefix (or ``None``).

    Each is a path or glob relative to *base*, optionally ``PATH=PREFIX``. The
    whole argument is expanded first, so a path or glob holding ``=``
    (``artifacts/shard=1/*.info``) stays one; only when it matches nothing is
    it split on the last ``=``, and the prefix applies to every file the left
    side matches. Raises :class:`FileNotFoundError` naming the argument when one
    matches no file: a report the caller named and did not get is a broken setup.
    """
    out: dict[Path, str | None] = {}
    for arg in args:
        pattern, prefix = arg, None
        matches = expand_report_patterns([arg], base)
        if not matches and "=" in arg:
            pattern, _, prefix = arg.rpartition("=")
            matches = expand_report_patterns([pattern], base)
        if not matches:
            where = f"{arg}: " if pattern != arg else ""
            raise FileNotFoundError(f"{where}no coverage report matches {pattern}.")
        for path in matches:
            out.setdefault(path, prefix or None)
    return out


@dataclass
class ResolvedCoverage:
    """Outcome of resolving a parsed report against the indexed tree."""

    # Canonical repo key -> engine coverage dict (the shape ``HealthAnalyzer``
    # consumes via ``coverage_map``).
    coverage_map: dict[str, dict] = field(default_factory=dict)
    # ``FileCoverage`` rows with ``file_path`` rewritten to canonical keys,
    # for DB persistence (``save_coverage_files``).
    files: list[FileCoverage] = field(default_factory=list)
    # The first report's format (the single-valued persisted column) and every
    # distinct format merged, in report order.
    source_format: str | None = None
    source_formats: list[str] = field(default_factory=list)
    # Diagnostics — surfaced to the user so "coverage didn't show up" is
    # never silent.
    matched_exact: int = 0
    matched_suffix: int = 0
    unmatched: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    # Report files ``coverage.ignore`` leaves out, resolved or not. Dropped,
    # and counted in neither ``matched`` nor ``unmatched``.
    ignored: int = 0
    # True when more than half the report's files failed to map to the tree.
    # Set by :func:`resolve_reports`; consumers must flag the aggregate as
    # partial rather than reporting the mapped subset's numbers as repo-wide.
    mapping_partial: bool = False
    # One format per report read, repeats kept, and the ``coverage.ignore``
    # applied: with ``mapping_partial``, what makes two measurements comparable.
    report_formats: list[str] = field(default_factory=list)
    ignore: tuple[str, ...] = ()
    # A partial mapping :func:`build_coverage_map` was not allowed to keep:
    # ``files`` and ``coverage_map`` are empty, the diagnostics stay.
    withheld: bool = False
    # With ``mapping_partial``, the :func:`suggest_prefixes` answer (``None``: abstained).
    suggested_prefixes: tuple[str, str] | None = None
    # When the reports actually read were written, as the oldest of their mtimes.
    # A report found on disk is a measurement from the last time the suite ran,
    # which can be long before the commit now at HEAD; the writers stamp the
    # ingest against this rather than live HEAD so drift reads forward from the
    # right commit (#3901). ``None`` when nothing was read from disk.
    measured_at: datetime | None = None
    # Files dropped because the report's lines no longer match the source, and why.
    alignment: Alignment = field(default_factory=Alignment)

    @property
    def matched(self) -> int:
        return self.matched_exact + self.matched_suffix

    @property
    def total(self) -> int:
        return self.matched + len(self.unmatched) + len(self.ambiguous)

    @property
    def provenance(self) -> CoverageProvenance:
        return CoverageProvenance(
            source_formats=tuple(self.source_formats),
            report_path_count=self.total,
            matched_path_count=self.matched,
            unmatched_path_count=len(self.unmatched),
            ambiguous_path_count=len(self.ambiguous),
            unmatched_sample=tuple((self.unmatched + self.ambiguous)[:UNMATCHED_SAMPLE_CAP]),
            mapping_partial=self.mapping_partial,
            scope=self.scope,
            measured_at=self.measured_at,
        )

    @property
    def scope(self) -> CoverageScope:
        return CoverageScope(
            report_formats=tuple(sorted(self.report_formats)),
            ignore=_in_order(self.ignore),
            mapping_partial=self.mapping_partial,
        )


#: Unmatched report paths kept for the diagnostic; the counts stay exact.
UNMATCHED_SAMPLE_CAP = 10


def _in_order(patterns: Iterable[str]) -> tuple[str, ...]:
    """*patterns* in order with repeats dropped, each kept at its last place.

    The last pattern that matches a path decides it, so an earlier copy of a
    pattern never decides anything and the result matches the same paths.
    """
    return tuple(reversed(dict.fromkeys(reversed(list(patterns)))))


@dataclass(frozen=True)
class CoverageProvenance:
    """Where an ingest's coverage came from, stored beside its rows.

    Counts are over the report's file entries. ``None`` means the writer did
    not know them, which is not zero.
    """

    source_formats: tuple[str, ...] = ()
    report_path_count: int | None = None
    matched_path_count: int | None = None
    unmatched_path_count: int | None = None
    ambiguous_path_count: int | None = None
    unmatched_sample: tuple[str, ...] = ()
    mapping_partial: bool = False
    # ``None`` when the writer did not resolve the reports itself.
    scope: CoverageScope | None = None
    # When the reports were written (the oldest of their mtimes), so the writer
    # can stamp the ingest at the commit the measurement describes instead of
    # the one that happens to be HEAD now (#3901). Transient: the stored columns
    # keep their shapes, and ``ingested_at`` stays the ingest time.
    measured_at: datetime | None = None


@dataclass(frozen=True)
class CoverageScope:
    """What makes two coverage measurements comparable.

    *report_formats* has one entry per report read (``("lcov", "lcov")`` for
    two lcov reports), sorted; *ignore* is the ``coverage.ignore`` applied, in
    the order written, since a ``!`` exception only re-includes what a pattern
    above it left out. A base and head that differ in either measured different things,
    and a partial mapping measured a fragment, so neither delta means anything
    (``patch_coverage.delta.incomparable_reasons``).
    """

    report_formats: tuple[str, ...] = ()
    ignore: tuple[str, ...] = ()
    mapping_partial: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_formats": list(self.report_formats),
            "ignore": list(self.ignore),
            "mapping_partial": self.mapping_partial,
        }

    @classmethod
    def from_dict(cls, data: object) -> CoverageScope | None:
        """The scope :meth:`to_dict` wrote, ``None`` for anything else."""
        if not isinstance(data, dict):
            return None
        formats, ignore = data.get("report_formats"), data.get("ignore")
        if not isinstance(formats, list) or not isinstance(ignore, list):
            return None
        return cls(
            report_formats=tuple(sorted(str(f) for f in formats)),
            ignore=_in_order(str(g) for g in ignore),
            mapping_partial=bool(data.get("mapping_partial", False)),
        )


def discover_artifacts(
    repo_root: Path,
    *,
    globs: tuple[str, ...] | list[str] | None = None,
) -> list[Path]:
    """Return coverage report files under *repo_root*, de-duplicated.

    Globs the filesystem directly (the report dirs are excluded from the
    indexed file set). Recursive ``**`` patterns are expanded through the
    shared pruned walk — ONE filesystem pass answers all of them, and the
    walk never descends into junk trees or nested git repos (recursive
    ``Path.glob`` did, and was filtered only post-hoc). Literal patterns
    stay direct file checks and single-level wildcards stay plain globs,
    so each pattern keeps its original location scoping (``lcov.info``
    matches at the root only, ``**/clover.xml`` anywhere). Results keep
    pattern-priority order, are de-duplicated by resolved path, and are
    capped at :data:`_MAX_ARTIFACTS`.
    """
    patterns = tuple(globs) if globs else DEFAULT_DISCOVERY_GLOBS
    snapshots: dict[Path, WalkSnapshot] = {}
    seen: set[Path] = set()
    out: list[Path] = []
    for pattern in patterns:
        for match in _expand_pattern(repo_root, pattern, snapshots):
            resolved = match.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            out.append(match)
            if len(out) >= _MAX_ARTIFACTS:
                return out
    return out


def _has_magic(text: str) -> bool:
    return any(ch in text for ch in "*?[")


def _expand_pattern(
    root: Path, pattern: str, snapshots: dict[Path, WalkSnapshot]
) -> Iterator[Path]:
    """Files under *root* matching the POSIX *pattern*, through the pruned walk.

    The one expansion behind discovery and ``expand_report_patterns``. A
    literal pattern is a direct file check; single-level wildcards are a
    bounded plain glob; ``**`` is served from a pruned walk of *root*
    (*snapshots* caches one per root), so it never enters dependency, cache
    or build trees, nested repositories, or symlinks. A pruned name the
    pattern spells literally as a directory, before or after a wildcard
    (``build/reports/**``, ``**/build/reports/**``), is an explicit opt-in to
    that name only; every other pruned name stays pruned.
    """
    if not _has_magic(pattern):
        direct = root / pattern
        if direct.is_file():
            yield direct
        return
    prune = _PRUNE_DIRS - {seg for seg in pattern.split("/")[:-1] if not _has_magic(seg)}
    if "**" in pattern:
        matches = _recursive_matches(root, pattern, snapshots, prune)
    else:
        # Single-level wildcards cannot recurse; a plain glob is bounded.
        matches = root.glob(pattern)
    for match in matches:
        # Safety net for the plain-glob paths, which do not prune.
        if match.is_file() and not _under_pruned(match, root, prune):
            yield match


def _recursive_matches(
    root: Path, pattern: str, snapshots: dict[Path, WalkSnapshot], prune: frozenset[str]
) -> Iterable[Path]:
    """A ``**`` pattern split at its first ``**``: a fixed (or shallow-globbed)
    root, and a tail served from the shared snapshot."""
    prefix, _, tail = pattern.partition("**")
    prefix = prefix.rstrip("/")
    tail = tail.lstrip("/") or "*"
    roots = [d for d in root.glob(prefix) if d.is_dir()] if _has_magic(prefix) else [root / prefix]
    if prune != _PRUNE_DIRS:
        # The snapshot never enters a pruned dir, so a pattern that opts into
        # one is walked live, entering only the names it spells.
        return chain.from_iterable(iter_glob(r, tail, prune_dirs=prune) for r in roots)
    if root not in snapshots:
        snapshots[root] = WalkSnapshot(root, prune_dirs=_PRUNE_DIRS)
    snap = snapshots[root]
    return chain.from_iterable(snap.iter_glob(r, tail) for r in roots)


def _under_pruned(match: Path, root: Path, prune: frozenset[str]) -> bool:
    """Whether *match* sits in a dir its pattern leaves pruned."""
    try:
        rel_parts = match.relative_to(root).parts
    except ValueError:
        rel_parts = match.parts
    return any(part in prune for part in rel_parts[:-1])


def normalize_report_path(
    raw: str,
    *,
    strip_prefix: str | None = None,
    path_prefix: str | None = None,
) -> str:
    """Normalize a report file path toward the canonical key shape.

    POSIX separators, no leading ``./`` or ``/``, optional drive letter
    dropped, then an optional configured *strip_prefix* removed and
    *path_prefix* prepended. The result is still not guaranteed to be a
    real repo key — that is what :func:`_match_key` is for — but it is the
    best deterministic starting point.
    """
    p = raw.strip().replace("\\", "/")
    # Drop a Windows drive letter (``C:/...``).
    if len(p) >= 2 and p[1] == ":":
        p = p[2:]
    while p.startswith("./"):
        p = p[2:]
    p = p.lstrip("/")
    if strip_prefix:
        sp = strip_prefix.replace("\\", "/").strip("/")
        if sp and p.startswith(sp + "/"):
            p = p[len(sp) + 1 :]
    if path_prefix:
        pp = path_prefix.replace("\\", "/").strip("/")
        if pp:
            p = f"{pp}/{p}"
    return p


#: Apex source extensions. Apex names are case-insensitive, so these files are
#: indexed and looked up by their case-folded basename.
_APEX_EXTS = (".cls", ".trigger")


def _index_name(base: str) -> str:
    folded = base.casefold()
    return folded if folded.endswith(_APEX_EXTS) else base


def _build_suffix_index(repo_keys: set[str]) -> dict[str, list[str]]:
    """Map each basename -> repo keys ending in that basename.

    Basename is the cheap first filter; trailing-segment overlap then
    disambiguates among same-named files (``mod.rs`` is everywhere in Rust).
    Apex files are keyed case-folded (:func:`_index_name`).
    """
    index: dict[str, list[str]] = defaultdict(list)
    for key in repo_keys:
        base = key.rsplit("/", 1)[-1]
        index[_index_name(base)].append(key)
    return index


def _apex_names(norm_path: str) -> tuple[str, ...]:
    """The Apex file basenames a Salesforce coverage entry can mean, case-folded.

    ``Foo.cls`` / ``Foo.trigger`` from the Apex JSON parser, or a bare ``Foo``
    (optionally under the CLI's ``no-map/``) meaning either. Empty otherwise.
    """
    segs = norm_path.split("/")
    if len(segs) == 2 and segs[0] == "no-map":
        segs = segs[1:]
    name = segs[0].casefold() if len(segs) == 1 else ""
    if name.endswith(_APEX_EXTS):
        return (name,)
    if not name or "." in name:
        return ()
    return tuple(name + ext for ext in _APEX_EXTS)


def _match_apex_package(hits: Sequence[str], package_dirs: Sequence[str]) -> tuple[str | None, bool]:
    """Select a unique Apex hit from the first package directory with matches."""
    for package_dir in package_dirs:
        in_package = [key for key in hits if key.startswith(package_dir.rstrip("/") + "/")]
        if in_package:
            return (in_package[0], False) if len(in_package) == 1 else (None, True)
    return (hits[0], False) if len(hits) == 1 else (None, bool(hits))


def _match_key(
    norm_path: str,
    repo_keys: set[str],
    suffix_index: dict[str, list[str]],
    *,
    prefer_dir: str | None = None,
    apex_package_dirs: Sequence[str] = (),
) -> tuple[str | None, bool]:
    """Resolve a normalized report path to a canonical key.

    Returns ``(key, ambiguous)``. ``key`` is None when nothing matched;
    ``ambiguous`` is True when several repo files tie on the longest
    trailing-segment overlap and *prefer_dir* (the report's own directory)
    does not single one out: we refuse to guess.

    A match must agree on more than the basename when the report names a
    directory: ``other/pkg/utils.py`` is not ``src/utils.py``. It is accepted
    when at least one directory also matches, or when the whole repo key is
    the tail of the report path (a root-level file under an absolute path).
    A path that runs through a dependency or environment directory
    (``node_modules``, ``site-packages``) is someone else's file and never
    matches by suffix.
    """
    if norm_path in repo_keys:
        return norm_path, False

    # Apex basenames can be duplicated across Salesforce packages. The project
    # manifest can disambiguate them by package directory priority.
    hits = [k for name in _apex_names(norm_path) for k in suffix_index.get(name, ())]
    if hits:
        return _match_apex_package(hits, apex_package_dirs)

    base = norm_path.rsplit("/", 1)[-1]
    candidates = suffix_index.get(_index_name(base))
    if not candidates:
        return None, False

    report_segs = norm_path.split("/")
    best_overlap = 0
    winners: list[str] = []
    for cand in candidates:
        overlap = _agreed_overlap(report_segs, cand.split("/"))
        if overlap is None:
            continue
        if overlap > best_overlap:
            best_overlap = overlap
            winners = [cand]
        elif overlap == best_overlap:
            winners.append(cand)

    if len(winners) > 1 and prefer_dir:
        winners = _nearest(winners, prefer_dir)
    if len(winners) == 1:
        return winners[0], False
    return None, bool(winners)


#: Directories whose files belong to a dependency or environment, not the repo.
VENDORED_DIRS = PRUNED_DIRS | frozenset({"site-packages", "dist-packages", "vendor"})


def _common_run(a: Iterable[str], b: Iterable[str]) -> int:
    """How many leading items *a* and *b* share."""
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


def _agreed_overlap(report_segs: list[str], cand_segs: list[str]) -> int | None:
    """Trailing segments shared, or ``None`` when the match rests on too little.

    See :func:`_match_key` for what counts as agreement.
    """
    overlap = _common_run(reversed(report_segs), reversed(cand_segs))
    if not (overlap >= 2 or overlap == len(cand_segs) or len(report_segs) == 1):
        return None
    if VENDORED_DIRS.intersection(report_segs[: len(report_segs) - overlap]):
        return None
    return overlap


def _nearest(keys: list[str], directory: str) -> list[str]:
    """The keys sharing the longest leading directory run with *directory*."""
    dir_segs = directory.split("/")

    def shared(key: str) -> int:
        return _common_run(key.split("/")[:-1], dir_segs)

    best = max(shared(k) for k in keys)
    return [k for k in keys if shared(k) == best] if best else keys


def _is_absolute(raw: str) -> bool:
    p = raw.strip().replace("\\", "/")
    return p.startswith("/") or (len(p) >= 2 and p[1] == ":")


def _resolve_path(
    raw: str,
    repo_keys: set[str],
    suffix_index: dict[str, list[str]],
    *,
    strip_prefix: str | None,
    path_prefix: str | None,
    origin_dir: str | None = None,
    source_roots: Sequence[str] = (),
    go_modules: Sequence[tuple[str, str]] = (),
    apex_package_dirs: Sequence[str] = (),
) -> tuple[str | None, bool, bool]:
    """``(key, ambiguous, exact)`` for one report path, aggregate or per-test.

    *origin_dir* is the report file's repo-relative directory and
    *source_roots* the report's own roots, as the report records them.

    Tried in order: the path joined to each Cobertura ``<source>`` root, the
    report's own statement of where its paths live (roots that disagree are
    ambiguous); then a relative path under the report's own directory and its
    parents, nearest first, since runners write paths relative to the package
    they ran in (a monorepo's ``packages/web/coverage/lcov.info`` naming
    ``src/index.ts``); then the path as written. Ties prefer the report's own
    directory. A configured *path_prefix* already says where the paths live,
    so it skips the report-directory step.

    Without a *path_prefix*, a path under a Go module's import path
    (*go_modules*, ``(module_path, module_dir)`` longest first) is first
    rewritten into that module's directory, which says where it lives too.
    """
    located = bool(path_prefix)
    if not path_prefix:
        in_module = _in_go_module(raw, go_modules)
        if in_module is not None:
            raw, located = in_module, True
    norm = normalize_report_path(raw, strip_prefix=strip_prefix, path_prefix=path_prefix)
    origin = origin_dir
    relative = not _is_absolute(raw)

    def match_path(path: str) -> tuple[str | None, bool]:
        return _match_key(
            path,
            repo_keys,
            suffix_index,
            prefer_dir=origin,
            apex_package_dirs=apex_package_dirs,
        )

    if relative and source_roots:
        found: dict[str, bool] = {}  # key -> matched a path exactly
        for root in source_roots:
            joined = normalize_report_path(
                f"{root.rstrip('/')}/{raw}", strip_prefix=strip_prefix, path_prefix=path_prefix
            )
            key, _ = match_path(joined)
            if key is not None:
                found[key] = found.get(key, False) or key in (joined, norm)
        if found:
            return _one_root(found)
    if origin and relative and not located:
        key = _under_origin(norm, origin, repo_keys)
        if key is not None:
            return key, False, True
    key, ambiguous = match_path(norm)
    return key, ambiguous, key is not None and norm == key


def _one_root(found: dict[str, bool]) -> tuple[str | None, bool, bool]:
    """The source-root step's answer: one key, or ambiguous when roots disagree."""
    if len(found) > 1:
        return None, True, False
    key, exact = next(iter(found.items()))
    return key, False, exact


def _in_go_module(raw: str, go_modules: Sequence[tuple[str, str]]) -> str | None:
    """*raw* rewritten from a Go import path to its repo path, ``None`` outside every module."""
    for module_path, module_dir in go_modules:
        if raw.startswith(module_path + "/"):
            rest = raw[len(module_path) + 1 :]
            return f"{module_dir}/{rest}" if module_dir else rest
    return None


#: Directories whose ``go.mod`` is not a module of this repository's own code.
_GO_MOD_SKIP_DIRS = frozenset({"vendor", "testdata"})


def _go_modules(repo_root: Path) -> list[tuple[str, str]]:
    """``(module_path, module_dir)`` for each ``go.mod`` on disk, longest module path first.

    Go coverprofiles name files by import path (``example.com/m/main.go``), so
    a module in a subdirectory only matches once its path is mapped back. Read
    from disk through the pruned walk, not from the index: the traverser
    never keeps ``go.mod`` as a file.
    """
    modules: dict[str, str] = {}
    found = []
    for go_mod in iter_glob(repo_root, "go.mod"):
        rel = go_mod.relative_to(repo_root)
        if go_mod.is_file() and not _GO_MOD_SKIP_DIRS.intersection(rel.parts):
            found.append(rel)
    # Shallowest first, then by path: when two go.mod files declare the same
    # module path (a copied fixture, an example), the one nearest the root wins.
    for rel in sorted(found, key=lambda p: (len(p.parts), p.as_posix())):
        try:
            text = (repo_root / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        module_path = _module_directive(text)
        if module_path and module_path not in modules:
            module_dir = rel.parent.as_posix()
            modules[module_path] = "" if module_dir == "." else module_dir
    return sorted(modules.items(), key=lambda m: (-len(m[0]), m[0]))


def _module_directive(go_mod: str) -> str | None:
    # A local reader rather than the Go import resolver's: importing that
    # pulls the whole ingestion package into the index-free coverage gate.
    for line in go_mod.splitlines():
        parts = line.split("//", 1)[0].split(None, 1)
        if len(parts) == 2 and parts[0] == "module":
            return parts[1].strip().strip("\"`") or None
    return None


def _under_origin(norm: str, origin: str, repo_keys: set[str]) -> str | None:
    """*norm* under the report's directory or its nearest parent that has it."""
    segs = origin.split("/")
    for depth in range(len(segs), 0, -1):
        candidate = "/".join([*segs[:depth], norm])
        if candidate in repo_keys:
            return candidate
    return None


def _merge_into(dst: FileCoverage, src: FileCoverage) -> None:
    """Hit-wins merge of *src* into *dst* (same canonical key).

    A line covered by any report counts as covered; this enables
    multi-suite / multi-language ingestion with no config.
    """
    covered = set(dst.covered_lines) | set(src.covered_lines)
    coverable = set(dst.coverable_lines) | set(src.coverable_lines)
    total = max(dst.total_coverable_lines, src.total_coverable_lines, len(covered), len(coverable))
    # A counts-only report (a deploy result) states how many lines were hit but
    # not which, so its line set is empty. Keep the larger stated count rather
    # than recounting from the sets alone. A count of None means the source
    # stated only a percentage, so it adds nothing here.
    hit = min(
        max(len(covered), dst.covered_line_count or 0, src.covered_line_count or 0),
        total,
    )
    dst.covered_lines = sorted(covered)
    dst.coverable_lines = sorted(coverable)
    dst.total_coverable_lines = total
    dst.covered_line_count = hit
    dst.line_coverage_pct = round(hit / total * 100.0, 2) if total else 0.0
    if src.branch_coverage_pct is not None:
        dst.branch_coverage_pct = (
            src.branch_coverage_pct
            if dst.branch_coverage_pct is None
            else max(dst.branch_coverage_pct, src.branch_coverage_pct)
        )
    # Branches are not identified across reports, so the per-line max is a lower bound.
    for line, (taken, total) in src.branch_lines.items():
        prev_taken, prev_total = dst.branch_lines.get(line, (0, 0))
        dst.branch_lines[line] = (max(prev_taken, taken), max(prev_total, total))
    dst.branch_lines = dict(sorted(dst.branch_lines.items()))


def _note_format(result: ResolvedCoverage, source_format: str | None) -> None:
    """Record a report's format: the first as ``source_format``, every one once."""
    if source_format in (None, "unknown"):
        return
    if result.source_format is None:
        result.source_format = source_format
    if source_format not in result.source_formats:
        result.source_formats.append(source_format)


def _merge_keyed(by_key: dict[str, FileCoverage], key: str, fc: FileCoverage) -> None:
    """Add a copy of *fc* under *key*, merged hit-wins with what is there."""
    resolved_fc = FileCoverage(
        file_path=key,
        line_coverage_pct=fc.line_coverage_pct,
        branch_coverage_pct=fc.branch_coverage_pct,
        covered_lines=list(fc.covered_lines),
        total_coverable_lines=fc.total_coverable_lines,
        coverable_lines=list(fc.coverable_lines),
        covered_line_count=fc.covered_line_count,
        branch_lines=dict(fc.branch_lines),
    )
    if key in by_key:
        _merge_into(by_key[key], resolved_fc)
    else:
        by_key[key] = resolved_fc


def resolve_reports(
    reports: list[CoverageReport],
    repo_keys: set[str],
    *,
    strip_prefix: str | None = None,
    path_prefix: str | None = None,
    ignore: Sequence[str] = (),
    go_modules: Sequence[tuple[str, str]] = (),
    apex_package_dirs: Sequence[str] = (),
) -> ResolvedCoverage:
    """Resolve one or more parsed reports against the indexed tree.

    Reports are merged hit-wins by canonical key. Returns the engine
    ``coverage_map``, rewritten ``FileCoverage`` rows for persistence, and
    diagnostics (matched/unmatched/ambiguous) for loud reporting.

    A report's own ``path_prefix`` wins over *path_prefix*. Entries *ignore*
    matches (gitignore syntax), on their resolved key or, when they resolve to
    none, on their normalized report path, are dropped and counted in
    ``ignored``. *go_modules* applies to Go coverprofiles only and is
    described at :func:`_resolve_path`.
    """
    suffix_index = _build_suffix_index(repo_keys)
    ignore_spec = pathspec.PathSpec.from_lines("gitwildmatch", ignore)
    result = ResolvedCoverage(ignore=tuple(ignore))
    by_key: dict[str, FileCoverage] = {}
    report_file_count = 0
    for report in reports:
        prefix = report.path_prefix or path_prefix
        # Only a coverprofile names files by import path; ``module web`` must
        # not rewrite an lcov report's ``web/src/x.ts``.
        modules = go_modules if report.source_format == "go-coverprofile" else ()
        _note_format(result, report.source_format)
        result.report_formats.append(report.source_format)
        for fc in report.files:
            report_file_count += 1
            key, ambiguous, exact = _resolve_path(
                fc.file_path,
                repo_keys,
                suffix_index,
                strip_prefix=strip_prefix,
                path_prefix=prefix,
                origin_dir=report.origin_dir,
                source_roots=report.source_roots,
                go_modules=modules,
                apex_package_dirs=apex_package_dirs,
            )
            # An entry that resolves is ignored by its key; one that does not,
            # by the path the report wrote.
            where = key or normalize_report_path(
                fc.file_path, strip_prefix=strip_prefix, path_prefix=prefix
            )
            if ignore_spec.match_file(where):
                result.ignored += 1
            elif key is None:
                (result.ambiguous if ambiguous else result.unmatched).append(fc.file_path)
            else:
                result.matched_exact += exact
                result.matched_suffix += not exact
                _merge_keyed(by_key, key, fc)

    # Severe mapping loss is a property of the *report*, not of the matched
    # subset: a 200-file report that mapped 20 files is a fragment no matter
    # how coherent those 20 look. Majority-unmapped is the threshold the
    # coverage path already documents as the "treats loss as success" trap
    # (issue #1746), and it deliberately avoids a hard ratio on the matched
    # side so monorepos ingesting one package's report stay unflagged.
    # Ignored entries were dropped on purpose, so they count on neither side.
    result.mapping_partial = mostly_unmapped(result.matched, report_file_count - result.ignored)
    if result.mapping_partial:
        result.suggested_prefixes = suggest_prefixes(
            result.unmatched + result.ambiguous, repo_keys, mapped=by_key
        )

    for key, fc in by_key.items():
        result.coverage_map[key] = coverage_map_entry(fc, result.source_format)
    result.files = list(by_key.values())
    return result


def mostly_unmapped(matched: int, measured: int) -> bool:
    """Whether fewer than half of *measured* report files mapped: the ingest is a fragment.

    A fragment is stored or scored only when the caller allows it
    (``coverage add --allow-partial``); every other reader drops it.
    """
    return bool(measured) and matched * 2 < measured


#: Unmapped report paths :func:`suggest_prefixes` looks at; enough to vote, cheap to scan.
_SUGGEST_SAMPLE = 200


def suggest_prefixes(
    unmapped: Sequence[str], repo_keys: set[str], mapped: Iterable[str] = ()
) -> tuple[str, str] | None:
    """The ``(strip_prefix, path_prefix)`` that maps most *unmapped* report paths onto *repo_keys*.

    Each path votes for every rewrite that turns it into an indexed key: drop
    the leading segments before its longest shared tail with a key, prepend
    that key's own leading segments. Either side may be ``""`` (nothing to
    set). A tie in votes goes to the rewrite whose ``path_prefix`` holds more
    of the *mapped* keys, the files the same report did resolve (a monorepo
    package's report whose shared file names tie between packages).
    ``None`` (abstain) unless one rewrite explains more than half the paths
    and no other ranks as high.
    """
    sample = list(dict.fromkeys(normalize_report_path(p) for p in unmapped[:_SUGGEST_SAMPLE]))
    suffix_index = _build_suffix_index(repo_keys)
    votes: Counter[tuple[str, str]] = Counter()
    for norm in sample:
        segs = norm.split("/")
        rewrites: set[tuple[str, str]] = set()
        for key in suffix_index.get(_index_name(segs[-1]), ()):
            key_segs = key.split("/")
            tail = _common_run(reversed(segs), reversed(key_segs))
            rewrites.add(("/".join(segs[:-tail]), "/".join(key_segs[:-tail])))
        rewrites.discard(("", ""))
        votes.update(rewrites)
    mapped = list(mapped)

    def rank(rewrite: tuple[str, str]) -> tuple[int, int]:
        prefix = rewrite[1] + "/"
        return votes[rewrite], sum(k.startswith(prefix) for k in mapped) if rewrite[1] else 0

    ranked = sorted(votes, key=rank, reverse=True)
    if not ranked or votes[ranked[0]] * 2 <= len(sample):
        return None
    if len(ranked) > 1 and rank(ranked[0]) == rank(ranked[1]):
        return None
    return ranked[0]


def prefix_hint(suggested: tuple[str, str] | None) -> str:
    """What to change so a partial mapping maps, worded for every surface alike."""
    if suggested is None:
        return "fix coverage.strip_prefix or coverage.path_prefix in .repowise/config.yaml"
    named = [
        f"{name}: {value}"
        for name, value in zip(("coverage.strip_prefix", "coverage.path_prefix"), suggested, strict=True)
        if value
    ]
    return f"set {' and '.join(named)} in .repowise/config.yaml"


@dataclass
class ResolvedTestCoverage:
    """Outcome of resolving a :class:`ContextCoverageReport` against the tree.

    Mirrors :class:`ResolvedCoverage` but keeps the test dimension: every
    record's ``file_path`` (and, best-effort, ``test_file``) is rewritten to
    a canonical repo key. ``has_contexts`` propagates the loud-degradation
    signal so a report with no contexts stays visibly empty.
    """

    records: list[TestCoverage] = field(default_factory=list)
    source_format: str | None = None
    has_contexts: bool = False
    matched_exact: int = 0
    matched_suffix: int = 0
    # Report source paths that did not map to an indexed file.
    unmatched: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    # How many records had their test's own file resolved to a repo key.
    test_files_resolved: int = 0
    # Records whose source ``coverage.ignore`` leaves out.
    ignored: int = 0

    @property
    def matched(self) -> int:
        return self.matched_exact + self.matched_suffix

    @property
    def mapping_partial(self) -> bool:
        """:func:`mostly_unmapped` over distinct source files, as for the aggregate."""
        mapped = len({r.file_path for r in self.records})
        missed = len(set(self.unmatched)) + len(set(self.ambiguous))
        return mostly_unmapped(mapped, mapped + missed)


def resolve_test_reports(
    report: ContextCoverageReport,
    repo_keys: set[str],
    *,
    strip_prefix: str | None = None,
    path_prefix: str | None = None,
    ignore: Sequence[str] = (),
) -> ResolvedTestCoverage:
    """Resolve per-test records against the indexed tree.

    Uses the aggregate resolver (:func:`_resolve_path`, with the report's own
    directory, ``report.origin_dir``) for *both* the source path and the
    test's own file, so a per-test record maps wherever the same path in an
    aggregate report would. Records whose source path does not map to the
    tree are dropped and counted in ``unmatched`` / ``ambiguous``; records
    whose source *ignore* matches (as in :func:`resolve_reports`) are dropped
    and counted in ``ignored``.
    """
    suffix_index = _build_suffix_index(repo_keys)
    ignore_spec = pathspec.PathSpec.from_lines("gitwildmatch", ignore)
    out = ResolvedTestCoverage(source_format=report.source_format, has_contexts=report.has_contexts)
    resolve_kw = {
        "strip_prefix": strip_prefix,
        "path_prefix": path_prefix,
        "origin_dir": report.origin_dir,
    }
    for rec in report.records:
        key, ambiguous, exact = _resolve_path(rec.file_path, repo_keys, suffix_index, **resolve_kw)
        named = key or normalize_report_path(
            rec.file_path, strip_prefix=strip_prefix, path_prefix=path_prefix
        )
        if ignore_spec.match_file(named):
            out.ignored += 1
            continue
        if key is None:
            if ambiguous:
                out.ambiguous.append(rec.file_path)
            else:
                out.unmatched.append(rec.file_path)
            continue
        if exact:
            out.matched_exact += 1
        else:
            out.matched_suffix += 1

        test_key: str | None = None
        head = rec.test_file or nodeid_test_file(rec.test_id)
        if head:
            tkey, _, _ = _resolve_path(head, repo_keys, suffix_index, **resolve_kw)
            if tkey is not None:
                test_key = tkey
                out.test_files_resolved += 1
        elif report.source_format == "coverage.py":
            raw_id = rec.test_id.split("|", 1)[0].strip()
            for module, _ in dotted_module_paths(raw_id, min_parts=2):
                tnorm = normalize_report_path(
                    module + ".py", strip_prefix=strip_prefix, path_prefix=path_prefix
                )
                tkey, ambiguous = _match_key(tnorm, repo_keys, suffix_index)
                if ambiguous:
                    break
                if tkey is not None:
                    test_key = tkey
                    out.test_files_resolved += 1
                    break

        out.records.append(
            TestCoverage(
                test_id=rec.test_id,
                file_path=key,
                covered_lines=list(rec.covered_lines),
                source_format=rec.source_format,
                test_file=test_key,
            )
        )
    return out


#: Sentinel error note for a recognized coverage report that measured zero files.
EMPTY_COVERAGE_REPORT_NOTE = "measured no files, skipped"


def build_coverage_map(
    repo_root: Path,
    report_paths: list[Path],
    repo_keys: set[str],
    *,
    coverage_format: str | None = None,
    strip_prefix: str | None = None,
    path_prefix: str | None = None,
    report_prefixes: Mapping[Path, str | None] | None = None,
    ignore: Sequence[str] = (),
    allow_partial: bool = False,
    check_alignment: bool = True,
) -> tuple[ResolvedCoverage, list[tuple[Path, str]]]:
    """Read + parse + resolve coverage reports end-to-end.

    Returns the :class:`ResolvedCoverage` and a list of ``(path, error)``
    for reports that could not be read or parsed (caller decides how loud
    to be). Unreadable/empty reports are skipped, never fatal.

    *report_prefixes* gives a report its own prefix (``--report PATH=PREFIX``,
    a ``coverage.paths`` mapping entry), overriding *path_prefix*. *ignore* is
    ``coverage.ignore``. A Go coverprofile's import paths are mapped back to
    the directories of the ``go.mod`` files on disk.

    A partial mapping (:func:`mostly_unmapped`) keeps no coverage unless
    *allow_partial*; it comes back ``withheld`` so nothing stores or scores a
    fragment as the repository's coverage.

    With *check_alignment*, a file whose report lines no longer match its
    source on disk is dropped (:func:`.alignment.drop_misaligned`) and listed in
    ``alignment``; pass ``False`` when the reports describe another commit.
    """
    prefixes = report_prefixes or {}
    parsed: list[CoverageReport] = []
    parsed_paths: list[Path] = []
    errors: list[tuple[Path, str]] = []
    for path in report_paths:
        if is_coverage_data_file(path):
            errors.append((path, COVERAGE_DATA_FILE_NOTE))
            continue
        try:
            text = read_report_text(path)
        except OSError as exc:
            errors.append((path, f"could not read: {exc}"))
            continue
        except UnicodeDecodeError:
            errors.append((path, "not a text coverage report"))
            continue
        report = parse_coverage(text, format=coverage_format)
        if not report.files:
            msg = (
                EMPTY_COVERAGE_REPORT_NOTE
                if report.source_format != "unknown" and detect_format(text) == report.source_format
                else f"no coverage entries (detected={report.source_format})"
            )
            errors.append((path, msg))
            continue
        report.origin_dir = report_origin_dir(path, repo_root)
        report.path_prefix = prefixes.get(path)
        parsed.append(report)
        parsed_paths.append(path)
    resolved = resolve_reports(
        parsed,
        repo_keys,
        strip_prefix=strip_prefix,
        path_prefix=path_prefix,
        ignore=ignore,
        apex_package_dirs=_salesforce_package_dirs(repo_root),
        # The walk only when a coverprofile needs it.
        go_modules=(
            _go_modules(repo_root)
            if any(r.source_format == "go-coverprofile" for r in parsed)
            else ()
        ),
    )
    if resolved.mapping_partial and not allow_partial:
        resolved.coverage_map, resolved.files, resolved.withheld = {}, [], True
    if check_alignment and resolved.files:
        resolved.files, resolved.alignment = drop_misaligned(Path(repo_root), resolved.files)
        for key in resolved.alignment.reasons:
            del resolved.coverage_map[key]
    # Only the reports that were actually read: one unreadable or empty
    # artifact must not drag the whole measurement back to its own date. A
    # withheld mapping contributed no rows at all, so it reports no time.
    resolved.measured_at = None if resolved.withheld else oldest_report_time(parsed_paths)
    return resolved, errors


def _salesforce_package_dirs(repo_root: Path) -> tuple[str, ...]:
    """Package directory priority from ``sfdx-project.json``, if usable."""
    try:
        path = repo_root / "sfdx-project.json"
        manifest = load_json(path.read_text(encoding="utf-8"), path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return ()
    directories = manifest.get("packageDirectories") if isinstance(manifest, dict) else None
    if not isinstance(directories, list):
        return ()
    prepared: list[tuple[str, bool]] = []
    for entry in directories:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            continue
        path = entry["path"].strip().strip("/")
        if path:
            prepared.append((path, entry.get("default") is True))
    defaults = tuple(path for path, default in prepared if default)
    default_paths = set(defaults)
    remaining = tuple(
        path for path, default in prepared if not default and path not in default_paths
    )
    return defaults + remaining


def oldest_report_time(paths: Iterable[Path]) -> datetime | None:
    """The oldest mtime among *paths*, as an aware UTC datetime.

    A coverage report is written when the suite runs, not when repowise reads
    it, so the oldest of several merged reports is the one whose lines have had
    the most chance to move since. ``None`` when *paths* is empty or none of
    them can be stat'ed: the caller then stamps with live HEAD, which is what a
    report written just now is anyway.
    """
    times: list[float] = []
    for path in paths:
        try:
            times.append(path.stat().st_mtime)
        except OSError:
            continue
    return datetime.fromtimestamp(min(times), UTC) if times else None


def report_origin_dir(path: Path, repo_root: Path) -> str | None:
    """*path*'s directory relative to *repo_root* (POSIX), ``None`` outside it or at its root."""
    try:
        rel = path.resolve().parent.relative_to(repo_root.resolve()).as_posix()
    except (OSError, ValueError):
        return None
    return rel if rel not in ("", ".") else None


def _optional_flag(value: object) -> bool | None:
    """A switch whose absence means something of its own: unset or unreadable is ``None``."""
    try:
        return parse_flag(value)
    except ValueError:
        return None
