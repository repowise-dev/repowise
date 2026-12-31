"""Pure helper functions for the page generator.

These have no dependency on :class:`PageGenerator` state and are unit-tested
in isolation. ``_extract_summary`` / ``_is_significant_file`` /
``_select_clone_representatives`` keep their original names because external
docs and call sites reference them.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from repowise.core.analysis.dead_code.deletion_gate import effective_safe_to_delete
from repowise.core.analysis.dead_code.serving import split_listed
from repowise.core.analysis.decisions.scope import binds_to_paths
from repowise.core.analysis.finding_registry import excluded_types, gate_for
from repowise.core.ingestion.languages.registry import REGISTRY as _LANG_REGISTRY
from repowise.core.ingestion.models import ParsedFile

_INFRA_LANGUAGES = _LANG_REGISTRY.infra_languages()
_INFRA_FILENAMES = frozenset({"Dockerfile", "Makefile", "GNUmakefile"})
_CODE_LANGUAGES = _LANG_REGISTRY.code_languages()


def _now_iso() -> str:
    """Return current UTC time as ISO-8601 string."""
    return datetime.now(UTC).isoformat()


def _extract_summary(content: str, max_chars: int = 320, skip_metadata: bool = False) -> str:
    """Extract a 1-3 sentence purpose blurb from rendered wiki markdown.

    Strategy: walk lines top-to-bottom, skip blanks/headings/list-markers/HTML
    comments, and take the first prose paragraph. Truncate at sentence boundary
    near max_chars. Fully deterministic — no extra LLM call.

    *skip_metadata* skips what several deterministic templates put between the
    H1 and the prose: a bold field line (``**Language:** Python | **Files:**
    412``) and a fenced signature block. Both would otherwise become the
    summary, and the summary is what the wiki list, search results and
    ``get_context`` display. Off by default: a model that opens with
    ``**Purpose:** …`` means it as prose.
    """
    if not content:
        return ""
    para_lines: list[str] = []
    in_lead_fence = False
    for raw in content.splitlines():
        line = raw.strip()
        if in_lead_fence:
            # Inside a fenced block that preceded any prose: the fence's
            # contents are code, and its closing marker ends the skip.
            in_lead_fence = not line.startswith("```")
            continue
        if not line:
            if para_lines:
                break
            continue
        if line.startswith(("#", ">", "```", "---", "<!--", "|", "- ", "* ", "1.")):
            if para_lines:
                break
            if skip_metadata and line.startswith("```"):
                in_lead_fence = True
            continue
        if skip_metadata and not para_lines and line.startswith("**") and ":**" in line:
            continue
        para_lines.append(line)
    if not para_lines:
        return ""
    text = " ".join(para_lines)
    if len(text) <= max_chars:
        return text
    # Truncate at the last sentence boundary before max_chars
    cut = text[:max_chars]
    last_period = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    if last_period > max_chars // 2:
        return cut[: last_period + 1]
    return cut.rstrip() + "…"


def overview_summary(content: str) -> str:
    """Return a dependency-context blurb favouring the ## Overview section.

    Distinct from :func:`_extract_summary`: this is the summary fed into
    downstream pages' dependency context and into the vector-store embed
    payload, where the ## Overview lead sentence is the most useful anchor.
    """
    if "## Overview" in content:
        start = content.index("## Overview") + len("## Overview")
        end = content.find("\n##", start)
        return content[start : end if end > 0 else start + 1600].strip()[:400]
    return content[:400]


_EMPTY_DUPLICATE_HEADING = re.compile(
    r"^(?P<hashes>\#{2,6})[ \t]*(?P<text>\S.*?)[ \t]*\r?\n"  # a heading …
    r"(?:[ \t]*\r?\n)*"  # … whose section is empty …
    r"(?=(?P=hashes)[ \t]*(?P=text)[ \t]*(?:\r?\n|$))",  # … and repeats verbatim
    re.MULTILINE,
)


def collapse_empty_duplicate_headings(content: str) -> str:
    """Drop a heading that is immediately repeated with nothing in between.

    Models emit this when a required section is asked for emphatically: the
    heading lands once bare and once with the body under it, which renders as an
    empty section followed by the real one. A prompt change makes it rarer but
    cannot make it impossible, so the heading is deduplicated here as well,
    where the outcome does not depend on the model. Only the empty copy goes;
    two headings with content between them are two real sections.
    """
    prior = None
    while prior != content:
        prior = content
        content = _EMPTY_DUPLICATE_HEADING.sub("", content)
    return content


def is_infra_path(path: str, language: str, *, is_test: bool) -> bool:
    """Whether a file is documented as infrastructure rather than as code.

    The one definition selection, generation and the sweeps share. Build and
    deploy definitions (Dockerfile, Makefile, Terraform) are infrastructure. A
    shell script is code like any other, so a lint or release script competes
    for a file page, unless it is a container entrypoint: the script the
    deployment itself runs. Tests are never infrastructure.
    """
    if is_test:
        return False
    name = Path(path).name
    if language == "shell":
        # Ceiling: matched by name. A script a Dockerfile runs under another
        # name (``CMD ["./start.sh"]``) stays code; reading the Dockerfile's
        # ENTRYPOINT/CMD would catch it at the cost of a cross-file pass.
        return "entrypoint" in name.lower()
    return language in _INFRA_LANGUAGES or name in _INFRA_FILENAMES


def _is_infra_file(parsed: ParsedFile) -> bool:
    fi = parsed.file_info
    return is_infra_path(fi.path, fi.language, is_test=fi.is_test)


def is_code_file(parsed: ParsedFile) -> bool:
    """Whether generation assembles a code context for *parsed*: the file pages' and
    module pages' material. The generation plan counts module pages by the same rule.
    """
    fi = parsed.file_info
    return not fi.is_api_contract and not _is_infra_file(parsed) and fi.language in _CODE_LANGUAGES


def _is_significant_file(
    parsed: ParsedFile,
    pagerank: dict[str, float],
    betweenness: dict[str, float],
    config: Any,  # GenerationConfig
    pr_threshold: float,
) -> bool:
    """Return True if this code file deserves its own file_page.

    A file is significant if it is connected/important in the dependency graph
    (entry point, top PageRank percentile, or bridge file) AND has enough
    content to document.

    The symbol requirement is waived for files with no original definitions
    (state modules, __init__ re-exporters, config files) that are still heavily
    imported — these are architecturally important even without function bodies.
    Package __init__.py files with any symbols are always included since they
    are the public interface of their module.
    """
    path = parsed.file_info.path
    pr = pagerank.get(path, 0.0)
    bet = betweenness.get(path, 0.0)
    is_entry = parsed.file_info.is_entry_point

    # Package __init__.py files are module interfaces — always include them
    # if they have any symbols (re-exports, __getattr__, etc.)
    if path.endswith("__init__.py") and len(parsed.symbols) > 0:
        return True

    # Test files are always significant when present. They have near-zero
    # PageRank because nothing imports them back, but they answer "what
    # tests exercise X" / "where is Y verified" questions that the doc layer
    # is the right place to surface. Users who want to exclude tests
    # entirely can do so via skip_tests in the orchestrator upstream.
    if parsed.file_info.is_test and len(parsed.symbols) > 0:
        return True

    # Must appear significant in the graph
    if not (is_entry or pr >= pr_threshold or bet > 0.0):
        return False

    # Trivial-file gate: small files with almost no symbols (data classes,
    # marker classes, single-message wrappers like Messages/*.cs) produce
    # low-value pages. Entry points and graph hubs (high PageRank) bypass.
    if (
        getattr(config, "skip_trivial_files", True)
        and not is_entry
        and pr < pr_threshold * 2
        and len(parsed.symbols) <= 2
        and parsed.file_info.size_bytes < 1500
    ):
        return False

    # Waive the symbol-count requirement for graph-connected files that have
    # no original definitions of their own (e.g. state/config modules that
    # are imported by many files but mostly re-export or assemble values).
    if len(parsed.symbols) < config.file_page_min_symbols:
        return is_entry or pr >= pr_threshold

    return True


def _select_clone_representatives(
    code_files: list[ParsedFile],
    pagerank: dict[str, float],
    *,
    min_cluster_size: int = 3,
) -> dict[str, str]:
    """Return the files to *drop* as near-clones, each with the file kept for it.

    Groups files by (parent_directory, signature shape), where the shape is the
    sorted tuple of ``(symbol_kind, symbol_name)`` pairs from the parser. When
    a cluster has at least ``min_cluster_size`` members, the highest-PageRank
    member is kept and the rest are dropped. Entry points are never dropped.

    Language-agnostic: works for any language whose symbols carry a kind+name,
    which the parser guarantees.
    """
    clusters: dict[tuple[str, tuple[tuple[str, str], ...]], list[ParsedFile]] = defaultdict(list)
    for p in code_files:
        if p.file_info.is_entry_point or not p.symbols:
            continue
        parent = str(Path(p.file_info.path).parent.as_posix())
        shape = tuple(sorted((str(s.kind), s.name) for s in p.symbols))
        clusters[(parent, shape)].append(p)

    drop: dict[str, str] = {}
    for members in clusters.values():
        if len(members) < min_cluster_size:
            continue
        # Near-clones usually share a PageRank (often 0.0), so the path breaks
        # the tie. Without it the survivor of each cluster changes between
        # runs, and with it which file gets a page at all.
        members.sort(key=lambda p: (-pagerank.get(p.file_info.path, 0.0), p.file_info.path))
        for loser in members[1:]:
            drop[loser.file_info.path] = members[0].file_info.path
    return drop


def build_dead_code_map(dead_code_report: Any | None) -> dict[str, list[dict]]:
    """Index dead-code findings by file path for per-page lookup.

    The default list only: kinds the finding-type registry withholds, findings on
    a language it gates for dead code and those that need a look reach no page.

    Ceiling: the analyzer's own values, without the workspace's cross-repo cut;
    pages are generated per repository, before the workspace pass writes it.
    """
    dead_code_by_file: dict[str, list[dict]] = {}
    withheld = excluded_types()
    if dead_code_report is not None and getattr(dead_code_report, "findings", None):
        for f in split_listed(dead_code_report.findings)[0]:
            if str(f.kind) in withheld or gate_for("dead_code", f.file_path, str(f.kind)):
                continue
            dead_code_by_file.setdefault(f.file_path, []).append(
                {
                    "symbol_name": f.symbol_name,
                    "symbol_kind": f.symbol_kind,
                    "kind": str(f.kind),
                    "reason": f.reason,
                    "confidence": f.confidence,
                    "safe_to_delete": effective_safe_to_delete(
                        f.confidence, f.file_path, f.safe_to_delete, str(f.kind)
                    ),
                }
            )
    return dead_code_by_file


def _decision_confidence(payload: dict) -> float:
    """A decision's confidence as a float, 0.0 when it is missing or unusable."""
    try:
        return float(payload.get("confidence") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _is_governing(payload: dict) -> bool:
    """Whether a person accepted this decision. ``active`` is that projection."""
    return str(payload.get("status") or "") == "active"


def rank_decisions(decisions: Iterable[dict]) -> list[dict]:
    """Accepted first, then most confident, ties in discovery order.

    A page has room for a handful, so which handful matters -- the list is
    both rendered and fed to the model as context. Taking a raw slice showed
    whichever happened to be written first.

    Authority leads confidence because the two measure different things. A
    confidence score says how well a candidate is grounded in what it was
    mined from; an acceptance says a person read it and agreed it binds. A
    page with room for three should spend them on the rules before the
    proposals, and the promotion bar admits several times as many proposals
    as it used to, which is what would otherwise crowd them out.
    """
    ranked = list(decisions)
    ranked.sort(key=lambda payload: (not _is_governing(payload), -_decision_confidence(payload)))
    return ranked


def decisions_for_files(
    decisions_by_file: dict[str, list[dict]], paths: Iterable[str]
) -> list[dict]:
    """The decisions governing *paths*, de-duplicated and ranked.

    A decision that affects several of a module's files appears once. The key
    matches the ``decision_records`` uniqueness constraint (title, source,
    evidence file), so two genuinely distinct records are never collapsed.
    """
    seen: set[tuple[Any, Any, Any]] = set()
    scoped: list[dict] = []
    for path in paths:
        for payload in decisions_by_file.get(path) or ():
            key = (payload.get("title"), payload.get("source"), payload.get("evidence_file"))
            if key in seen:
                continue
            seen.add(key)
            scoped.append(payload)
    return rank_decisions(scoped)


def build_decision_maps(
    decision_report: Any | None,
) -> tuple[dict[str, list[dict]], list[dict]]:
    """Index decision records by file path and as a flat list.

    Every page's decisions section is built from these two, and until now they
    carried no authority at all: a proposal nobody had read was indexed beside
    a rule somebody accepted, and a dismissed record beside both. The status
    rides along so :func:`rank_decisions` can lead with what governs.
    """
    decisions_by_file: dict[str, list[dict]] = {}
    decisions_all: list[dict] = []
    if decision_report is not None and getattr(decision_report, "decisions", None):
        for d in decision_report.decisions:
            status = str(getattr(d, "status", "") or "proposed")
            # A tombstone is the one thing that must not reach a page. It is
            # what stops re-extraction re-proposing something already
            # rejected, and publishing it as a decision says the opposite of
            # what the dismissal meant. Everything else is carried, with its
            # status, rather than filtered: this store holds no acceptances at
            # all, so an accepted-only filter empties the decisions section of
            # every page rather than making it more honest.
            if status == "dismissed":
                continue
            payload = {
                "title": d.title,
                "decision": d.decision,
                "rationale": d.rationale,
                "source": d.source,
                "confidence": d.confidence,
                "evidence_file": d.evidence_file,
                "status": status,
            }
            decisions_all.append(payload)
            # Repo-wide lists keep every record; the per-file index does
            # not. A footprint would otherwise print on every file its commit
            # touched. It still reaches the overview, where a claim about a
            # whole change belongs.
            if not binds_to_paths(getattr(d, "scope_basis", "")):
                continue
            for fp in d.affected_files or []:
                decisions_by_file.setdefault(fp, []).append(payload)
    return decisions_by_file, decisions_all


def indexed_parsed_files(graph_builder: Any, parsed_files: list[Any]) -> dict[str, Any]:
    """``path -> ParsedFile`` for the whole indexed set, not one run's slice.

    Re-exports and package roots reach files an incremental run did not parse,
    so the builder's own map wins when it has one.
    """
    parsed_by_path = getattr(graph_builder, "_parsed_files", None)
    if not isinstance(parsed_by_path, dict) or not parsed_by_path:
        parsed_by_path = {p.file_info.path: p for p in parsed_files}
    return parsed_by_path
