"""The OSS remediation renderers: ``json``, ``markdown`` and ``csv``.

Each reads only the document (and ignores the brand and template options),
so a document built on one machine renders on another. ``json`` is the
document itself. ``markdown`` follows the document order of the spec: cover,
executive page, estate portfolio, roadmap, quick wins, work packages, per
repo, observations, what the analysis could not see, method appendix. Long
lists are capped and say how many were left out; the JSON keeps them all.
``csv`` has one row per unit and one per package.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping
from typing import Any

from repowise.core.analysis.health.effort import EFFORT_WEIGHT
from repowise.core.report.remediation.backlog import sum_hours
from repowise.core.report.remediation.seams import RenderOptions, remediation_renderers
from repowise.core.report.render import (
    _cell,
    _index_line,
    _line,
    render_json,
    section_markdown,
    spreadsheet_cell,
)

#: Rows shown before a list says how many more the JSON holds.
MAX_PACKAGES = 40
MAX_UNITS_PER_PACKAGE = 10
MAX_OBSERVATION_ITEMS = 50

_OWNERS_NOTE = "Owners are counted, never named."


# ---------------------------------------------------------------------------
# Small formatters
# ---------------------------------------------------------------------------


def _h(value: float) -> str:
    return f"{value:,.0f}" if value >= 10 else f"{value:g}"


def _hours(hours: list[float] | None) -> str | None:
    if not hours:
        return None
    lo, point, hi = hours
    return f"{_h(point)} h ({_h(lo)} to {_h(hi)} h)"


def _sum_hours(packages: Iterable[Mapping[str, Any]]) -> list[float] | None:
    return sum_hours(
        [p["effort"]["hours"] for p in packages if (p.get("effort") or {}).get("hours")]
    )


def _unit_hours(unit: Mapping[str, Any]) -> list[float] | None:
    return (unit.get("effort") or {}).get("hours")


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.0f}%"


def _num(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{value:,}" if isinstance(value, int) else f"{value:g}"


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def _points(n: int) -> str:
    return _plural(int(n or 0), "size point")


def _more(total: int, shown: int, what: str) -> list[str]:
    left = total - shown
    return (
        ["", f"... and {_plural(left, what)} more, listed in the JSON and CSV."] if left > 0 else []
    )


def _table(head: list[str], rows: Iterable[Iterable[Any]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return out


def _value(value: Any) -> str:
    """Any JSON value on one line."""
    if isinstance(value, Mapping):
        return "; ".join(f"{k.replace('_', ' ')}: {_value(v)}" for k, v in value.items()) or "none"
    if isinstance(value, list):
        return ", ".join(_value(v) for v in value) or "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return "n/a" if value is None else str(value)


def generator_line(document: Mapping[str, Any]) -> str:
    """The evidence line: kept in every renderer, for licence and reproducibility."""
    gen = document.get("generator") or {}
    return f"Evidence: repowise {gen.get('version')}, stamp {gen.get('stamp')}"


def _effort_model(document: Mapping[str, Any]) -> str:
    sizing = document.get("sizing") or {}
    profile = sizing.get("profile") or {}
    status = profile.get("calibration")
    label = {
        "uncalibrated_default": "uncalibrated default",
        "calibrated": "calibrated",
    }.get(status, "size points, no hours")
    return f"effort model: {profile.get('name') or sizing.get('sizer')} ({label})"


# ---------------------------------------------------------------------------
# A read of the document
# ---------------------------------------------------------------------------


class _Doc:
    """The document with its units by id, packages in phase order and WP labels."""

    def __init__(self, document: Mapping[str, Any]) -> None:
        self.d = document
        self.units = {u["id"]: u for u in document.get("units") or ()}
        order = {p["id"]: i for i, p in enumerate(document.get("packages") or ())}
        self.packages = sorted(
            document.get("packages") or (), key=lambda p: (p["phase"], order[p["id"]])
        )
        self.labels = {p["id"]: f"WP-{i:02d}" for i, p in enumerate(self.packages, 1)}
        #: Packages with work left. A re-run keeps a closed baseline package, with no unit.
        self.open = [p for p in self.packages if p.get("units")]
        self.in_hours = any(_unit_hours(u) for u in self.units.values()) or any(
            (p.get("effort") or {}).get("hours") for p in self.packages
        )

    def phase(self, phase: int) -> list[Mapping[str, Any]]:
        return [p for p in self.packages if p["phase"] == phase]

    def unsized(self, packages: list[Mapping[str, Any]]) -> int:
        """Units of *packages* with no hours, when the document's units carry hours at all."""
        if not self.in_hours:
            return 0
        held = [self.units.get(u) or {} for p in packages for u in p.get("units") or ()]
        return sum(not _unit_hours(u) for u in held)

    def effort(self, packages: list[Mapping[str, Any]]) -> str:
        """The hours of *packages*, and how many of their units have none, else size points."""
        if not any(p.get("units") for p in packages):
            return "closed" if packages else "none"
        hours = _hours(_sum_hours(packages))
        if hours is None:
            return _points(sum((p.get("effort") or {}).get("size_points") or 0 for p in packages))
        unsized = self.unsized(packages)
        if unsized:
            hours += f", partial: {_plural(unsized, 'unit')} with no estimate"
        return hours

    @property
    def repositories(self) -> int:
        return max(len(self.d.get("repos") or ()), len(self.d.get("portfolio") or ()))

    def risk(self, key: str) -> tuple[int, int]:
        """``(count, repositories with no evidence on it)`` of one critical risk.

        A repository with no readable index has no portfolio row, and no evidence.
        """
        values = [(r.get("critical_risks") or {}).get(key) for r in self.d.get("portfolio") or ()]
        unread = self.repositories - len(values)
        return sum(v or 0 for v in values), sum(v is None for v in values) + unread

    def at_risk_share(self) -> float | None:
        """Over the scored code: a repository weighs what its share was measured on."""
        rows = [
            (r["at_risk_share"], r.get("scored_nloc", r.get("nloc")) or 0)
            for r in self.d.get("portfolio") or ()
            if r.get("at_risk_share") is not None
        ]
        nloc = sum(n for _, n in rows)
        return sum(share * n for share, n in rows) / nloc if nloc else None

    def weakest(self) -> tuple[Mapping[str, Any], float] | None:
        """The open unit on the file with the lowest health, and that health.

        A tie goes to the unit with the most bug-fix commits in 90 days, then
        to the earlier work package.
        """
        ranked = []
        for pkg in self.open:
            for uid in pkg["units"]:
                extra = self.units[uid]["facts"].get("extra") or {}
                if extra.get("file_health") is not None:
                    fixes = extra.get("fix_commits_90d") or 0
                    ranked.append((extra["file_health"], -fixes, self.labels[pkg["id"]], uid))
        if not ranked:
            return None
        low = min(ranked)
        return self.units[low[3]], low[0]

    def label(self, package_id: str) -> str:
        return self.labels.get(package_id, package_id)


def _location(unit: Mapping[str, Any]) -> str:
    """File, function and line; a unit with no location (knowledge) names its component."""
    loc = (unit.get("locations") or [{}])[0]
    where = loc.get("path") or ""
    if not where:
        files = ((unit.get("facts") or {}).get("extra") or {}).get("files")
        count = f", {_plural(files, 'file')}" if isinstance(files, int) else ""
        return f"component {unit.get('component') or 'root'}{count}"
    if loc.get("symbol"):
        where += f" :: {loc['symbol']}"
    if loc.get("line_start"):
        where += f" (line {loc['line_start']})"
    return where


# ---------------------------------------------------------------------------
# 1-2. Cover and executive page
# ---------------------------------------------------------------------------


def _cover(doc: _Doc) -> list[str]:
    d = doc.d
    repos = d.get("repos") or []
    who = d.get("client") or (d.get("scope") or {}).get("name") or "the estate"
    estate = ", ".join(f"{r.get('alias') or r.get('name')} @ {_index_line(r)[1]}" for r in repos)
    return [
        f"# Remediation assessment: {_line(who)}",
        "",
        f"Prepared with Repowise · {str(d.get('generated_at', ''))[:10]} · "
        f"{_plural(len(repos), 'repository', 'repositories')} ({_line(estate) or 'none'})",
        "",
        f"{generator_line(d)} · {_effort_model(d)}",
        "",
        _line(d.get("notice") or ""),
    ]


#: The executive summary's risk columns: key, heading, and what it counts.
_RISK_COLUMNS = (
    ("live_secrets", "Live secrets", "provider keys in the working tree"),
    ("reached_advisories", "Reached advisories", "known vulnerabilities the code calls or imports"),
    (
        "at_risk_hotspots_fixed",
        "At-risk hotspots",
        "often changed, health below 4, a bug fix in 6 months",
    ),
)


def _critical_cells(doc: _Doc) -> list[tuple[str, str]]:
    """``(headline, what it counts)`` per risk column, each risk on its own.

    Missing evidence never reads as a zero: a risk no repository had evidence
    on is ``not checked``, one some had none on says how many.
    """
    total = doc.repositories
    out = []
    for key, _head, what in _RISK_COLUMNS:
        count, unknown = doc.risk(key)
        if not total or unknown == total:
            out.append(("not checked", what))
        elif unknown:
            out.append(
                (f"{count} found", f"{what}; not checked in {unknown} of {total} repositories")
            )
        else:
            out.append((str(count), what))
    return out


def _kpis(doc: _Doc) -> list[str]:
    risks = _critical_cells(doc)
    wins = doc.d.get("quick_wins") or []
    phases = {p["phase"] for p in doc.open}
    work = [u for u in doc.units.values() if u.get("status", "open") == "open"]
    head = ["Backlog", "Work packages", "Quick wins", *(h for _k, h, _w in _RISK_COLUMNS)]
    return _table(
        [*head, "Code at risk"],
        [
            [
                doc.effort(doc.packages),
                str(len(doc.open)),
                str(len(wins)),
                *(cell for cell, _what in risks),
                _pct(doc.at_risk_share()),
            ],
            [
                _plural(len(work), "unit") + " of work",
                f"across {_plural(len(phases), 'phase')}",
                "small, safe first changes",
                *(what for _cell, what in risks),
                '"Needs work" or "At risk", scored production NLOC',
            ],
        ],
    )


def _size_note(doc: _Doc) -> list[str]:
    """What a size point is, when the document counts in them."""
    weights = ((doc.d.get("sizing") or {}).get("values") or {}).get("bucket_weights")
    if _sum_hours(doc.open) or not isinstance(weights, Mapping):
        return []
    scale = ", ".join(f"{bucket} {n}" for bucket, n in weights.items())
    return [
        "",
        f"A size point is a relative size, not hours. Each unit counts by its size: {scale}.",
    ]


def _shares(doc: _Doc) -> tuple[str, str, dict[str, float]]:
    """``(what, measure, effort per name)``: the heat map's rows, totalled.

    By repository, or by component in a single one. The summary and the heat
    map read one calculation, so they name the same place and measure.
    """
    from repowise.core.report.remediation.portfolio import heat_map

    heat = heat_map(doc.d)
    out = {row: sum(c["value"] for c in cells.values()) for row, cells in heat["cells"].items()}
    return ("component" if heat["by"] == "component" else "repository"), heat["measure"], out


def _share_text(shares: Mapping[str, float], measure: str) -> str:
    """Where the most effort sits; a place that is no component is named as such,
    beside the largest named component."""
    from repowise.core.report.remediation.portfolio import FOLDED_COMPONENTS, OUTSIDE_COMPONENTS

    total = sum(shares.values())
    if not total:
        return "."
    top = max(shares, key=lambda r: shares[r])
    what = "effort" if measure == "hours" else "effort in size points"
    text = f", and {shares[top] / total * 100:.0f}% of the {what} sits in {top}"
    named = {k: v for k, v in shares.items() if k not in (OUTSIDE_COMPONENTS, FOLDED_COMPONENTS)}
    if top not in named and named:
        largest = max(named, key=lambda r: named[r])
        text += (
            f". The largest named component is {largest}, at {named[largest] / total * 100:.0f}%"
        )
    return text + "."


def _places(doc: _Doc, what: str) -> int:
    """How many repositories, or components, the open units sit in."""
    units = [doc.units[u] for p in doc.open for u in p["units"]]
    return len({u.get("component" if what == "component" else "repo") for u in units} - {None})


def _containment(doc: _Doc) -> str:
    """The critical risks found, and where a credential that is no unit is listed.

    A risk with none, or never checked, is not mentioned.
    """
    secrets, advisories = doc.risk("live_secrets")[0], doc.risk("reached_advisories")[0]
    found = [
        *([_plural(secrets, "live credential")] if secrets else []),
        *([_plural(advisories, "reached advisory", "reached advisories")] if advisories else []),
    ]
    if not found:
        return ""
    verb = "needs" if secrets + advisories == 1 else "need"
    text = f"{' and '.join(found)} {verb} containment first."
    if secrets and not any(u["theme"] == "security" for u in doc.units.values()):
        text += " Check the credentials by hand: they are observations, in no work package."
    return text


def _no_work(doc: _Doc) -> str:
    """Why there is no open unit."""
    if not doc.d.get("portfolio"):
        return "No open unit of work: no repository index was read."
    if doc.units:
        return "No open unit of work: every unit was answered or closed."
    counts = (doc.d.get("observations") or {}).get("counts") or {}
    held = sum(counts.values())
    if not held:
        return "No open unit of work: nothing in scope cleared the finding precision table."
    reasons = {k.rsplit(":", 1)[-1].replace("_", " ") for k in counts}
    return (
        f"No open unit of work is sized, which is not a clean bill: {held} finding(s) are "
        f"counted as observations ({', '.join(sorted(reasons))}), listed under Observations. "
        "A kind below the precision bar on this stack is observation-only in this release."
    )


def _weakest_text(doc: _Doc) -> str | None:
    """The file with the lowest health among the units, named by path and component."""
    weakest = doc.weakest()
    if not weakest:
        return None
    unit, health = weakest
    where = (unit.get("locations") or [{}])[0].get("path") or unit["title"]
    if unit.get("component"):
        where += f" (component {unit['component']})"
    if doc.repositories > 1:
        where += f" in {unit['repo']}"
    return f"Of the files to work on, the lowest health is in {where}: {health:.1f} of 10."


def _finding(doc: _Doc) -> str:
    what, measure, shares = _shares(doc)
    if not doc.open:
        return _line(f"{_no_work(doc)} {_containment(doc)}")
    many = {"repository": "repositories"}.get(what)
    units = sum(len(p["units"]) for p in doc.open)
    places = _places(doc, what)
    lines = [f"{_plural(units, 'unit')} of work in {_plural(len(doc.open), 'work package')}"]
    if places:  # none when no open unit belongs to a component
        lines[0] += f" across {_plural(places, what, many)}"
    lines[0] += _share_text(shares, measure)
    weakest = _weakest_text(doc)
    if weakest:
        lines.append(weakest)
    contain = _containment(doc)
    if contain:
        lines.append(contain)
    return _line(" ".join(lines))


def _roadmap_rows(doc: _Doc) -> list[list[str]]:
    rows = []
    for entry in doc.d.get("roadmap") or ():
        pkgs = doc.phase(entry["phase"])
        left = sum(bool(p.get("units")) for p in pkgs)
        rows.append([f"{entry['phase']} {entry['name']}", str(left), doc.effort(pkgs)])
    return rows


def _first_engagement(doc: _Doc) -> list[str]:
    first = [p for p in doc.open if p.get("first_engagement")]
    if not first:
        return []
    later = sorted({p["phase"] for p in first} - {0, 1})
    early = len(later) < len({p["phase"] for p in first})
    top = f"the top of phase {later[0]} by risk and change frequency" if later else ""
    where = (
        "phases 0 and 1" + (f", then {top}" if top else "")
        if early
        else f"phases 0 and 1 hold no work, so {top}"
    )
    names = ", ".join(f"{doc.label(p['id'])} {_line(_title(doc, p))}" for p in first[:5])
    more = f" and {len(first) - 5} more" if len(first) > 5 else ""
    return [
        "",
        f"**Proposed first engagement**: {where}, {_plural(len(first), 'work package')} "
        f"({names}{more}), {doc.effort(first)}. A re-run against this document "
        "(`--baseline`) then shows each of their units as resolved, still open, withdrawn by a mark, or not assessed.",
    ]


def _title(doc: _Doc, pkg: Mapping[str, Any]) -> str:
    """The package title, without its repo suffix in a one-repository document."""
    title = pkg["title"]
    if len(doc.d.get("repos") or ()) == 1:
        title = title.replace(f" ({pkg['repo']})", "")
    return title


def _coverage_line(doc: _Doc) -> str:
    repos = doc.d.get("repos") or []
    indexed = [r for r in repos if r.get("indexed") is not False and not r.get("index_state")]
    text = f"**Coverage**: {len(indexed)} of {_plural(len(repos), 'repository', 'repositories')} indexed."
    caveats = [
        f"{r['repo']}: {r['coverage_caveat']}"
        for r in doc.d.get("portfolio") or ()
        if r.get("coverage_caveat")
    ]
    if caveats:
        text += f" Main gap: {caveats[0]}."
    return _line(text)


def _since_baseline(doc: _Doc) -> list[str]:
    delta = doc.d.get("delta")
    if not delta:
        return []
    counts = delta.get("counts") or {}
    line = (
        f"**Since baseline** (run {delta.get('run')}): "
        f"{counts.get('resolved_verified', 0)} resolved and verified, "
        f"{counts.get('resolved_removed', 0)} removed with their file, "
        f"{counts.get('open', 0)} open, {counts.get('new', 0)} new, "
        f"{counts.get('unknown', 0)} unknown."
    )
    line += (
        " Resolved means the finding is gone from code that changed, or its plan's payoff was"
        " measured. It does not replace the client's own build and regression run."
    )
    if not delta.get("comparable"):
        line += f" Not comparable, so nothing counts as progress: {delta.get('comparable_reason')}."
    return ["", _line(line), *_burn_down(doc, delta), *_kpi_moves(delta)]


def _burn_down(doc: _Doc, delta: Mapping[str, Any]) -> list[str]:
    rows = [r for r in delta.get("packages") or () if r.get("units_resolved")]
    shown = rows[:MAX_PACKAGES]
    if not shown:
        return []

    def resolved(r: Mapping[str, Any]) -> str:
        hours = r.get("hours_resolved")
        if hours:
            return f"{_h(hours[1])} of {_h((r.get('hours_total') or hours)[1])} h"
        return f"{r.get('size_points_resolved', 0)} of {_points(r.get('size_points_total', 0))}"

    table = (
        [doc.label(r["id"]), f"{r['units_resolved']} of {r.get('units_total', 0)}", resolved(r)]
        for r in shown
    )
    return [
        "",
        *_table(["Package", "Units resolved", "Effort resolved"], table),
        *_more(len(rows), len(shown), "package"),
    ]


#: Each delta KPI's name and scale: ``of10`` health, ``share`` a fraction as a
#: percentage, ``pct`` already a percentage, ``count`` a number.
_KPI_SCALES: dict[str, tuple[str, str]] = {
    "health_avg": ("average health", "of10"),
    "health_hotspot": ("hotspot health", "of10"),
    "at_risk_share": ("code at risk", "share"),
    "live_secrets": ("live secrets", "count"),
    "reached_advisories": ("reached advisories", "count"),
    "test_reach_measured_pct": ("line coverage, measured", "pct"),
    "test_reach_inferred_share": ("test reach, inferred", "share"),
    "bus_factor_1_critical": ("critical components one person holds", "count"),
    "dead_lines_high_tier": ("dead-code lines to investigate, high tier", "count"),
}


def _kpi_value(kpi: str, value: Any) -> str:
    scale = _KPI_SCALES.get(kpi, (kpi, "count"))[1]
    if scale == "share":
        return _pct(value)
    if scale == "of10":
        return f"{value:.1f} of 10"
    return f"{value:g}%" if scale == "pct" else _num(value)


def _kpi_moves(delta: Mapping[str, Any]) -> list[str]:
    """KPIs that moved; one read in only one run is listed once, never as a move to n/a."""
    moved = [k for k in delta.get("kpis") or () if k.get("before") != k.get("after")]
    rows = [k for k in moved if k.get("before") is not None and k.get("after") is not None]
    once = [k for k in moved if k not in rows]
    shown = rows[:MAX_PACKAGES]

    def name(k: Mapping[str, Any]) -> str:
        kpi = str(k.get("kpi", ""))
        return _KPI_SCALES.get(kpi, (kpi.replace("_", " "), ""))[0]

    table = (
        [
            k.get("repo"),
            name(k),
            _kpi_value(k["kpi"], k["before"]),
            _kpi_value(k["kpi"], k["after"]),
            "yes" if k.get("comparable") else "no",
        ]
        for k in shown
    )
    out = (
        ["", *_table(["Repository", "KPI", "Before", "After", "Comparable"], table)]
        if shown
        else []
    )
    out += _more(len(rows), len(shown), "KPI move")
    if once:
        listed = ", ".join(f"{k.get('repo')} {name(k)}" for k in once)
        out += ["", _line(f"Not checked in one of the two runs, so not compared: {listed}.")]
    return out


#: Said once, where the terms are first used.
_TERMS = (
    "**Terms.** Health is a file score from 1 to 10, where 10 is best. Hotspots are the "
    "files changed most often, and hotspot health is their health weighted by size. "
    "NLOC counts lines of code without blank lines or comments. CCN (cyclomatic complexity) "
    "counts the paths through a function. Bus factor is the fewest people who together "
    "own over half of a component's files. Test reach and line coverage are percentages "
    "of production files and lines."
)


def _executive(doc: _Doc) -> list[str]:
    return [
        "",
        "## Executive summary",
        "",
        *_kpis(doc),
        *_size_note(doc),
        "",
        _TERMS,
        "",
        f"**What we found.** {_finding(doc)}",
        *_first_engagement(doc),
        "",
        _coverage_line(doc),
        *_since_baseline(doc),
        "",
        "**Roadmap**",
        "",
        *_table(["Phase", "Packages", "Effort"], _roadmap_rows(doc)),
    ]


# ---------------------------------------------------------------------------
# 3. Estate portfolio
# ---------------------------------------------------------------------------


def _backlog_text(doc: _Doc, repo: str) -> str:
    packages = [p for p in doc.open if p["repo"] == repo]
    units = sum(len(p["units"]) for p in packages)
    return (
        f"{_plural(units, 'unit')}, {_plural(len(packages), 'package')}, {doc.effort(packages)}"
        if packages
        else "none"
    )


def _reach_text(reach: Mapping[str, Any] | None) -> str:
    reach = reach or {}
    if reach.get("basis") == "measured" and reach.get("pct") is not None:
        return f"{reach['pct']:g}% measured"
    if reach.get("share") is not None:
        return f"{_pct(reach['share'])} inferred"
    return reach.get("reason") or "n/a"


def _row_risks(risks: Mapping[str, Any]) -> str:
    known = [risks.get(k) for k in ("live_secrets", "reached_advisories")]
    count = str(sum(v or 0 for v in known))
    missing = [n for n, v in zip(("secrets", "advisories"), known, strict=True) if v is None]
    return f"{count} ({' and '.join(missing)} not checked)" if missing else count


def _portfolio_row(doc: _Doc, row: Mapping[str, Any]) -> list[str]:
    health = row.get("health") or {}
    risks = row.get("critical_risks") or {}
    activity = row.get("activity_90d") or {}
    return [
        row["repo"],
        _num(row.get("nloc")),
        " / ".join(_num(health.get(k)) for k in ("avg", "hotspot", "worst")),
        _pct(row.get("at_risk_share")),
        _row_risks(risks),
        _num(risks.get("at_risk_hotspots_fixed")).replace("n/a", "not checked"),
        _reach_text(row.get("test_reach")),
        _num(row.get("bus_factor_1_critical")),
        f"{_num(activity.get('commits'))} / {_num(activity.get('authors'))}",
        _backlog_text(doc, row["repo"]),
        _disposition_text(row),
    ]


def _disposition_text(row: Mapping[str, Any]) -> str:
    """The disposition; a ``leave`` over much code at risk asks for a criticality review."""
    from repowise.core.report.remediation.portfolio import AT_RISK_REVIEW

    disposition = row.get("disposition") or "none"
    share = row.get("at_risk_share")
    if disposition == "leave" and share is not None and share >= AT_RISK_REVIEW:
        return "leave as is (low change activity), review business criticality"
    return disposition


def _quadrant(rows: list[Mapping[str, Any]]) -> list[str]:
    def names(cell: str) -> str:
        """Placed by what was measured; a disposition set otherwise is named beside it."""
        found = []
        for r in rows:
            final = r.get("disposition")
            if r.get("quadrant", final) == cell:
                found.append(r["repo"] if final == cell else f"{r['repo']} (set to {final})")
        return ", ".join(found) or "none"

    from repowise.core.report.remediation.portfolio import HEALTH_LINE

    line = f"{HEALTH_LINE:g} of 10"
    return [
        *_table(
            ["", f"Hotspot health below {line}", f"Hotspot health {line} or above"],
            [
                ["Active", f"Invest: {names('invest')}", f"Maintain: {names('maintain')}"],
                ["Quiet", f"Contain: {names('contain')}", f"Leave: {names('leave')}"],
            ],
        ),
        "",
        "A repository with no scored hotspot is placed by its average health.",
    ]


def _unplaced(rows: list[Mapping[str, Any]]) -> list[str]:
    names = [r["repo"] for r in rows if r.get("quadrant", r.get("disposition")) is None]
    if not names:
        return []
    return ["", _line(f"Not placed, with no history or no health score: {', '.join(names)}.")]


def _heat_map(doc: _Doc) -> list[str]:
    from repowise.core.report.remediation.portfolio import heat_map

    heat = heat_map(doc.d)
    if not heat["rows"]:
        return ["No work package to place."]
    hours = heat["measure"] == "hours"

    def cell(c: Mapping[str, Any]) -> str:
        value = f"{_num(c['value'])} h" if hours else _points(c["value"])
        return f"{value}, {c['level']}"

    rows = [
        [
            row,
            *(
                cell(heat["cells"][row][t]) if t in heat["cells"][row] else ""
                for t in heat["columns"]
            ),
        ]
        for row in heat["rows"]
    ]
    unsized = 0 if hours else doc.unsized(doc.open)
    note = f"In size points, not hours: {_plural(unsized, 'unit')} with no hour estimate."
    return [
        *_table([heat["by"].capitalize(), *heat["columns"]], rows),
        *(["", note] if unsized else []),
    ]


def _portfolio(doc: _Doc) -> list[str]:
    from repowise.core.report.remediation.portfolio import DISPOSITION_NOTE

    rows = list(doc.d.get("portfolio") or ())
    head = [
        "Repository",
        "NLOC",
        "Health of 10 (avg / hotspots / worst)",
        "At risk",
        "Critical risks",
        "At-risk hotspots",
        "Test reach",
        "Bus factor 1 critical",
        "Commits / authors, last 90 indexed days",
        "Backlog",
        "Disposition",
    ]
    return [
        "",
        "## Estate portfolio",
        "",
        *_table(head, (_portfolio_row(doc, r) for r in rows)),
        "",
        "**Disposition quadrant**",
        "",
        *_quadrant(rows),
        *_unplaced(rows),
        "",
        DISPOSITION_NOTE,
        "",
        "**Theme heat map** (effort and the worst risk level in each cell)",
        "",
        *_heat_map(doc),
    ]


# ---------------------------------------------------------------------------
# 4-6. Roadmap, quick wins, work packages
# ---------------------------------------------------------------------------


def _depends(doc: _Doc, pkg: Mapping[str, Any]) -> str:
    deps = pkg.get("depends_on") or []
    closed = {p["id"] for p in doc.packages if not p.get("units")}
    return (
        ", ".join(
            f"{doc.label(d['package'])} ({d['rule'].removeprefix('dep.').replace('_', ' ')}"
            f"{', closed' if d['package'] in closed else ''})"
            for d in deps
        )
        or "none"
    )


def _roadmap(doc: _Doc) -> list[str]:
    out = ["", "## Remediation roadmap"]
    for entry in doc.d.get("roadmap") or ():
        pkgs = doc.phase(entry["phase"])
        effort = f" ({doc.effort(pkgs)})" if pkgs else ""
        out += ["", f"### Phase {entry['phase']}: {entry['name']}{effort}", ""]
        if not pkgs:
            out.append("No work in this phase.")
            continue
        shown = pkgs[:MAX_PACKAGES]
        out += _table(
            ["Package", "Title", "Effort", "Depends on"],
            (
                [doc.label(p["id"]), _title(doc, p), doc.effort([p]), _depends(doc, p)]
                for p in shown
            ),
        )
        out += _more(len(pkgs), len(shown), "package")
    return out


def _tests_text(unit: Mapping[str, Any]) -> str:
    tests = unit.get("tests") or {}
    reaching = tests.get("reaching") or []
    if reaching:
        return f"{_plural(len(reaching), 'test file')}: {', '.join(reaching[:3])}"
    if unit.get("safe_to_delete"):
        return "safe to delete"
    counted = (unit.get("facts") or {}).get("reaching_tests")
    if counted:
        return _plural(counted, "test file")
    nearest = tests.get("nearest_test_file")
    if nearest:
        return f"none reaching, nearest test file {nearest}"
    return _NO_TEST_FILE.get(tests.get("basis"), "none reaching")


#: What a unit with no named test file says, by how its tests were looked up.
_NO_TEST_FILE = {
    "measured": "see the coverage report, which names no test file",
    "unknown": "not looked up",
}


def _quick_wins(doc: _Doc) -> list[str]:
    wins = [doc.units[u] for u in doc.d.get("quick_wins") or () if u in doc.units]
    out = ["", "## Quick wins", ""]
    if not wins:
        return [
            *out,
            "No unit qualifies: small, high confidence, local and tested or safe to delete.",
        ]
    return out + _table(
        ["Unit", "What", "Where", "First step", "Tests to run"],
        (
            [
                u["id"],
                u["title"],
                _location(u),
                u.get("first_step") or "see the unit",
                _tests_text(u),
            ]
            for u in wins
        ),
    )


def _unit_rows(doc: _Doc, pkg: Mapping[str, Any]) -> list[str]:
    ids = pkg.get("units") or []
    shown = [doc.units[u] for u in ids[:MAX_UNITS_PER_PACKAGE] if u in doc.units]
    rows = []
    for u in shown:
        size = u.get("size") or {}
        driver = f"{size.get('value')} {str(size.get('driver', '')).replace('_', ' ')}"
        # In hours the bucket (from lines) would contradict the hours, so it is left out.
        row = [u["id"], u["title"], _location(u)]
        rows.append(
            [*row, _hours(_unit_hours(u)) or "no estimate"]
            if doc.in_hours
            else [*row, f"{size.get('bucket')} ({driver})"]
        )
    return [
        *_table(["Unit", "What", "Where", "Hours" if doc.in_hours else "Size"], rows),
        *_more(len(ids), len(shown), "unit"),
    ]


def _package_tests(doc: _Doc, pkg: Mapping[str, Any]) -> str:
    tests = pkg.get("protecting_tests") or {}
    count = tests.get("reaching") or 0
    bases = {(doc.units[u].get("tests") or {}).get("basis") for u in pkg["units"]}
    if tests.get("top_files"):
        text = f"{_plural(count, 'test file')} {'reaches' if count == 1 else 'reach'} these files"
    elif count:  # a count per unit, with no file to tell which tests are shared
        text = f"at least {_plural(count, 'test file')} {'reaches' if count == 1 else 'reach'} these files"
    elif "measured" in bases:
        text = "measured by the coverage report, which names no test file"
    elif bases & {"graph", "none"}:  # looked up, and nothing found
        text = "0 test files reach these units"
    else:
        text = "not looked up"
    if tests.get("top_files"):
        text += f" ({', '.join(tests['top_files'][:3])})"
    if count:
        # Reach is read per file: a test that reaches the file may not run this function.
        text += ". File-level reach, so pin the changed functions with their own tests first"
    if tests.get("missing"):
        text += f". Missing: {', '.join(tests['missing'][:5])}, characterization tests first"
    return _line(text + ".")


def _priority_text(pkg: Mapping[str, Any]) -> str | None:
    prio = pkg.get("priority")
    if not prio:
        return None
    return (
        f"**Order in phase**: value {prio.get('value', 0)} (1, plus one each for a hotspot, "
        "bug fixes in 6 months, and security or dependency work), "
        f"{_plural(prio.get('bug_fixes_6m', 0), 'bug-fix commit')} in 6 months and "
        f"{_plural(prio.get('commits_90d', 0), 'commit')} in 90 days over its files."
    )


def _card_head(doc: _Doc, pkg: Mapping[str, Any]) -> list[str]:
    owner = f" · owner team {_line(pkg['owner_team'])}" if pkg.get("owner_team") else ""
    first = " · proposed first engagement" if pkg.get("first_engagement") else ""
    prio = _priority_text(pkg)
    out = [
        "",
        f"### {doc.label(pkg['id'])} · {_line(_title(doc, pkg))} · Phase {pkg['phase']}",
        "",
        f"`{pkg['id']}`{owner}{first}",
        "",
        f"**Scope.** {_line(pkg.get('scope') or '')}",
    ]
    if pkg.get("unsplittable"):
        out += ["", "One unit over the package limit: it cannot split further, plan it in stages."]
    return [*out, *(["", prio] if prio and pkg.get("units") else [])]


def _files_line(pkg: Mapping[str, Any]) -> list[str]:
    files = pkg.get("files") or []
    shown = files[:MAX_UNITS_PER_PACKAGE]
    if not shown:
        return []
    text = ", ".join(
        f"{f['path']} ({', '.join(f.get('functions') or []) or 'whole file'})"
        for f in shown
        if f.get("path")
    )
    if not text:  # knowledge units name components, which the scope lists
        return []
    left = len(files) - len(shown)
    tail = f", and {_plural(left, 'more file')}" if left > 0 else ""
    return ["", _line(f"**Files**: {text}{tail}.")]


def _effort_lines(doc: _Doc, pkg: Mapping[str, Any]) -> list[str]:
    breakdown = (pkg.get("effort") or {}).get("breakdown") or {}
    shown = {k: v for k, v in breakdown.items() if k != "units"}
    lines = ["", f"**Effort**: {doc.effort([pkg])}"]
    if shown:
        lines += ["", _line(f"Breakdown: {_value(shown)}.")]
    return [*lines, "", *_unit_rows(doc, pkg)]


def _card_tail(doc: _Doc, pkg: Mapping[str, Any]) -> list[str]:
    plans = pkg.get("agent_plans") or {}
    risks = pkg.get("risk_if_not_done") or ["No risk evidence recorded."]
    out = [
        "",
        "**Risk if not done**",
        *(f"- {_line(r)}" for r in risks),
        "",
        f"**Depends on**: {_depends(doc, pkg)}",
        *_coordinate_lines(doc, pkg),
        "",
        f"**Tests that protect it**: {_package_tests(doc, pkg)}",
        "",
        f"**Agent-executable plans**: {len(plans.get('units') or [])} of "
        f"{len(pkg.get('units') or [])} units ({_pct(plans.get('share'))} of the units' own effort).",
        "",
        "**Done when**:",
        *(f"- {_line(a)}" for a in pkg.get("acceptance") or ()),
    ]
    override = pkg.get("phase_override")
    if override:
        out += [
            "",
            f"Phase set by the sizing profile: computed {override['computed']}, "
            f"asked {override['requested']}.",
        ]
    return out


def _coordinate_lines(doc: _Doc, pkg: Mapping[str, Any]) -> list[str]:
    linked = pkg.get("coordinate_with") or []
    if not linked:
        return []
    text = "; ".join(f"{doc.label(c['package'])} ({c['reason']})" for c in linked)
    return ["", _line(f"**Schedule alongside**: {text}.")]


def _first_steps(doc: _Doc, pkg: Mapping[str, Any]) -> list[str]:
    ids = [u for u in (pkg.get("units") or [])[:MAX_UNITS_PER_PACKAGE] if u in doc.units]
    steps = [(u, doc.units[u].get("first_step")) for u in ids]
    steps = [(u, step) for u, step in steps if step]
    if not steps:
        return []
    return ["", "**First steps**", *(f"- `{u}`: {_line(step)}" for u, step in steps)]


def _package_card(doc: _Doc, pkg: Mapping[str, Any]) -> list[str]:
    if not pkg.get("units"):
        return _card_head(doc, pkg)  # closed: the scope line says so
    return [
        *_card_head(doc, pkg),
        *_files_line(pkg),
        *_effort_lines(doc, pkg),
        *_first_steps(doc, pkg),
        *_card_tail(doc, pkg),
    ]


def _packages(doc: _Doc) -> list[str]:
    out = ["", "## Work packages"]
    if not doc.packages:
        return [*out, "", "No work package."]
    for pkg in doc.packages[:MAX_PACKAGES]:
        out += _package_card(doc, pkg)
    return out + _more(len(doc.packages), min(len(doc.packages), MAX_PACKAGES), "work package")


# ---------------------------------------------------------------------------
# 7-10. Per repo, observations, coverage, method
# ---------------------------------------------------------------------------


#: Checks whose 0-10 score is a percentage everywhere else in the document.
_PERCENT_CHECKS = ("test-reach", "line-coverage")


def _one_scale(section: Mapping[str, Any], one_repo: bool) -> dict[str, Any]:
    """The section as this document prints it: reach and coverage as a percentage
    (never a score of 10), and no repository suffix in a single-repo document."""
    checks = []
    for c in section["checks"]:
        if c["name"].split(":")[0] in _PERCENT_CHECKS and c.get("score") not in (None, -1):
            c = {**c, "score": None, "reason": f"{c['score'] * 10:.0f}%: {c['reason']}"}
        checks.append(c)
    return {**section, "checks": checks, **({"repo": None} if one_repo else {})}


def _per_repo(doc: _Doc) -> list[str]:
    sections = doc.d.get("sections") or []
    out = ["", "## Per repository"]
    if not sections:
        return [*out, "", "This document carries no per-repository section."]
    for section in sections:
        out += section_markdown(_one_scale(section, doc.repositories == 1), level=3)
    return out


def _observations(doc: _Doc) -> list[str]:
    obs = doc.d.get("observations") or {}
    rows = []
    for key, count in sorted((obs.get("counts") or {}).items()):
        theme, _, rest = key.partition(":")
        kind, _, reason = rest.partition(":")
        rows.append([theme, kind, reason.replace("_", " "), str(count)])
    out = [
        "",
        "## Observations, not sized",
        "",
        "Counted, not sized: the kind is below the precision bar on this stack, the language "
        "is in preview, the dead code is in a review tier, or coverage is only estimated.",
        "",
        *(_table(["Theme", "Kind", "Reason", "Count"], rows) if rows else ["None."]),
    ]
    items = obs.get("items") or []
    if items:
        shown = items[:MAX_OBSERVATION_ITEMS]
        out += [
            "",
            *_table(
                ["Theme", "Kind", "Reason", "Where"],
                (
                    [
                        i.get("theme"),
                        i.get("kind"),
                        i.get("reason"),
                        i.get("path") or i.get("title") or "",
                    ]
                    for i in shown
                ),
            ),
            *_more(len(items), len(shown), "observation"),
        ]
    return out


def _coverage(doc: _Doc) -> list[str]:
    out = [
        "",
        "## What the analysis could not see",
        "",
        "Silence is not health: these are the limits of the evidence behind the backlog.",
    ]
    per_repo = (doc.d.get("coverage") or {}).get("repos") or {}
    for repo, facts in per_repo.items():
        out += ["", f"### {_line(repo)}", ""]
        out += [f"- {k.replace('_', ' ')}: {_line(_value(v))}" for k, v in (facts or {}).items()]
    if not per_repo:
        out += ["", "The document records no coverage block."]
    return out


def _precision(doc: _Doc) -> list[str]:
    table = doc.d.get("finding_precision") or {}
    bar = table.get("bar") or {}
    rows = table.get("rows_used") or table.get("rows") or []
    out = [
        "",
        "### Finding precision table in force",
        "",
        _line(
            f"Version {table.get('version', 'unknown')} ({table.get('source', 'bundled')}). "
            f"A kind is sized on a language family only at "
            f"{_pct(bar.get('precision', 0.95))} precision or more on at least "
            f"{bar.get('n', 50)} labelled findings. A row marked "
            "measured or policy is sized without a sample: test coverage, ownership and "
            "profiled hotspots are counted facts. Everything else is an observation."
        ),
    ]
    if rows:
        keys = list(dict.fromkeys(k for r in rows for k in r))
        out += ["", *_table(keys, ([_value(r.get(k)) for k in keys] for r in rows))]
    return out


def _method(doc: _Doc) -> list[str]:
    sizing = doc.d.get("sizing") or {}
    profile = sizing.get("profile") or {}
    values = sizing.get("values") or {}
    return [
        "",
        "## Method appendix",
        "",
        "### Unit rules",
        "",
        "A unit is one piece of work read from stored findings: production code only (by code "
        "origin, a provider key in any file), confidence high or medium, and a kind the "
        "finding precision table sizes for its language. Units group into work packages by "
        "repository, component and theme. A unit a reviewer marked false positive or "
        "acknowledged leaves the scope and stays counted. Complexity units come from the Fix "
        "first queue, which names the lead function of each file: further complex functions "
        "in a file already listed are not sized here, and the file's package is where they "
        "are found. Tests reach a file, not a function, and only tests the index reads "
        "count: integration and end-to-end suites outside it are not seen. Dead code is a "
        "list of candidates to review, not confirmed: dependency injection, views and "
        "reflection give false positives.",
        *_precision(doc),
        "",
        "### Effort model",
        "",
        f"- Sizer: {_line(sizing.get('sizer'))}",
        f"- Profile: {_line(profile.get('name'))}, sha256 {profile.get('sha256') or 'n/a'}",
        f"- Calibration: {_line(profile.get('calibration'))}",
        *(f"- {k.replace('_', ' ')}: {_line(_value(v))}" for k, v in values.items()),
        "",
        "### Bases",
        "",
        "- measured: counted from the code, its history or an ingested report.",
        "- inferred: derived from the code graph or a pattern, sized only where the finding "
        "precision table clears it.",
        *_dispositions_method(),
        "",
        _line(doc.d.get("notice") or _OWNERS_NOTE),
    ]


def _dispositions_method() -> list[str]:
    from repowise.core.report.remediation.portfolio import (
        ACTIVE_FLOOR,
        AT_RISK_REVIEW,
        HEALTH_LINE,
    )

    return [
        "",
        "### Dispositions",
        "",
        "A repository is active when its commits in the last 90 indexed days reach the estate "
        f"median, and never fewer than {ACTIVE_FLOOR} (one a week). Its health is hotspot "
        f"health, or average health with no scored hotspot, and below {HEALTH_LINE:g} of 10 "
        "is low. Active and low is invest, active and healthy maintain, quiet and low contain, "
        "quiet and healthy leave. A repository with nothing in its backlog is never invest. A "
        f"leave with {AT_RISK_REVIEW * 100:.0f}% or more of its scored code at risk asks for a "
        "review of its business criticality.",
    ]


def render_markdown(document: dict[str, Any], options: RenderOptions | None = None) -> str:
    """The document as Markdown, in the order of the spec's document structure."""
    doc = _Doc(document)
    lines = [
        *_cover(doc),
        *_executive(doc),
        *_portfolio(doc),
        *_roadmap(doc),
        *_quick_wins(doc),
        *_packages(doc),
        *_per_repo(doc),
        *_observations(doc),
        *_coverage(doc),
        *_method(doc),
        "",
        f"_{generator_line(document)}_",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------

CSV_COLUMNS = (
    "record",
    "id",
    "package",
    "repo",
    "component",
    "theme",
    "kind",
    "title",
    "phase",
    "basis",
    "confidence",
    "status",
    "size_bucket",
    "size_driver",
    "size_value",
    "size_points",
    "hours_lo",
    "hours_point",
    "hours_hi",
    "path",
    "symbol",
    "first_step",
    "depends_on",
    "units_without_hours",
    "line_start",
    "acceptance",
)


def _hours_cells(hours: list[float] | None) -> list[Any]:
    return list(hours) if hours else [None, None, None]


def _unit_csv(unit: Mapping[str, Any], pkg: Mapping[str, Any] | None) -> list[Any]:
    size = unit.get("size") or {}
    loc = (unit.get("locations") or [{}])[0]
    return [
        "unit",
        unit["id"],
        pkg["id"] if pkg else None,
        unit["repo"],
        unit.get("component"),
        unit["theme"],
        unit["kind"],
        unit["title"],
        pkg["phase"] if pkg else None,
        unit.get("basis"),
        unit.get("confidence"),
        unit.get("status"),
        size.get("bucket"),
        size.get("driver"),
        size.get("value"),
        EFFORT_WEIGHT.get(size.get("bucket"), None),
        *_hours_cells((unit.get("effort") or {}).get("hours")),
        loc.get("path"),
        loc.get("symbol"),
        unit.get("first_step"),
        None,
        None,
        loc.get("line_start"),
        None,
    ]


def _package_csv(doc: _Doc, pkg: Mapping[str, Any]) -> list[Any]:
    effort = pkg.get("effort") or {}
    return [
        "package",
        pkg["id"],
        None,
        pkg["repo"],
        pkg.get("component"),
        pkg["theme"],
        None,
        pkg["title"],
        pkg["phase"],
        None,
        None,
        "open" if pkg.get("units") else "closed",
        None,
        None,
        None,
        effort.get("size_points"),
        *_hours_cells(effort.get("hours")),
        None,
        None,
        None,
        " ".join(d["package"] for d in pkg.get("depends_on") or ()),
        doc.unsized([pkg]) if doc.in_hours else None,
        None,
        "; ".join(pkg.get("acceptance") or ()),
    ]


def render_csv(document: dict[str, Any], options: RenderOptions | None = None) -> str:
    """One row per package, then one per unit with the package that holds it."""
    packages = document.get("packages") or []
    holder = {u: p for p in packages for u in p.get("units") or ()}
    doc = _Doc(document)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for pkg in packages:
        writer.writerow(spreadsheet_cell(v) for v in _package_csv(doc, pkg))
    for unit in document.get("units") or ():
        writer.writerow(spreadsheet_cell(v) for v in _unit_csv(unit, holder.get(unit["id"])))
    return buf.getvalue()


def _json(document: dict[str, Any], options: RenderOptions | None = None) -> str:
    return render_json(document)


remediation_renderers.register("json", _json, default=True)
remediation_renderers.register("markdown", render_markdown)
remediation_renderers.register("csv", render_csv)

__all__ = ["CSV_COLUMNS", "generator_line", "render_csv", "render_markdown"]
