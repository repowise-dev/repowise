"""Fix-first units for performance opportunities."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from repowise.core.analysis.health.perf.actionability import to_investigate
from repowise.core.analysis.health.perf.opportunities import PROFILE_IT
from repowise.core.analysis.health.queue.eligibility import perf_low_priority
from repowise.core.analysis.health.queue.value import (
    perf_confidence,
    perf_ready,
    perf_value,
    perf_worth,
)
from repowise.core.analysis.health.rows import detail_map, field
from repowise.core.analysis.health.worth import execution_role
from repowise.core.evidence.format_v1 import is_import_row, template_row_line
from repowise.core.evidence.function_tests import PER_TEST_MAP
from repowise.core.evidence.verdict import ACT

from . import text
from ._files import _action, _Files, _finish, _opportunity_call
from ._parts import MAX_FACTS, MAX_TESTS, _one_of, _risk, _step_command, _Unit, _verify
from .model import (
    FIX_EFFORTS,
    FixAction,
    FixConfidence,
    FixEffortEstimate,
    FixFact,
    FixGain,
    FixRankFact,
    FixSource,
    FixStep,
    FixTarget,
    FixTest,
    FixVerify,
)


def _perf_step_text(step: Mapping[str, Any], path: str) -> str:
    """A plan step's action, naming its function once: an action that already
    says the name is not followed by it again."""
    action = step.get("action") or ""
    name = text.scope_name(step.get("symbol"), path)
    name = text.subject(name, path) if name else None
    # A whole word that is not an attribute: ``get`` is not named by a quoted
    # ``session.get`` call, nor by ``getattr``.
    short = name.rsplit(".", 1)[-1] if name else ""
    if not name or re.search(rf"(?<![\w.]){re.escape(short)}(?!\w)", action):
        return action
    return f"{action} ({name})"


def _site_symbol(symbol: str | None) -> str | None:
    """The function a call site sits in; ``None`` for none, or a file's top
    level, which is no symbol to jump to."""
    short = text.short_symbol(symbol)
    if not short or short.rsplit(".", 1)[-1] == "__module__":
        return None
    return short


def _perf_unit(
    rows: list[Any], files: _Files, symbol_lines: Mapping[str, int] | None = None
) -> _Unit:
    cause = _PerfCause.read(rows, files, symbol_lines)
    lead, path = cause.lead, cause.path
    may_lead = cause.may_lead
    row = cause.details.get("measured_row") or {}
    share = float(row["share"]) if row.get("share") is not None else None
    window = _window_row(row)
    return _finish(
        kind="perf_fix",
        may_lead=may_lead,
        # A measured hotspot carries a profile row, and it may lead only when
        # its run leads and a rule fired on it (``opportunities._measured_hotspot``);
        # a database loop cause carries a statement row only with its N+1 step
        # (``opportunities._statement_led``).
        measured_share=None if window else share,
        window_share=share if window and may_lead else None,
        investigate=cause.investigate,
        source_id=f"{path}::{cause.symbol or path}",
        value=perf_value(lead, cause.facets),
        ready=perf_ready(lead, cause.plan),
        worth=perf_worth(cause.call_sites, files.churning(path)),
        confidence=perf_confidence(cause.facets),
        effort=cause.plan.get("effort_bucket") or "M",
        improves="performance",
        low=perf_low_priority(lead),
        rank_inputs=lambda: _perf_rank_facts(cause),
        fields=lambda: _perf_fields(cause),
    )


@dataclass(frozen=True, slots=True)
class _PerfCause:
    """One intervention's performance rows as its item reads them, led by
    the best ranked."""

    rows: list[Any]
    files: _Files
    symbol_lines: Mapping[str, int]
    lead: Any
    details: Mapping[str, Any]
    facets: Mapping[str, Any]
    plan: Mapping[str, Any]
    path: str
    symbol: str | None
    call_sites: int

    @classmethod
    def read(
        cls, rows: list[Any], files: _Files, symbol_lines: Mapping[str, int] | None
    ) -> _PerfCause:
        lead = min(
            rows, key=lambda r: (field(r, "rank_position") or 0, field(r, "opportunity_id"))
        )
        details = detail_map(lead)
        return cls(
            rows,
            files,
            symbol_lines or {},
            lead,
            details,
            details.get("facets") or {},
            details.get("plan") or {},
            field(lead, "file_path") or "",
            field(lead, "intervention_symbol"),
            int(field(lead, "affected_call_sites_total") or 0),
        )

    @property
    def plan_steps(self) -> list[Mapping[str, Any]]:
        return self.plan.get("steps") or []

    @property
    def may_lead(self) -> bool:
        return self.details.get("may_lead") is not False

    @property
    def investigate(self) -> bool:
        """A measured hotspot with no step to lead with (``perf.actionability.to_investigate``)."""
        return to_investigate(
            field(self.lead, "biomarker_type"),
            field(self.lead, "actionability_state"),
            self.details,
        )


def _window_row(row: Mapping[str, Any]) -> bool:
    """Whether a measured row is a production statement row (its numbers are
    the window's statements), not a profile's."""
    return row.get("statements") is not None


def _share_text(share: float, window: bool) -> str:
    """A share as a whole percent; a statement share too small to round to
    one (an N+1 is often cheap per window and still the step) says so."""
    return "under 1%" if window and share < 0.005 else f"{share:.0%}"


def _perf_rank_facts(cause: _PerfCause) -> list[FixRankFact]:
    lead = cause.lead
    row = cause.details.get("measured_row") or {}
    share = row.get("share")
    window = _window_row(row)
    label = "statement time share" if window else "measured self share with libraries"
    measured = [FixRankFact(label, _share_text(share, window))] if share is not None else []
    return [
        *measured,
        FixRankFact("runs in", field(lead, "execution_context") or "unknown"),
        FixRankFact("run by", execution_role(lead)),
        FixRankFact("call sites", str(cause.call_sites)),
        FixRankFact("loop size", text.loop_size(cause.facets.get("loop_magnitude"))),
        FixRankFact(
            "boundary", text.BOUNDARY_NOUN.get(field(lead, "boundary_kind") or "", "none")
        ),
    ]


def _perf_fields(cause: _PerfCause) -> dict[str, Any]:
    lead, path = cause.lead, cause.path
    name, symbol = _perf_name(cause)
    files_n = int(field(lead, "affected_files_total") or 1)
    what, gain_text = text.perf_cost(
        name,
        field(lead, "biomarker_type"),
        field(lead, "boundary_kind"),
        cause.facets.get("amplification"),
        cause.facets.get("loop_magnitude"),
    )
    row = cause.details.get("measured_row")
    verify, steps = _verify_and_steps(cause, row)
    strategy = field(lead, "fix_strategy") or ""
    fields = {
        "title": text.clip(_perf_title(cause, name)),
        "target": _perf_target(cause, symbol, steps),
        "why": f"{what}; {_perf_reach(cause, files_n)}.",
        "facts": _perf_facts(cause, files_n),
        "action": _investigate_action(cause, row, steps)
        if cause.investigate
        else _action(
            text.FIX_STRATEGY.get(strategy, text.humanize(strategy).capitalize()),
            steps,
            _all_mechanical(cause.plan_steps),
        ),
        "gain": FixGain("performance", None, gain_text),
        "effort": _perf_effort(cause.plan.get("effort_bucket")),
        "risk": _risk(files_n, None),
        "confidence": FixConfidence(
            perf_confidence(cause.facets),
            cause.details.get("fix_rationale")
            or f"{text.humanize(field(lead, 'actionability_state'))} plan",
        ),
        "verify": verify,
        "context": cause.files.context(path, symbol),
        "source": FixSource(field(lead, "opportunity_id")),
        "next_call": _opportunity_call(
            "The full opportunity: ordered steps, validation and other causes here",
            field(lead, "opportunity_id"),
        ),
    }
    if row:
        fields.update(
            _statement_fields(row)
            if _window_row(row)
            else _row_fields(row, cause.facets.get("measured"))
        )
    return fields


def _verify_and_steps(
    cause: _PerfCause, row: Mapping[str, Any] | None
) -> tuple[FixVerify, tuple[FixStep, ...]]:
    """The item's verify block and steps; a measured hotspot's from its row:
    its one verify command and tests, and its next step as the first step.
    A statement row's step names its site (``line``): the plan's step on that
    line moves first and says it, the rest keep their order; with no plan step
    there (past the evidence cap), the step goes first on its own line."""
    verify = _verify(cause.plan.get("validation"))
    if row:
        verify = _row_verify(row, verify)
    steps = _perf_steps(cause, verify.command)
    step = (row or {}).get("next_step")
    line = (step or {}).get("line")
    said = step["next"][:1].upper() + step["next"][1:] if step else ""
    at = next((i for i, s in enumerate(steps) if line is not None and s.line == line), None)
    if step and at is None and line is not None:
        # A plan with no step on the line (past the evidence cap, or none at all).
        steps = (FixStep(0, said, cause.path, line), *steps)
        return verify, tuple(replace(s, order=i) for i, s in enumerate(steps, 1))
    if step and steps:
        at = at or 0
        # The row's next step as is: the target already names the function.
        moved = (replace(steps[at], text=said), *steps[:at], *steps[at + 1 :])
        steps = tuple(replace(s, order=o.order) for s, o in zip(moved, steps, strict=True))
    return verify, steps


def _investigate_action(
    cause: _PerfCause, row: Mapping[str, Any] | None, steps: tuple[FixStep, ...]
) -> FixAction:
    """An ``investigate`` item's one step: what its run says the time is
    (the reason of the row's verdict, as the measured table prints it), else
    to profile it. No rule names a fix, so the plan's generic step is not
    offered as one."""
    verdict = (row or {}).get("verdict") or {}
    said = (verdict.get("kind") != ACT and verdict.get("reason")) or PROFILE_IT
    said = said[:1].upper() + said[1:]
    # Where the plan's first step points, and the command that checks it.
    at = steps[0] if steps else FixStep(1, said, cause.path)
    return _action(said, (FixStep(1, said, at.file_path, at.line, command=at.command),), False)


def _row_fields(row: Mapping[str, Any], workload: str | None) -> dict[str, Any]:
    """A measured hotspot's why, saving and facts, read off its stored
    ``evidence.action_row`` row (JSON form): the run's measurement, the next
    step's reason, and the callers that drove the time. The step itself is
    the plan's (``performance_fix._measured_step``)."""
    run = f'the "{workload}" run' if workload else "the run"
    share = row.get("share")
    cost = f"{share:.0%} of {run}" if share is not None else run
    step = row.get("next_step")
    why = f"{cost} is self time here, with the libraries it calls"
    facts = [FixFact("self time with libraries", cost)]
    database = _database_time(row.get("database"))
    if database:
        facts.append(FixFact("database time", database))
    drivers = row.get("caller_shares") or {}
    if drivers:
        facts.append(
            FixFact(
                "driven by",
                ", ".join(f"{text.short_symbol(c)} {s:.0%}" for c, s in list(drivers.items())[:2]),
            )
        )
    # The share is the gain's and a fact's; the why is what the time is.
    out: dict[str, Any] = {
        "why": _row_why(step["why"] if step else None, why, database),
        "facts": tuple(facts[:MAX_FACTS]),
    }
    if share is not None:
        out["gain"] = FixGain("performance", None, f"up to {cost}")
    return out


def _row_why(step_why: str | None, self_time: str, database: str | None) -> str:
    """The step's reason, else the self time with no rule naming the cost; the
    database time between, when the function's statements carry one."""
    said = [step_why or self_time]
    if database:
        said.append(f"its statements took {database}")
    if step_why is None:
        said.append("no rule names what it repeats")
    return "; ".join(said) + "."


def _database_time(database: Mapping[str, Any] | None) -> str | None:
    """``67% of the "db" window's statement time``: what the statements the
    join put on a measured hotspot took in the newest production window
    naming it (``evidence.measured_fold.database_time``). A fact beside the
    self share: the gain and the order stay the profile's, since a share of
    statement time is no share of the run."""
    if not database or database.get("share") is None:
        return None
    return (
        f'{_share_text(database["share"], True)} of the "{database["workload_name"]}" '
        "window's statement time"
    )


def _statement_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    """A statement-confirmed cause's why, saving and facts, read off the
    production statement row it carries: the step's reason (its statement,
    line, calls and mean time) and the function's share of the window's
    statement time. Its verify is the row's: the next window."""
    share = row.get("share")
    out: dict[str, Any] = {"why": f"{row['next_step']['why']}.", "facts": ()}
    if share is not None:
        cost = f"{_share_text(share, True)} of the window's statement time"
        out["facts"] = (FixFact("statement time", cost),)
        out["gain"] = FixGain("performance", None, cost if share < 0.005 else f"up to {cost}")
    return out


def _row_verify(row: Mapping[str, Any], stored: FixVerify) -> FixVerify:
    """The row's one verify command and its tests (the per-test map's tests
    that ran the function, else the nearest by call graph); the stored plan's
    where the row has none."""
    tests = row.get("tests")
    command = row.get("verify") or stored.command
    if tests is None:
        return FixVerify(
            stored.tests,
            stored.tests_total,
            command,
            stored.basis,
            stored.prerequisite,
            stored.measure,
            stored.command_tests,
            stored.command_widened,
        )
    ran = row.get("tests_basis") == PER_TEST_MAP
    reason = "ran it in the per-test map" if ran else "nearest by call graph"
    return FixVerify(
        tuple(FixTest(str(t), reason) for t in tests[:MAX_TESTS]),
        len(tests),
        command,
        ("measured" if ran else "inferred") if tests else "unknown",
        None if tests else stored.prerequisite,
        stored.measure,
    )


def _perf_name(cause: _PerfCause) -> tuple[str, str | None]:
    """What the item calls the function, and the symbol its target names:
    ``None`` at module scope or when no symbol is stored."""
    if cause.symbol and is_import_row(cause.symbol):  # a measured import: the file's top level
        return f"the import of {text.basename(cause.path)}", None
    if cause.symbol and (line := template_row_line(cause.symbol)) is not None:
        return f"line {line} of {text.basename(cause.path)}", None  # a measured template line
    # A cause with no intervention symbol is named by the function its plan edits.
    first = cause.plan_steps[0] if cause.plan_steps else {}
    stored = text.scope_name(cause.symbol, cause.path) or text.scope_name(
        first.get("symbol"), cause.path
    )
    # The target keeps the stored name; the copy says an unnamed one by its place.
    name = text.subject(stored, cause.path) if stored else text.basename(cause.path)
    module = name.startswith("module scope of ")
    return name, stored if (cause.symbol or first.get("symbol")) and not module else None


def _all_mechanical(plan_steps: list[Mapping[str, Any]]) -> bool:
    return bool(plan_steps) and all(s.get("applicability") == "mechanical" for s in plan_steps)


def _perf_title(cause: _PerfCause, name: str) -> str:
    shaped = text.PERF_SHAPE.get(field(cause.lead, "biomarker_type") or "")
    if shaped:
        return shaped[0].format(name=name)
    noun = text.BOUNDARY_NOUN.get(field(cause.lead, "boundary_kind") or "")
    if noun and cause.call_sites > 1:
        module = name.startswith("module scope of ")
        return f"Batch the {noun} calls loops make {'in' if module else 'through'} {name}"
    if noun:
        return f"Move the {noun} call in {name} out of its loop"
    return f"Fix the repeated work in {name}"


def _perf_target(cause: _PerfCause, symbol: str | None, steps: tuple[FixStep, ...]) -> FixTarget:
    """The loop around the first call site the plan names, else the call
    itself; with no call site, the function."""
    site = next((s for s in cause.plan_steps if s.get("line")), None)
    if site:
        return FixTarget(
            site.get("file_path") or cause.path,
            _site_symbol(site.get("symbol")),
            site.get("loop_line") or site.get("line"),
        )
    return FixTarget(cause.path, symbol, steps[0].line if steps else None)


def _perf_reach(cause: _PerfCause, files_n: int) -> str:
    reach = []
    if cause.call_sites > 1:
        reach.append(f"{cause.call_sites} call sites in {text.plural(files_n, 'file')} reach it")
    if cause.facets.get("exposure") == "entry_reachable":
        reach.append("an entry point reaches it")
    if cause.facets.get("loop_magnitude") == "grows_with_data":
        reach.append("the loop grows with the data")
    return ", ".join(reach) or "the loop size is unknown"


def _perf_facts(cause: _PerfCause, files_n: int) -> tuple[FixFact, ...]:
    exposure, loop_magnitude = cause.facets.get("exposure"), cause.facets.get("loop_magnitude")
    facts = [
        FixFact("call sites", str(cause.call_sites)),
        FixFact("files", str(files_n)),
        FixFact(
            "reachable from an entry point",
            text.REACH_ANSWER.get(exposure or "", "unknown"),
            "inferred" if exposure in ("entry_reachable", "not_entry_reachable") else "unknown",
        ),
        FixFact(
            "loop size",
            text.loop_size(loop_magnitude),
            "inferred" if loop_magnitude in ("grows_with_data", "bounded") else "unknown",
        ),
    ]
    sinks = sorted({field(r, "terminal_sink") for r in cause.rows if field(r, "terminal_sink")})
    if len(sinks) > 1:
        facts.append(FixFact("sinks this fix covers", str(len(sinks))))
    return tuple(facts[:MAX_FACTS])


def _perf_steps(cause: _PerfCause, item_command: str | None) -> tuple[FixStep, ...]:
    path, lines = cause.path, cause.symbol_lines
    return tuple(
        FixStep(
            int(s.get("order") or i + 1),
            _perf_step_text(s, path),
            s.get("file_path") or path,
            s.get("line") or lines.get(s.get("symbol") or ""),
            s.get("applicability") == "mechanical",
            command=_step_command(s.get("verify"), item_command),
        )
        for i, s in enumerate(cause.plan_steps)
    )


def _perf_effort(effort: str | None) -> FixEffortEstimate:
    return FixEffortEstimate(
        _one_of(effort, FIX_EFFORTS, "M"),
        "sized by the stored plan" if effort else "not sized; the plan has no estimate",
    )
