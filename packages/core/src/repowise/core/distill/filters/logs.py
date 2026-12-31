"""Generic log compaction via template collapse.

Lines are normalized (timestamps, numbers, hex ids -> placeholders) into
templates; repeats keep their first occurrence annotated with a count.
Errors are sacred: every ERROR/FATAL/CRITICAL line survives verbatim.
Deliberately the lowest-priority filter — it only sniffs content that
really looks like logs, so it never shadows the structured filters.
"""

from __future__ import annotations

import re
from typing import ClassVar

from repowise.core.distill.filters.base import OutputFilter, is_failure_line
from repowise.core.distill.registry import filter_registry

# `tail` reads any file: without a log's name, its lines have to look like a log.
_COMMAND_RE = re.compile(
    r"^(journalctl\b|docker(?:\.exe)? logs\b|kubectl(?:\.exe)? logs\b|"
    r"(?:tail|cat|type|gc|get-content)\b.*\.log\b)"
)

_LEVEL_RE = re.compile(r"\b(CRITICAL|FATAL|ERROR|ERR|WARNING|WARN|INFO|DEBUG|TRACE)\b")
_SEVERE_RE = re.compile(r"\b(CRITICAL|FATAL|ERROR|ERR)\b")
# The level as a field: logfmt `level=error`, JSON `"level":"error"`, pino `"level":50`.
_LEVEL_FIELD_RE = re.compile(r'(?i)(?:\b|_)(?:level|lvl|severity)"?\s*[=:]\s*"?(\w+)')
_SEVERE_LEVELS = frozenset({"critical", "fatal", "panic", "error", "err", "50", "60"})
_TS_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
    r"|\d{2}:\d{2}:\d{2}(?:[.,]\d+)?"
    r"|\[\d{4}-\d{2}-\d{2}[^\]]*\]"
)
_HEX_RE = re.compile(r"\b[0-9a-fA-F]{8,}\b")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")

_MAX_LINES = 100


@filter_registry.register
class LogsFilter(OutputFilter):
    name: ClassVar[str] = "logs"
    priority: ClassVar[int] = 90
    min_lines: ClassVar[int] = 40

    def matches_command(self, command: str) -> bool:
        return bool(_COMMAND_RE.match(command))

    def matches_content(self, output: str) -> bool:
        lines = [ln for ln in output.splitlines() if ln.strip()]
        if len(lines) < self.min_lines:
            return False
        loggy = sum(
            1
            for ln in lines
            if _LEVEL_RE.search(ln) or _TS_RE.search(ln) or _LEVEL_FIELD_RE.search(ln)
        )
        return loggy / len(lines) > 0.6

    def distill(self, output: str, *, command: str = "", exit_code: int = 0) -> str:
        lines = output.splitlines()
        kept: list[tuple[int, str]] = []  # (original index, line)
        counts: dict[str, int] = {}
        template_at: dict[int, str] = {}  # position in kept -> template
        severe = 0

        for i, line in enumerate(lines):
            if not line.strip():
                continue
            if _is_severe(line):
                severe += 1
                kept.append((i, line))
                continue
            template = _template(line)
            if template in counts:
                counts[template] += 1
            else:
                counts[template] = 1
                template_at[len(kept)] = template
                kept.append((i, line))

        if severe == 0 and len(counts) == len([ln for ln in lines if ln.strip()]):
            # Nothing collapsed and nothing severe: not actually repetitive logs.
            raise ValueError("log output with no repetition to collapse")

        rendered: list[str] = []
        for pos, (_, line) in enumerate(kept):
            similar = counts.get(template_at.get(pos, ""), 1)
            rendered.append(f"{line}  (x{similar} similar)" if similar > 1 else line)

        if len(rendered) > _MAX_LINES:
            # Keep head/tail plus every line about a failure in between.
            head, tail = 30, 40
            middle = rendered[head:-tail]
            severe_middle = [ln for ln in middle if _is_severe(ln) or is_failure_line(ln)]
            elided = len(middle) - len(severe_middle)
            rendered = (
                rendered[:head]
                + severe_middle
                + [f"  ... ({elided} distinct log lines elided) ..."]
                + rendered[-tail:]
            )
        return "\n".join(rendered)


def _level_fields(line: str) -> list[str]:
    """Every level named in *line*: its message can quote one too."""
    return [level.lower() for level in _LEVEL_FIELD_RE.findall(line)]


def _is_severe(line: str) -> bool:
    return bool(_SEVERE_RE.search(line)) or not _SEVERE_LEVELS.isdisjoint(_level_fields(line))


_KV_RE = re.compile(r"(?<==)[^\s,;\]]+")
_QUOTED_RE = re.compile(r'"[^"]*"|\'[^\']*\'')


def _template(line: str) -> str:
    """Normalize volatile fields so repeated events share one template.

    Timestamps, numbers, hex ids, quoted strings, and ``key=value`` values all
    become placeholders — "parsed file path=a.py took_ms=3" and
    "parsed file path=b.py took_ms=9" collapse into one event template. The level
    stays: a warning is not a repeat of an info line with the same fields.
    """
    t = _TS_RE.sub("<ts>", line)
    t = _QUOTED_RE.sub("<q>", t)
    t = _KV_RE.sub("<v>", t)
    t = _HEX_RE.sub("<hex>", t)
    t = _NUM_RE.sub("<n>", t)
    return f"{' '.join(_level_fields(line))} {t}"
