"""Serving stored dead-code findings: filter, tier, roll up, serialize.

The single-repo and workspace answers share every step here, so a finding
reads the same whichever path served it. Rows in (ORM rows, dataclasses or
mappings, read through :func:`field`), plain dicts out; no session.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any, Protocol

from repowise.core.analysis.dead_code.constants import (
    _DEAD_CODE_EXEMPT_LANGUAGES,
    _EXEMPT_LANGUAGE_UNITS,
    _RUN_NOT_IMPORTED_LANGUAGES,
    _UNJUDGED_INTERNAL_LANGUAGES,
)
from repowise.core.analysis.dead_code.deletion_gate import is_safe
from repowise.core.analysis.dead_code.ran_veto import stored_ran_line
from repowise.core.analysis.dead_code.risk_factors import (
    LIST_FLOOR,
    RISK_CAP_CONFIDENCE,
    SAFE_CONFIDENCE_THRESHOLD,
    path_risk_factors,
)
from repowise.core.analysis.dead_code.symbol_rules import _SFC_LANGUAGES, _non_importable_kinds
from repowise.core.analysis.finding_registry import (
    excluded_types,
    is_served,
    language_label,
    split_gated,
    verification_label,
    withheld_summary,
)
from repowise.core.analysis.health.rows import field
from repowise.core.code_origin import origins_of, path_origin
from repowise.core.ingestion.language_configs import LANGUAGE_CONFIGS
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.references import path_identity, stable_entity_id

# The bands findings are tiered by, in one place: the tier descriptions quote
# them and ``min_confidence="high"`` resolves to them, so the vocabulary the
# response is organised by and the one it accepts cannot drift apart (#1496).
# The engine's own thresholds, so the MCP tool, the web and the CLI
# (``DEAD_CODE_CONFIDENCE`` in packages/types/src/dead-code.ts) put a finding in
# the same tier.
TIER_FLOORS: dict[str, float] = {
    "high": SAFE_CONFIDENCE_THRESHOLD,
    "medium": LIST_FLOOR,
    "low": 0.0,
}

TIER_DESCRIPTIONS: dict[str, str] = {
    "high": (
        f"High confidence (>={SAFE_CONFIDENCE_THRESHOLD}): No references found in the codebase. "
        "Delete only what is marked safe to delete; the rest is for review."
    ),
    "medium": (
        f"Medium confidence ({LIST_FLOOR}-{SAFE_CONFIDENCE_THRESHOLD}): Likely unused "
        "but may have indirect references. For review."
    ),
    "low": (
        f"Low confidence (<{LIST_FLOOR}): It may still be used. For review."
    ),
}

SUMMARY_SCOPE = (
    "total_findings, by_kind, deletable_lines, safe_to_delete_count: open production "
    f"findings from {LIST_FLOOR} up; filtered_findings, tiers: after the filters"
)

#: The ``min_confidence`` that lists every stored finding.
EVERYTHING_STORED = RISK_CAP_CONFIDENCE


def passes_floor(f: Any, min_confidence: float) -> bool:
    """Whether a request for *min_confidence* shows this finding. At
    :data:`EVERYTHING_STORED` or under it the request is for all that is stored,
    a row a cut has lowered since included."""
    return min_confidence <= EVERYTHING_STORED or (field(f, "confidence") or 0.0) >= min_confidence


def split_listed(served: Iterable[Any]) -> tuple[list, list]:
    """``(listed, less certain)``: the default list, and the stored rest it only counts.

    The one split behind every list, rollup and count. Pass
    :func:`serve_findings` rows, so a finding a cross-repo or runtime cut
    lowered counts under what it is shown with. A dead file counts once
    (:func:`fold_dead_files`).
    """
    served = list(served)
    listed = [f for f in served if _is_listed(f)]
    # Over all of them, so a doubtful symbol of a listed dead file is in neither.
    rest = [f for f in fold_dead_files(served) if not _is_listed(f)]
    return fold_dead_files(listed), rest


def kind_counts(served: Iterable[Any]) -> dict[str, int]:
    """How many findings the list of each kind holds: filtered first, so a dead
    file's symbols count under their own kind, though not in the default list."""
    return dict(Counter(field(f, "kind") for f in served if _is_listed(f)))


def _is_listed(f: Any) -> bool:
    return (field(f, "confidence") or 0.0) >= LIST_FLOOR


def finding_order(f: Any) -> tuple:
    """The sort key every list uses: confidence, then lines, then place."""
    return (
        -(field(f, "confidence") or 0.0),
        -(field(f, "lines") or 0),
        field(f, "file_path"),
        field(f, "start_line", None) or 0,
        field(f, "symbol_name", None) or "",
    )


#: The kinds an unreachable file's own row covers.
SYMBOL_KINDS = frozenset({"unused_export", "unused_internal", "unused_method"})

#: Symbols a dead file's row names before it counts the rest.
_FOLDED_NAMES_SHOWN = 5


def fold_dead_files(findings: Iterable[Any]) -> list:
    """*findings* with the unused symbols of an unreachable file folded into its row.

    One dead file is one thing to look at, so its row names the symbols in its
    reason and they are not listed or counted again. Run it on the rows a read
    kept: with the file's row filtered out (by kind, or by confidence) its
    symbols stay. Two kinds of symbol are never folded: one that is safe to
    delete, as the file is not, and one on the default list whose file is not.
    The store keeps every row, and none is changed here.
    """
    findings = list(findings)
    files = {field(f, "file_path"): f for f in findings if field(f, "kind") == "unreachable_file"}
    if not files:
        return findings
    inside: dict[str, set[str]] = {}
    kept = []
    for f in findings:
        holder = files.get(field(f, "file_path"))
        if holder is not None and _is_covered_by(f, holder):
            # Its own file uses an export-only one, so the row does not call it unused.
            name = "" if field(f, "export_only", False) else field(f, "symbol_name", None) or ""
            inside.setdefault(field(f, "file_path"), set()).add(name)
        else:
            kept.append(f)
    return [
        _naming(f, sorted(n for n in inside[field(f, "file_path")] if n))
        if f is files.get(field(f, "file_path")) and field(f, "file_path") in inside
        else f
        for f in kept
    ]


def _is_covered_by(f: Any, dead_file: Any) -> bool:
    if field(f, "kind") not in SYMBOL_KINDS or is_safe(f):
        return False
    return _is_listed(dead_file) or not _is_listed(f)


def _naming(dead_file: Any, names: list[str]) -> Any:
    """*dead_file* as served, its reason naming the unused symbols folded into it."""
    reason = field(dead_file, "reason", None)
    if not names or not reason:
        return dead_file
    more = len(names) - _FOLDED_NAMES_SHOWN
    shown = ", ".join(names[:_FOLDED_NAMES_SHOWN]) + (f" and {more} more" if more > 0 else "")
    return ServedFinding.with_reason(dead_file, f"{reason.rstrip('.')}. Unused in it: {shown}")


def need_a_look_text(count: int, how: str) -> str | None:
    """``"12 less certain, for review: <how>"``, *how* being the surface's way to list
    them; ``None`` when there are none."""
    if not count:
        return None
    return f"{count} less certain, for review: {how}"


#: How a person lists what the default list leaves out.
NEED_A_LOOK_COMMAND = f"repowise dead-code --min-confidence {EVERYTHING_STORED}"


def excluded_kinds(
    *,
    no_unreachable: bool,
    no_unused_exports: bool,
    include_internals: bool,
    include_zombie_packages: bool,
) -> set[str]:
    """Derive the set of finding kinds to exclude from the scope flags."""
    excluded: set[str] = set()
    if no_unreachable:
        excluded.add("unreachable_file")
    if no_unused_exports:
        excluded.add("unused_export")
    if not include_internals:
        excluded.add("unused_internal")
    if not include_zombie_packages:
        excluded.add("zombie_package")
    return excluded


# These literals must match get_dead_code()'s default parameters;
# test_get_dead_code_summary_says_what_it_counts catches drift between them.
DEFAULT_EXCLUDED_KINDS = excluded_kinds(
    no_unreachable=False,
    no_unused_exports=False,
    include_internals=False,
    include_zombie_packages=True,
)


@dataclass
class FindingFilters:
    """Filter parameters shared by the single-repo and workspace paths."""

    kind: str | None
    safe_only: bool
    min_confidence: float
    directory: str | None
    owner: str | None
    excluded_kinds: set[str] = dataclass_field(default_factory=set)
    # Kinds the finding-type registry keeps off this surface. Applied before
    # anything is counted, so no total describes a finding the caller cannot see.
    withheld_kinds: frozenset[str] = frozenset()
    # Shows the findings a language gate holds back (``LANGUAGE_GATES``).
    include_unverified: bool = False
    # False lists the symbols of a dead file as rows of their own, for a list of
    # answered findings: each was answered by itself.
    fold: bool = True

    def split_gated(self, findings: list) -> tuple[list, dict[str, dict]]:
        """``(shown rows, {gated language: count/reason})``."""
        return split_gated(
            "dead_code",
            findings,
            kind="kind",
            get=field,
            include_unverified=self.include_unverified,
        )

    def split_withheld(self, findings: list) -> tuple[list, dict[str, dict]]:
        """``(shown rows, {withheld kind: count/status/reason})``."""
        counts: dict[str, int] = {}
        for f in findings:
            kind = field(f, "kind")
            counts[kind] = counts.get(kind, 0) + 1
        shown = [f for f in findings if field(f, "kind") not in self.withheld_kinds]
        return shown, withheld_summary(counts, self.withheld_kinds)

    def applied(self) -> dict[str, Any]:
        """The filters that differ from the defaults, as the summary echoes them."""
        applied: dict[str, Any] = {}
        if self.kind:
            applied["kind"] = self.kind
        elif self.excluded_kinds != DEFAULT_EXCLUDED_KINDS:
            applied["excluded_kinds"] = sorted(self.excluded_kinds)
        if self.safe_only:
            applied["safe_only"] = True
        if self.min_confidence != LIST_FLOOR:
            applied["min_confidence"] = self.min_confidence
        if self.directory:
            applied["directory"] = self.directory
        if self.owner:
            applied["owner"] = self.owner
        return applied

    def summarize(self, summary: dict[str, Any]) -> None:
        """Say which counts the filters touched, so empty tiers beside a
        non-zero ``total_findings`` do not read as a contradiction."""
        summary["scope"] = SUMMARY_SCOPE
        if sum(summary.get("by_kind", {}).values()) > summary.get("total_findings", 0):
            summary["scope"] += "; by_kind also counts the symbols a dead file's row names"
        applied = self.applied()
        if applied:
            summary["filters"] = applied


def _predicates(filters: FindingFilters) -> list[Callable[[Any], bool]]:
    checks: list[Callable[[Any], bool]] = []
    if filters.kind:
        checks.append(lambda f: field(f, "kind") == filters.kind)
    elif filters.excluded_kinds:
        checks.append(lambda f: field(f, "kind") not in filters.excluded_kinds)
    if filters.safe_only:
        checks.append(is_safe)
    if filters.min_confidence > 0:
        checks.append(lambda f: passes_floor(f, filters.min_confidence))
    if filters.directory:
        prefix = filters.directory.rstrip("/") + "/"
        checks.append(lambda f: field(f, "file_path").startswith(prefix))
    if filters.owner:
        owner = filters.owner.lower()
        checks.append(lambda f: (field(f, "primary_owner") or "").lower() == owner)
    return checks


def apply_filters(findings: list, filters: FindingFilters) -> list:
    """Keep the findings that pass the kind/safety/confidence/directory/owner
    filters, a dead file as one row (:func:`fold_dead_files`)."""
    checks = _predicates(filters)
    kept = [f for f in findings if all(check(f) for check in checks)]
    return fold_dead_files(kept) if filters.fold else kept


def summary_counts(served: list) -> dict[str, Any]:
    """Counts over the default list, and ``need_a_look`` for the rest
    (:func:`split_listed`); merge per-repo parts with
    :func:`merge_summary_counts` so no caller holds every repo's rows at once.
    Pass :func:`serve_findings` rows so safe counts agree with the tiers.
    """
    served = list(served)
    listed, rest = split_listed(served)
    safe = [f for f in listed if is_safe(f)]
    return {
        "total_findings": len(listed),
        "need_a_look": len(rest),
        "deletable_lines": sum(field(f, "lines") or 0 for f in safe),
        "safe_to_delete_count": len(safe),
        "by_kind": kind_counts(served),
    }


def merge_summary_counts(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum :func:`summary_counts` parts; ``by_kind`` keeps first-seen order."""
    merged = summary_counts([])
    for part in parts:
        for key in ("total_findings", "need_a_look", "deletable_lines", "safe_to_delete_count"):
            merged[key] += part[key]
        for kind, count in part["by_kind"].items():
            merged["by_kind"][kind] = merged["by_kind"].get(kind, 0) + count
    return merged


def left_out(summary: Mapping[str, Any]) -> int:
    """``need_a_look`` of a :func:`build_summary` block, 0 when the call already
    asked for everything stored: there is no more to point at."""
    floor = (summary.get("filters") or {}).get("min_confidence", LIST_FLOOR)
    return 0 if floor <= EVERYTHING_STORED else summary.get("need_a_look", 0)


def safe_only_note(total: int, safe: int) -> str | None:
    """Why a safe-only view is empty when findings exist but none is
    safe to delete; None otherwise. The MCP summary and the CLI share it."""
    if safe or not total:
        return None
    return (
        f"{total} finding(s), none safe to delete: all are for review. "
        "Read them without the safe-only filter."
    )


#: Symbol kinds no pass judges at any visibility, by the word the coverage line
#: uses: the export pass skips what :func:`_non_importable_kinds` names (reached
#: through a container), and the internal pass judges private symbols only and
#: skips the same kinds.
_MEMBER_GROUPS: tuple[tuple[str, frozenset[str]], ...] = (
    ("methods", frozenset({"method"})),
    ("fields", frozenset({"field", "property"})),
    ("constants", frozenset({"constant", "variable"})),
    ("interfaces", frozenset({"interface"})),
)

#: Languages whose parser reads ``type X = ...``, an alias no pass judges. Pascal
#: tells one from its other type declarations in code, not in the node table.
_TYPE_ALIAS_LANGUAGES: frozenset[str] = frozenset(
    lang for lang, cfg in LANGUAGE_CONFIGS.items() if "type_alias" in cfg.symbol_node_types.values()
) | {"pascal"}

#: What the export pass skips in one language because a loader stands for a use
#: of the whole file. Rust stores ``mod x;`` as an import of every name in it.
_UNJUDGED_FILES: dict[str, str] = {"rust": "items in files declared with `mod`"}

#: What the coverage line says of a language whose methods the method pass judges.
_JUDGED_METHODS: dict[str, str] = {"csharp": "C# methods (private ones too, no Unity code)"}

#: The languages a coverage line names: code that is imported, not run (a shell
#: script is entered by whatever runs it) nor entered by a runtime the graph
#: cannot see; ``external:`` package nodes carry no code language at all.
_IMPORTED_CODE_LANGUAGES: frozenset[str] = (
    REGISTRY.code_languages()
    - _DEAD_CODE_EXEMPT_LANGUAGES
    - _RUN_NOT_IMPORTED_LANGUAGES
    # A single-file component's exports are its props, so the export pass
    # judges almost none of them; Razor pages are never flagged at all. The
    # line makes no claim about these.
    - _SFC_LANGUAGES
    - {"razor"}
)

#: Code languages no graph pass judges (the spec's ``dead_code_exempt``): their
#: files, exports and private symbols are never findings, so a zero there is
#: no clean bill. Every coverage statement reads this set.
NOT_JUDGED_LANGUAGES: frozenset[str] = _DEAD_CODE_EXEMPT_LANGUAGES & REGISTRY.code_languages()

#: Languages a coverage line names before it counts the rest.
_COVERAGE_LANGUAGES_SHOWN = 4


def judged_split(languages: Mapping[str, int]) -> tuple[list[str], dict[str, int]]:
    """``(judged languages, {not-judged language: files})`` of a repository's
    production *languages* (``{language: files}``, most files first, as
    :func:`~repowise.core.persistence.crud.analysis.dead_code.production_languages`
    returns them). Languages neither list names (data, shell, single-file
    components) get no claim either way."""
    judged = [lang for lang in languages if lang in _IMPORTED_CODE_LANGUAGES]
    not_judged = {lang: n for lang, n in languages.items() if lang in NOT_JUDGED_LANGUAGES}
    return judged, not_judged


def not_judged_text(not_judged: Mapping[str, int], *, units: bool = True) -> str | None:
    """``"COBOL (118 files)"`` for each not-judged language, with the unit a
    source-text pass still judges there unless *units* is false; ``None`` when
    there is none."""
    if not not_judged:
        return None
    parts = []
    for lang, files in not_judged.items():
        part = f"{language_label(lang)} ({files} file{'' if files == 1 else 's'}"
        if units and (unit := _EXEMPT_LANGUAGE_UNITS.get(lang)):
            part += f", apart from unreachable {unit[0]} at confidence {unit[1]:g}"
            if unit[1] < RISK_CAP_CONFIDENCE:
                part += ", below what the index stores"
        parts.append(part + ")")
    return ", ".join(parts)


def _private_clause(judged: list[str], listed: bool, opt_in: str | None) -> str:
    """What the coverage line says of the private symbols the kind skip leaves."""
    never = ", ".join(language_label(lang) for lang in judged if lang in _UNJUDGED_INTERNAL_LANGUAGES)
    if listed:
        return f"other private {never} symbols" if never else ""
    if not opt_in:
        return "other private symbols are withheld"
    return f"other private symbols unless {opt_in}" + (f" (never {never})" if never else "")


def _unjudged_members(judged: list[str], methods: Mapping[str, str]) -> list[str]:
    """What no pass judges, each with its languages when only some skip it."""
    groups = []
    for word, kinds in _MEMBER_GROUPS:
        methods_pass = methods if word == "methods" else ()
        langs = [
            lang
            for lang in judged
            if kinds & _non_importable_kinds(lang) and lang not in methods_pass
        ]
        groups += _group(word, langs, judged)
    groups += _group("type aliases", [x for x in judged if x in _TYPE_ALIAS_LANGUAGES], judged)
    for lang, what in _UNJUDGED_FILES.items():
        groups += _group(what, [x for x in judged if x == lang], judged)
    # The export pass skips a file the graph reads as an entry point.
    return [*groups, "exports of entry-point files"]


def _group(word: str, langs: list[str], judged: list[str]) -> list[str]:
    """*word*, with its *langs* when they are only some of the *judged* ones; nothing for none."""
    if not langs:
        return []
    labels = ", ".join(language_label(lang) for lang in langs)
    return [word if len(langs) == len(judged) else f"{word} ({labels})"]


def _judged_sentence(
    judged: list[str],
    private_listed: bool,
    private_opt_in: str | None,
    methods: Mapping[str, str],
) -> str:
    named = ", ".join(language_label(lang) for lang in judged[:_COVERAGE_LANGUAGES_SHOWN])
    if (extra := len(judged) - _COVERAGE_LANGUAGES_SHOWN) > 0:
        named += f" and {extra} more"
    groups = _unjudged_members(judged, methods)
    members = ", ".join(groups[:-1]) + " and " + groups[-1]
    private = _private_clause(judged, private_listed, private_opt_in)
    judged_methods = "".join(f", {methods[lang]}" for lang in judged if lang in methods)
    return (
        f"Judged for {named}: unreachable files, unused exports, zombie packages{judged_methods}. "
        f"Not judged: {members}" + (f"; {private}." if private else ".")
    )


def coverage_line(
    languages: Mapping[str, int],
    *,
    private_listed: bool,
    private_opt_in: str | None,
    java_methods: bool = False,
) -> str | None:
    """Which kinds were judged for the repo's *languages* (``{language:
    production files}``, most files first) and what no pass judges, so a short
    or empty list never reads as a clean bill for code the analysis never
    looked at. *private_listed* says whether this reply lists unused private
    symbols, and *private_opt_in* names the switch that would, or ``None`` when
    the surface never lists them. *java_methods* says the run was asked to judge
    Java methods too, which a reader of the index never was. ``None`` with no language either judged or exempt.
    """
    methods = _JUDGED_METHODS | ({"java": "Java methods"} if java_methods else {})
    judged = judged_split(languages)[0]
    sentences = [_judged_sentence(judged, private_listed, private_opt_in, methods)] if judged else []
    if line := not_judged_line(languages):
        sentences.append(line)
    return " ".join(sentences) or None


def not_judged_line(languages: Mapping[str, int]) -> str | None:
    """``"Not judged for COBOL (118 files, ...)."`` over the repo's production
    *languages*, or ``None`` when every one is judged or makes no claim."""
    text = not_judged_text(judged_split(languages)[1])
    return f"Not judged for {text}." if text else None


def build_summary(
    counts: dict[str, Any],
    filtered_count: int,
    filters: FindingFilters,
    withheld: dict[str, dict],
    gated: dict[str, dict] | None = None,
    outside_production: dict[str, int] | None = None,
) -> dict[str, Any]:
    """The summary block: *counts* from :func:`summary_counts`, plus what the
    filters kept, what the registry held back and, by origin, the findings
    outside production code (:func:`split_production`)."""
    summary: dict[str, Any] = {
        "total_findings": counts["total_findings"],
        **({"need_a_look": counts["need_a_look"]} if counts["need_a_look"] else {}),
        "filtered_findings": filtered_count,
        "deletable_lines": counts["deletable_lines"],
        "safe_to_delete_count": counts["safe_to_delete_count"],
        "by_kind": counts["by_kind"],
    }
    filters.summarize(summary)
    if filters.safe_only and (
        note := safe_only_note(counts["total_findings"], counts["safe_to_delete_count"])
    ):
        summary["safe_only_note"] = note
    if withheld:
        summary["withheld_types"] = withheld
    if gated:
        summary["gated"] = {**gated, "opt_in": {"include_unverified": True}}
    if outside_production:
        summary["outside_production"] = outside_production
    return summary


PRODUCTION_ORIGIN = "production"


def production_language_counts(
    rows: Iterable[tuple[str, str | None]], origins: Mapping[str, str | None]
) -> dict[str, int]:
    """``{language: production files}``, most files first, from ``(path, language)`` file rows.

    A file's origin is its stored ``code_origin`` in *origins*, else its
    path's (:func:`~repowise.core.code_origin.path_origin`). The fold behind
    :func:`~repowise.core.persistence.crud.analysis.dead_code.production_languages`,
    over plain values for a caller without a database session.
    """
    counts = Counter(
        language
        for path, language in rows
        if language and (origins.get(path) or path_origin(path)) == PRODUCTION_ORIGIN
    )
    return dict(counts.most_common())


def finding_origin(f: Any, origins: Mapping[str, str | None]) -> str:
    """The ``code_origin`` of a finding's path: *origins* (the stored one), else its path's."""
    path = field(f, "file_path")
    return origins.get(path) or path_origin(path)


def finding_origins_from(
    findings: Iterable[Any],
    stored: Mapping[str, str | None],
    *,
    held: Mapping[str, Iterable[str | None]] | None = None,
) -> dict[str, str]:
    """The ``code_origin`` of each finding's path, for :func:`split_production`,
    over *stored* (``health_file_metrics.code_origin`` by path).

    A file reads its stored origin, else its path's. A zombie package's path is
    its folder, which has no row: :func:`folder_origin` over the stored origins
    of the files under it. *held* gives those by folder when the caller read
    them per folder; without it they are read off *stored* by path prefix, so
    *stored* must then hold every stored file.
    """
    findings = list(findings)
    files = {field(f, "file_path") for f in findings if field(f, "kind") != "zombie_package"}
    origins = origins_of(files, stored)
    for folder in {field(f, "file_path") for f in findings} - files:
        if held is not None:
            under = held.get(folder, ())
        else:
            prefix = folder.rstrip("/") + "/"
            under = (o for path, o in stored.items() if path.startswith(prefix))
        origins[folder] = folder_origin(folder, under)
    return origins


def folder_origin(folder: str, under: Iterable[str | None]) -> str:
    """A folder's ``code_origin`` from the stored origins of the files under it:
    production when any is, else the origin most share (tokio's ``stress-test``
    holds one docs example), else the folder path's."""
    counts = Counter(origin for origin in under if origin)
    if "production" in counts or not counts:
        return "production" if counts else path_origin(folder)
    return counts.most_common(1)[0][0]


def split_production(
    findings: list, origins: Mapping[str, str | None]
) -> tuple[list, dict[str, int]]:
    """``(findings in production code, {other origin: count})``.

    Dead code is cleanup work on the product. A docs example a docs build pulls
    in by path, a sample or a test app reads as unused because nothing in the
    product imports it, which is what it is for: litestar's ``docs/examples/``
    made 172 of its 183 findings. Every list and count (``get_dead_code``,
    ``repowise dead-code``, the reports and the web) reads this one split, and
    says how many it set aside by origin.
    """
    kept: list = []
    outside: list = []
    for f in findings:
        (kept if finding_origin(f, origins) == PRODUCTION_ORIGIN else outside).append(f)
    return kept, dict(Counter(finding_origin(f, origins) for f in fold_dead_files(outside)))


def headline_unreachable(
    findings: list, origins: Mapping[str, str | None], *, need_a_look: bool = False
) -> int:
    """The unreachable files a headline counts: those on the default list
    (:func:`split_listed`) in production code, or with *need_a_look* those it
    leaves out. *origins* is each file's stored ``code_origin``; a file without
    one falls back on its path.
    """
    return sum(
        1
        for f in split_listed(findings)[need_a_look]
        if field(f, "kind") == "unreachable_file"
        and finding_origin(f, origins) == PRODUCTION_ORIGIN
    )


def headline_counts(findings: Iterable[Any], origins: Mapping[str, str | None]) -> dict[str, Any]:
    """:func:`summary_counts` over findings an analysis holds in memory: the
    served ones in production code, as the stored summary counts them."""
    excluded = excluded_types()
    served = [
        f for f in findings if is_served("dead_code", field(f, "kind"), field(f, "file_path"), excluded)
    ]
    return summary_counts(split_production(served, origins)[0])


def dead_code_finding_id(f: Any, repository: str) -> str:
    """The stable public id of one dead-code finding."""
    return stable_entity_id(
        "finding",
        repository,
        {
            "family": "dead_code",
            "path": path_identity(field(f, "file_path")),
            "kind": field(f, "kind"),
            "symbol": field(f, "symbol_name") or "",
            "line_start": field(f, "start_line"),
            "line_end": field(f, "end_line"),
        },
    )


def last_meaningful_change(gm: Any) -> str | None:
    """Date of the most recent significant (feature/fix) commit, if any."""
    if gm is None:
        return None
    # Significant commits already filter style/chore noise, most recent first.
    sig_json = field(gm, "significant_commits_json")
    if not sig_json:
        return None
    try:
        commits = json.loads(sig_json)
    except (json.JSONDecodeError, TypeError):
        return None
    return commits[0].get("date") if commits else None


#: Row fields a list leaves out and a lookup by ``id`` serves. A list row keeps
#: what triage needs (where, what, how sure, how big, whose, how stale): the
#: repository is the call's (a workspace row carries ``repo``), ``file_path``
#: and ``symbol_name`` locate it, and ``last_commit_at`` is the staleness.
DETAIL_FIELDS = (
    "repository",
    "symbol_kind",
    "start_line",
    "end_line",
    "commit_count_90d",
    "age_days",
    "last_meaningful_change",
)


def serialize_finding(
    f: Any,
    git_meta_map: dict | None = None,
    *,
    repository: str = "default",
    detail: bool = False,
) -> dict:
    """Serialize one stored finding to the shape every surface emits.

    A list row leaves out :data:`DETAIL_FIELDS`; ``detail`` keeps them, for the
    one finding a lookup by id serves.
    """
    last_commit_at = field(f, "last_commit_at")
    result = {
        "id": dead_code_finding_id(f, repository),
        "repository": repository,
        "kind": field(f, "kind"),
        "file_path": field(f, "file_path"),
        "symbol_name": field(f, "symbol_name"),
        "symbol_kind": field(f, "symbol_kind"),
        "start_line": field(f, "start_line"),
        "end_line": field(f, "end_line"),
        "confidence": field(f, "confidence"),
        "reason": field(f, "reason"),
        "safe_to_delete": is_safe(f),
        "risk_factors": list(path_risk_factors(field(f, "file_path"))),
        "lines": field(f, "lines"),
        "last_commit_at": last_commit_at.isoformat() if last_commit_at else None,
        # Recent churn is the top rung of the confidence ladder, so the agent
        # gets the same reason for a low score that the web page shows.
        "commit_count_90d": field(f, "commit_count_90d"),
        "primary_owner": field(f, "primary_owner"),
        # NB: age_days runs from the file's *first* commit, so it is the file's
        # age, not how long this has been dead — the two disagree on 75% of
        # findings. last_commit_at above is the staleness signal.
        "age_days": field(f, "age_days"),
    }
    label = verification_label(result["kind"])
    if label:
        result["verification"] = label
    note = field(f, "cross_repo_note")
    if note:
        result["cross_repo_note"] = note
    if not detail:
        for name in DETAIL_FIELDS:
            result.pop(name, None)
        return result
    # Why a contradicted finding reads low and never safe: the run that saw it.
    if ran := stored_ran_line(field(f, "evidence_json")):
        result["ran"] = ran
    if git_meta_map:
        meaningful = last_meaningful_change(git_meta_map.get(result["file_path"]))
        if meaningful:
            result["last_meaningful_change"] = meaningful
    return result


def tier_of(confidence: float) -> str:
    """The tier *confidence* falls in, by :data:`TIER_FLOORS`."""
    if confidence >= TIER_FLOORS["high"]:
        return "high"
    if confidence >= TIER_FLOORS["medium"]:
        return "medium"
    return "low"


def top_files(findings: Iterable[Any], limit: int) -> list[dict[str, Any]]:
    """The *limit* files holding the strongest candidates, best first.

    Each is ``{"file_path", "confidence", "tier", "whole", "findings",
    "lines"}``. ``whole`` is ``"file"`` for an unreachable file, ``"package"``
    for a zombie package (its path is a folder) and ``None`` for unused
    symbols. A whole file or package takes that finding's own confidence and
    lines, so a finding inside it (in the file, or in a file under the
    package's folder) adds only to its ``findings``; otherwise the confidence
    is the strongest symbol's and the lines the symbols' known counts summed.
    Files rank by confidence, then lines, then path.
    """
    by_file: dict[str, dict[str, Any]] = {}
    for f in findings:
        path = str(field(f, "file_path"))
        row = by_file.setdefault(
            path,
            {"file_path": path, "confidence": 0.0, "whole": None, "findings": 0, "lines": 0},
        )
        row["findings"] += 1
        whole = _WHOLE_KINDS.get(field(f, "kind"))
        if whole:
            row.update(whole=whole, confidence=float(field(f, "confidence") or 0.0))
            row["lines"] = field(f, "lines") or 0
        elif row["whole"] is None:
            row["confidence"] = max(row["confidence"], float(field(f, "confidence") or 0.0))
            row["lines"] += field(f, "lines") or 0
    _fold_into_packages(by_file)
    ranked = sorted(by_file.values(), key=lambda r: (-r["confidence"], -r["lines"], r["file_path"]))
    return [{**r, "tier": tier_of(r["confidence"])} for r in ranked[:limit]]


def _fold_into_packages(by_file: dict[str, dict[str, Any]]) -> None:
    """Drop each row under a zombie package's folder, counting its findings on the package."""
    folders = {p.rstrip("/") + "/": p for p, r in by_file.items() if r["whole"] == "package"}
    for path in [p for p in by_file if p not in folders.values()]:
        holder = next((pkg for f, pkg in folders.items() if path.startswith(f)), None)
        if holder is not None:
            by_file[holder]["findings"] += by_file.pop(path)["findings"]


#: Finding kinds that cover a whole file or folder, by the word a list shows.
_WHOLE_KINDS = {"unreachable_file": "file", "zombie_package": "package"}


def build_tiers(
    findings: list[dict],
    limit: int,
    tier: str | None,
    *,
    on_overflow: Callable[[str, list[dict]], None] | None = None,
) -> dict[str, Any]:
    """Split serialized findings into high/medium/low tiers, best first.

    *on_overflow* receives ``(tier name, findings beyond limit)`` so a caller
    can keep what the per-tier limit cut instead of dropping it silently.
    """
    banded: dict[str, list[dict]] = {"high": [], "medium": [], "low": []}
    for f in findings:
        banded[tier_of(f["confidence"])].append(f)

    tiers: dict[str, Any] = {}
    for name, items in banded.items():
        if tier is not None and tier != name:
            continue
        items.sort(key=finding_order)
        if on_overflow is not None and len(items) > limit:
            on_overflow(name, items[limit:])
        tiers[name] = _tier_block(name, items, limit)
    return tiers


def _tier_block(name: str, items: list[dict], limit: int) -> dict[str, Any]:
    return {
        "description": TIER_DESCRIPTIONS[name],
        "count": len(items),
        "lines": sum(f["lines"] or 0 for f in items),
        "safe_count": sum(1 for f in items if f["safe_to_delete"]),
        "findings": items[:limit],
        "truncated": len(items) > limit,
    }


def _rollup(findings: list, key: str, key_of: Callable[[Any], str]) -> list[dict]:
    groups: dict[str, dict] = {}
    for f in findings:
        name = key_of(f)
        group = groups.setdefault(name, {key: name, "count": 0, "lines": 0, "safe_count": 0})
        group["count"] += 1
        group["lines"] += field(f, "lines") or 0
        if is_safe(f):
            group["safe_count"] += 1
    return sorted(groups.values(), key=lambda g: -g["lines"])


def _directory_key(f: Any) -> str:
    # The first two directories, or the one a shallow file sits in; a file at
    # the repository root groups under ".", never under its own name.
    parts = field(f, "file_path").split("/")[:-1]
    return "/".join(parts[:2]) if parts else "."


def rollup_by_directory(findings: list) -> list[dict]:
    """Group findings by top-level directory, most lines first."""
    return _rollup(findings, "directory", _directory_key)


def rollup_by_owner(findings: list) -> list[dict]:
    """Group findings by primary owner, most lines first."""
    return _rollup(findings, "owner", lambda f: field(f, "primary_owner") or "unowned")


def compute_impact(tiers: dict, need_a_look: int = 0) -> dict:
    """Total impact across the tiers served; *need_a_look* is the summary's
    count, so empty tiers beside it do not read as "no dead code"."""
    total_lines = sum(t["lines"] for t in tiers.values())
    # Approximate: only the findings a tier shows count toward safe lines.
    safe_lines = sum(
        f["lines"] or 0 for t in tiers.values() for f in t["findings"] if f["safe_to_delete"]
    )
    return {
        "total_lines_reclaimable": total_lines,
        "safe_lines_reclaimable": safe_lines,
        "recommendation": _recommendation(tiers, need_a_look),
    }


def _recommendation(tiers: dict, need_a_look: int) -> str:
    """Point at the best tier that has findings, never at an empty one."""
    if tiers.get("high", {}).get("count"):
        return (
            "Start with the 'high' tier — these have no references in the graph and are the "
            "strongest findings. Delete only those marked safe_to_delete; the others are for review, "
            "then the 'medium' tier."
        )
    if tiers.get("medium", {}).get("count"):
        return (
            "Nothing in the 'medium' tier is safe to delete: it is for review, likely unused but "
            "may have indirect references."
        )
    if tiers.get("low", {}).get("count"):
        return (
            "Only 'low' tier findings, all for review: they may be used via dynamic imports or "
            "reflection."
        )
    if more := need_a_look_text(need_a_look, f"min_confidence={EVERYTHING_STORED}"):
        return f"Nothing sure enough to list matches your filters. {more}."
    return "No dead code found matching your filters."


class CrossRepoLookup(Protocol):
    """What :func:`serve_findings` needs from the workspace's cross-repo data."""

    def has_cross_repo_consumers(self, repo_alias: str, file_path: str) -> list[dict]: ...

    def get_package_consumers(self, repo_alias: str) -> list[dict]: ...

    def get_contract_links_as_provider(self, repo_alias: str, file_path: str) -> list[dict]: ...


@dataclass(frozen=True)
class CrossRepoCut:
    """What another repo's use does to a finding: never safe, maybe lower, and why."""

    factor: float
    note: str


# A contract link names the file another repo calls; co-change and package
# links only say a consumer may exist, so they withdraw safety and leave the
# confidence alone. Measured on a three-repo workspace: 7 of 7 findings those
# weaker links had cut had no consumer in another repo.
_CONTRACT_FACTOR = 0.3


def cross_repo_cut(
    lookup: CrossRepoLookup | None, alias: str | None, file_path: str, kind: Any
) -> CrossRepoCut | None:
    """What another workspace repo's use of *file_path* does to its finding, or None.

    A contract link (HTTP route, generated client) from another repo lowers
    confidence for every kind. Co-change partners in another repo, or a
    package dependent whose imports reach the export's file, only withdraw
    ``safe_to_delete``.
    """
    if lookup is None or not alias:
        return None
    if contract_repos := _contract_consumers(lookup, alias, file_path):
        noun = {"unused_export": "export", "unused_method": "method"}.get(kind, "file")
        return CrossRepoCut(
            _CONTRACT_FACTOR,
            f"This {noun} may be consumed by: {', '.join(sorted(contract_repos))}. "
            "Verify before deletion.",
        )
    if partners := lookup.has_cross_repo_consumers(alias, file_path):
        repos = sorted({c["repo"] for c in partners})
        return CrossRepoCut(
            1.0,
            f"For review: changes together with {len(partners)} file(s) in "
            f"{', '.join(repos)}. Verify before deletion.",
        )
    if kind == "unused_export" and (
        reaching := _package_dependents_reaching(lookup, alias, file_path)
    ):
        return CrossRepoCut(
            1.0,
            f"For review: {', '.join(sorted(reaching))} may consume this export. "
            "Verify before deletion.",
        )
    return None


class ServedFinding:
    """A stored finding as every surface shows it: the cross-repo cut applied.

    Reads through to the row for every other field, so filters, serializers
    and response models take it wherever they take the row.
    """

    __slots__ = ("confidence", "cross_repo_note", "reason", "row", "safe_to_delete")

    def __init__(self, row: Any, cut: CrossRepoCut | None) -> None:
        self.row = row
        self.confidence = field(row, "confidence")
        self.safe_to_delete = field(row, "safe_to_delete")
        self.cross_repo_note = None
        self.reason = field(row, "reason", None)
        if cut is not None:
            if cut.factor != 1.0:
                self.confidence = round(self.confidence * cut.factor, 2)
            self.safe_to_delete = False
            self.cross_repo_note = cut.note

    @classmethod
    def with_reason(cls, f: Any, reason: str) -> ServedFinding:
        """*f*, served or stored, with another *reason*; the row stays as it is."""
        served = cls(f.row if isinstance(f, cls) else f, None)
        if isinstance(f, cls):
            served.confidence, served.safe_to_delete = f.confidence, f.safe_to_delete
            served.cross_repo_note = f.cross_repo_note
        served.reason = reason
        return served

    def __getattr__(self, name: str) -> Any:
        row = object.__getattribute__(self, "row")
        if isinstance(row, Mapping):
            try:
                return row[name]
            except KeyError:
                raise AttributeError(name) from None
        return getattr(row, name)


def serve_findings(
    rows: list,
    lookup: CrossRepoLookup | None,
    alias: str | None,
    filters: FindingFilters | None = None,
) -> list[ServedFinding]:
    """The one read every surface serves findings through.

    The cross-repo cut runs first, so the confidence floor, ``safe_only`` and
    the tiers all see the confidence the finding is shown with (#4196).
    """
    served = [
        ServedFinding(r, cross_repo_cut(lookup, alias, field(r, "file_path"), field(r, "kind")))
        for r in rows
    ]
    return apply_filters(served, filters) if filters is not None else served


def _contract_consumers(lookup: CrossRepoLookup, alias: str, file_path: str) -> set[str]:
    """The other repos a recorded contract link from *file_path* reaches."""
    return {
        link["consumer_repo"]
        for link in lookup.get_contract_links_as_provider(alias, file_path)
        if link.get("consumer_repo") not in (None, alias)
    }


def _package_dependents_reaching(lookup: CrossRepoLookup, alias: str, file_path: str) -> set[str]:
    """The dependent repos whose package link reaches *file_path* (file-level, not repo-wide)."""
    from repowise.core.workspace.package_reach import package_link_reaches

    return {
        link["source_repo"]
        for link in lookup.get_package_consumers(alias)
        if package_link_reaches(link, file_path)
    }
