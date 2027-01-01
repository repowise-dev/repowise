"""``tools/list`` wording for a server with no checkout of the repository.

A host that serves the tools from a stored index cannot read live files, so
the default descriptions overpromise there: ``lines`` read from live files
and ``complete``, a line-verified skeleton, verified source, a live line
range, uncommitted work. Such a host also resends the list every turn under a
byte budget, so the most-served tools get a whole lean description
(:data:`NO_CHECKOUT_DESCRIPTIONS`): the promises it cannot keep are gone, and
it keeps every argument and the words that steer a call, without the prose
the default docstring spends on response fields. A test holds every schema
argument named in it, so a new argument cannot go undocumented here.
Property descriptions are reworded phrase by phrase
(:data:`NO_CHECKOUT_WORDING`); a test fails when a phrase no longer matches.
Arguments with no use without a checkout are left out
(:data:`NO_CHECKOUT_DROPPED`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

#: Tool name -> the whole description it lists with no checkout.
NO_CHECKOUT_DESCRIPTIONS: dict[str, str] = {
    "get_answer": (
        "One cited answer to one how/where/why question. High confidence may be used "
        "directly; medium and low lead with evidence to verify. `candidate_files` ranks "
        "files worth opening beyond the citations."
    ),
    "get_change_risk": (
        "Review an indexed commit or `base..head` range. Leads with `directive` (verdict "
        "in `status`) and `health_delta` (what it newly made worse); `risk_percentile` and "
        "`diff_shape` measure size, not danger.\n"
        "Args:\n"
        "revspec: an indexed commit or `base..head`.\n"
        "per_commit: one row per commit of a range (up to 30).\n"
        "include: findings (changed symbols)|diagnostics|scales|tests (why each runs).\n"
        "finding_id: expand one `health_delta` finding.\n"
        "extensions: file suffixes to count.\n"
        "exclude_patterns: gitignore-style paths to omit.\n"
        "include_paths: gitignore-style paths to keep (a list or one comma-separated string).\n"
        "baseline: commits sampled for the percentile; 0 disables it.\n"
        "repo: usually omitted."
    ),
    "get_context": (
        "Triage card for files, modules or symbols: summary, signatures with lines, "
        "hotspot, fix_history, decision titles; risk cue: get_risk if listed. Batch "
        "targets in one call. Whole file: Read it in your checkout, not get_symbol per signature. "
        'Rename: grep your checkout. include=["files"] on a directory lists files '
        "lacking tests."
    ),
    "get_dead_code": (
        "Unused exports, unreachable files, zombie packages, tiered by confidence; for a "
        "cleanup sweep, not a targeted fix. Production code only. Unbound call sites are "
        "not counted; summary.call_resolution_basis names languages with 10%+ guessed "
        "call edges.\n"
        "Args:\n"
        "kind: unreachable_file|unused_export|unused_internal|unused_method|zombie_package.\n"
        "min_confidence: 0-1 or a tier (high is not \"safe to delete\").\n"
        "tier: high|medium|low.\n"
        "safe_only: safe to delete only.\n"
        "limit: per tier (max 25).\n"
        "directory, owner: path prefix, primary owner.\n"
        "group_by: directory|owner.\n"
        "include_internals: private (withheld).\n"
        "include_zombie_packages, no_unreachable, no_unused_exports, include_unverified: "
        "toggle kinds.\n"
        "finding_id: one finding, any status.\n"
        "repo: usually omitted."
    ),
    "get_health": (
        "Code-health scores and findings from stored analysis. No targets: a dashboard "
        "led by `fix_first`. Never recomputes; a re-index does.\n"
        "Args:\n"
        "targets: file paths or `module:<name>`.\n"
        "include: biomarkers|refactoring|trend|coverage|accuracy|signals|churn_complexity|"
        "doc_drift|semantics|recipe|what_if|errors (production error groups; +suspects: "
        "changes to read), or a dimension (performance adds measured costs).\n"
        "only: keys to keep; biomarkers/accuracy/refactoring alias their block, "
        "performance/defect/maintainability do not.\n"
        "limit: rows per ranked list (default 20, 0: none).\n"
        "cursor: offset.\n"
        "fix_id/finding_id/plan_id/opportunity_id: open one item.\n"
        "refactoring_*/performance_*: queue filters.\n"
        "scope: production drops non-production code.\n"
        "counts: code_shape drops the git half of the score.\n"
        "repo: usually omitted."
    ),
    "get_overview": (
        "Orientation for an unfamiliar repo: packages, entry points, riskiest files, top "
        "actions. Once per session; then get_context or get_answer. Compact; `more` names "
        "other blocks.\n"
        "Args:\n"
        'repo: alias, path or ID; "all" for cross-repo links.\n'
        "include: content (full essay)|outline|tour|decisions|graph|ownership|components|changes|tools|"
        "actions|scope."
    ),
    "get_risk": (
        "What history says about touching these files: bug fixes, churn, owners, "
        "co-change, graph reach. `dependents`, `co_change_partners` and `directive.reach` "
        "are a floor and correlation, not proof of breakage. With `changed_files` (PR "
        "mode) read `directive` first. Commit or range: get_change_risk if listed.\n"
        "Args:\n"
        "targets: file paths; defaults to changed_files.\n"
        "changed_files: the PR's files.\n"
        "include: graph|owners; with changed_files: tests|blast.\n"
        'since: "YYYY-MM-DD" or "90d": co_change_partners window (default all history, '
        "recency-weighted).\n"
        "repo: usually omitted."
    ),
    "get_symbol": (
        "Follow-up read of one symbol by an id another response gave you; not an entry "
        "point: get_answer ships `symbol_bodies`, and for a whole file Read your checkout, "
        "never symbol by symbol. From "
        "the index, unverified; pass a truncated result's `continuation` back as symbol_id."
    ),
    "get_why": (
        "Why code is shaped this way: decision records and evidence commits. Call before "
        "a refactor or pattern divergence. A path gets the rules in force first. Only "
        "`answer_basis: decision` is a ruling; `authority: accepted` means it was signed."
    ),
    "search_codebase": (
        "Find code by concept, symbol or path, or resolve an identifier to a symbol_id; "
        "for a how/where/why question call get_answer. Identifier, literal, `a|b|c` or "
        "regex queries return `lines` (path, line, kind, text; `in` names the enclosing "
        "symbol until it changes) from the index, never every match: grep your checkout before editing "
        "each use. `candidates` lists files to Read, best first."
    ),
}

#: Tool name -> (property, old, new): a phrase in an input property's description.
NO_CHECKOUT_WORDING: dict[str, tuple[tuple[str, str, str], ...]] = {
    "get_answer": (
        (
            "question",
            "One specific question naming the behaviour, input or error; split a multi-part task.",
            "One question about one subject; split a multi-part task.",
        ),
    ),
    "get_context": (
        (
            "targets",
            'Paths, "path::Symbol", "component:<name>", "change:<pr-123 or sha>", '
            '"package:<name>".',
            "Paths, path::Symbol, component:<name>, change:<pr-123 or sha>, package:<name>.",
        ),
    ),
    "get_symbol": (
        (
            "depth",
            "1 is this symbol alone; 2-3 also return the bodies it calls, transitively, in "
            "`callee_bodies`.",
            "2-3 add the bodies it calls, transitively, in `callee_bodies`.",
        ),
        (
            "symbol_id",
            '"path/to/file.py::Name", "path/to/file.py:140-180" for a live range, or an '
            "omission ref.",
            '"path/to/file.py::Name" or an omission ref.',
        ),
    ),
}


#: Tool name -> arguments it does not list with no checkout. ``rename_to`` edits
#: live lines; the lean get_context wording sends a rename to the agent's checkout.
#: CEILING: get_answer's ``identifiers`` and search_codebase's ``scope`` stay
#: unlisted until the hosted port serves them, so the per-turn list keeps its byte
#: budget; drop them from here then.
NO_CHECKOUT_DROPPED: dict[str, tuple[str, ...]] = {
    "get_context": ("rename_to",),
    "get_answer": ("identifiers",),
    "search_codebase": ("scope",),
}


def phrase_pattern(old: str) -> re.Pattern[str]:
    """*old* matched across any run of whitespace."""
    return re.compile(r"\s+".join(map(re.escape, old.split())))


def without_checkout(definition: dict[str, Any]) -> dict[str, Any]:
    """*definition* (a dumped ``tools/list`` entry) worded for no checkout, in place."""
    name = definition["name"]
    if name in NO_CHECKOUT_DESCRIPTIONS:
        definition["description"] = NO_CHECKOUT_DESCRIPTIONS[name]
    properties = definition.get("inputSchema", {}).get("properties", {})
    for where, old, new in NO_CHECKOUT_WORDING.get(name, ()):
        holder = properties.get(where)
        if holder and holder.get("description"):
            text = holder["description"]
            holder["description"] = phrase_pattern(old).sub(lambda _m, new=new: new, text)
    if name in NO_CHECKOUT_DROPPED:
        without_arguments(definition, NO_CHECKOUT_DROPPED[name])
    return definition


_ARG_NAMES = re.compile(r"[\w*]+(?:(?:, |/)[\w*]+)*")
_ARG_SEPARATOR = re.compile(r", |/")


def without_arguments(definition: dict[str, Any], names: Iterable[str]) -> dict[str, Any]:
    """*definition* without the input properties *names*, in place.

    For a host that does not serve some arguments. An ``Args:`` line names its
    arguments before ``": "`` (``a, b:`` or ``a/b:``); a dropped name leaves
    the line, the line leaves when it names none left, and the ``Args:``
    heading leaves with its last line. A ``prefix_*`` name stays while a
    property with that prefix does. Built for the one-line ``Args:`` entries
    of :data:`NO_CHECKOUT_DESCRIPTIONS`.
    """
    schema = definition.get("inputSchema", {})
    properties = schema.get("properties", {})
    known = set(properties)
    for name in names:
        properties.pop(name, None)
    if schema.get("required"):
        schema["required"] = [n for n in schema["required"] if n in properties]

    head, heading, args = definition.get("description", "").partition("\nArgs:\n")
    if heading:
        lines = [kept for line in args.split("\n") if (kept := _args_line(line, known, properties))]
        definition["description"] = head + (heading + "\n".join(lines) if lines else "")
    return definition


def _matches(name: str, properties: Iterable[str]) -> bool:
    if name.endswith("*"):
        return any(p.startswith(name[:-1]) for p in properties)
    return name in properties


def _args_line(line: str, known: set[str], properties: dict[str, Any]) -> str:
    """*line* naming only the arguments left in *properties*; empty when none is.

    A line whose names are not all arguments (*known*) is prose and stays.
    """
    listed, colon, rest = line.partition(": ")
    if not colon or not _ARG_NAMES.fullmatch(listed):
        return line
    listed_names = _ARG_SEPARATOR.split(listed)
    if not all(_matches(name, known) for name in listed_names):
        return line
    joiner = "/" if "/" in listed and ", " not in listed else ", "
    left = [name for name in listed_names if _matches(name, properties)]
    return f"{joiner.join(left)}: {rest}" if left else ""
