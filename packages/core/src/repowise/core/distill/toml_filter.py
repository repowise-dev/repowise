"""Data-driven output filters loaded from TOML definitions.

A whole new command filter becomes a ``.toml`` data file with inline tests,
not a Python module plus router/config/doctor edits. One generic applier
(:class:`TomlFilter`) interprets every definition, so the count of supported
commands scales with data, not code.

The applier adds one guarantee on top of the raw declaration: **a run that shows
a sign of failure is never shortened.** The reason of a failure is often a line no
pattern knows (a source line, a version conflict, a warning above the error), so
on a non-zero exit, an error in the output, or a command that may hide its exit code,
:meth:`TomlFilter.distill` raises and the engine shows the full output. A filter
author cannot author a reason away, which is what makes accepting data-authored
definitions safe.

Supported fields: ``description``, ``priority``, ``min_lines``,
``match_command``, ``match_content``, ``needs_content``, ``strip_lines_matching``,
``strip_blocks``, ``no_op_lines_matching``, ``truncate_lines_at``, ``max_lines``,
``tail_lines``, ``on_empty``.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import structlog

from repowise.core.config_text import load_toml
from repowise.core.distill.filters.base import (
    OutputFilter,
    cap_block,
    is_error_line,
)
from repowise.core.distill.registry import filter_registry

logger = structlog.get_logger(__name__)

#: Directory of built-in TOML filter definitions (one file = one filter family).
_BUILTIN_DIR = Path(__file__).parent / "filters_toml"

#: After these the shell may report another command's exit code: `npm ci | tail`,
#: `npm ci || true`, `npm ci; true`.
_HIDES_EXIT_CODE_RE = re.compile(r"[|;\n]")


def _may_have_failed(lines: list[str], command: str, exit_code: int) -> bool:
    return (
        exit_code != 0
        or bool(_HIDES_EXIT_CODE_RE.search(command.strip()))
        or any(is_error_line(ln) for ln in lines)
    )


class TomlFilter(OutputFilter):
    """One filter defined entirely by a TOML mapping.

    Not registered via the class decorator (there is one class, many
    instances); :func:`load_toml_filters` builds one instance per definition
    and registers it directly with :meth:`FilterRegistry.register_instance`.
    """

    def __init__(self, spec: dict[str, Any], *, origin: str = "<builtin>") -> None:
        self.name = str(spec["name"])
        self.origin = origin
        self.priority = int(spec.get("priority", 50))
        self.min_lines = int(spec.get("min_lines", 8))
        self.description = str(spec.get("description", ""))
        self._cmd_re = _opt_re(spec.get("match_command"))
        self._content_re = _opt_re(spec.get("match_content"))
        self._needs_content = bool(spec.get("needs_content", False))
        self._no_op = [re.compile(p) for p in spec.get("no_op_lines_matching", [])]
        self._strip = [re.compile(p) for p in spec.get("strip_lines_matching", [])] + self._no_op
        self._blocks = [
            (re.compile(b["start"]), re.compile(b["end"])) for b in spec.get("strip_blocks", [])
        ]
        self._truncate_at = spec.get("truncate_lines_at")
        self._max_lines = spec.get("max_lines")
        self._tail_lines = spec.get("tail_lines")
        self._on_empty = spec.get("on_empty")

    # -- routing ---------------------------------------------------------------

    def matches_command(self, command: str) -> bool:
        return bool(self._cmd_re and self._cmd_re.search(command))

    def matches_content(self, output: str) -> bool:
        return bool(self._content_re and self._content_re.search(output))

    # -- distillation ----------------------------------------------------------

    def distill(self, output: str, *, command: str = "", exit_code: int = 0) -> str:
        lines = output.splitlines()
        # Asked of every line, before any is dropped: what a definition calls
        # noise must not hide an error.
        if _may_have_failed(lines, command, exit_code):
            raise ValueError(f"{self.name}: the run may have failed")
        if self._needs_content and not self.matches_content(output):
            raise ValueError(f"{self.name}: not the output this filter knows")

        noise = self._noise(lines)
        kept = [self._truncate(ln) for ln, dropped in zip(lines, noise, strict=True) if not dropped]
        if kept:
            return "\n".join(self._apply_caps(kept))
        if self._on_empty is not None and self._is_no_op(lines):
            return str(self._on_empty)
        raise ValueError(f"{self.name}: nothing left after filtering")

    def _noise(self, lines: list[str]) -> list[bool]:
        """Whether each line is one the definition drops."""
        noise = [any(p.search(ln) for p in self._strip) for ln in lines]
        for start, end in self._blocks:
            opened: int | None = None
            for i, ln in enumerate(lines):
                if start.search(ln):
                    opened = i
                elif opened is not None and end.search(ln):
                    # Only a block whose end was printed is dropped.
                    noise[opened : i + 1] = [True] * (i + 1 - opened)
                    opened = None
        return noise

    def _is_no_op(self, lines: list[str]) -> bool:
        """True when the output is no-op lines, blank lines aside."""
        printed = [ln for ln in lines if ln.strip()]
        return bool(printed) and all(any(p.search(ln) for p in self._no_op) for ln in printed)

    def _truncate(self, line: str) -> str:
        if self._truncate_at and len(line) > int(self._truncate_at):
            return line[: int(self._truncate_at) - 1] + "…"
        return line

    def _apply_caps(self, lines: list[str]) -> list[str]:
        if self._max_lines and self._tail_lines:
            return cap_block(lines, int(self._max_lines), int(self._tail_lines))
        if self._max_lines:
            return cap_block(lines, int(self._max_lines), 0)
        if self._tail_lines:
            return cap_block(lines, 0, int(self._tail_lines))
        return lines


def _opt_re(pattern: Any) -> re.Pattern[str] | None:
    return re.compile(str(pattern)) if pattern else None


def parse_toml_filters(path: Path) -> list[TomlFilter]:
    """Build the :class:`TomlFilter` instances declared in one ``.toml`` file.

    Best-effort: a malformed file or a single bad definition is logged and
    skipped, never fatal — one broken filter must not disable the engine.
    Registration is left to the caller so this stays a pure parse.
    """
    filters: list[TomlFilter] = []
    try:
        data = load_toml(path.read_text(encoding="utf-8"), path)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        logger.warning("distill: skipping unreadable TOML filter", path=str(path), error=str(exc))
        return filters
    for name, spec in (data.get("filters") or {}).items():
        try:
            filters.append(TomlFilter({"name": name, **spec}, origin=path.name))
        except (re.error, KeyError, TypeError, ValueError) as exc:
            logger.warning(
                "distill: skipping invalid TOML filter",
                path=str(path),
                filter=name,
                error=str(exc),
            )
    return filters


def load_toml_filters(directory: Path | None = None) -> list[TomlFilter]:
    """Parse every ``*.toml`` in *directory* and register the filters.

    Files are loaded in sorted order for a stable content-sniff tie-break.
    Returns the filters that registered, for callers (tests, doctor) that want
    to inspect what loaded.
    """
    directory = directory or _BUILTIN_DIR
    loaded: list[TomlFilter] = []
    if not directory.is_dir():
        return loaded
    for path in sorted(directory.glob("*.toml")):
        for f in parse_toml_filters(path):
            filter_registry.register_instance(f)
            loaded.append(f)
    return loaded
