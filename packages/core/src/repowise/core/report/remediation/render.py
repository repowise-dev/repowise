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


def _effort(packages: list[Mapping[str, Any]]) -> str:
    points = sum((p.get("effort") or {}).get("size_points") or 0 for p in packages)
    return _hours(_sum_hours(packages)) or _points(points)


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
        ["", f"... and {_plural(left, what)} more, listed in the JSON document."]
        if left > 0
        else []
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

    def phase(self, phase: int) -> list[Mapping[str, Any]]:
        return [p for p in self.packages if p["phase"] == phase]

    def critical(self) -> dict[str, int]:
        out = {"live_secrets": 0, "reached_advisories": 0, "at_risk_hotspots_fixed": 0}
        for row in self.d.get("portfolio") or ():
            for key, value in (row.get("critical_risks") or {}).items():
                out[key] = out.get(key, 0) + int(value or 0)
        return out

    def at_risk_share(self) -> float | None:
        rows = [r for r in self.d.get("portfolio") or () if r.get("at_risk_share") is not None]
        nloc = sum(r.get("nloc") or 0 for r in rows)
        return sum(r["at_risk_share"] * (r.get("nloc") or 0) for r in rows) / nloc if nloc else None

    def label(self, package_id: str) -> str:
        return self.labels.get(package_id, package_id)


def _location(unit: Mapping[str, Any]) -> str:
    loc = (unit.get("locations") or [{}])[0]
    where = loc.get("path") or ""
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


def _kpis(doc: _Doc) -> list[str]:
    critical = doc.critical()
    wins = doc.d.get("quick_wins") or []
    phases = {p["phase"] for p in doc.packages}
    head = ["Sold backlog", "Work packages", "Quick wins", "Critical risks open", "Code at risk"]
    return _table(
        head,
        [
            [
                _effort(doc.packages),
                str(len(doc.packages)),
                str(len(wins)),
                str(sum(critical.values())),
                _pct(doc.at_risk_share()),
            ],
            [
                _plural(len(doc.units), "unit") + " of work",
                f"across {_plural(len(phases), 'phase')}",
                "small, safe first changes",
                f"{_plural(critical['live_secrets'], 'live secret')}, "
                f"{_plural(critical['reached_advisories'], 'reached advisory', 'reached advisories')}, "
                f"{_plural(critical['at_risk_hotspots_fixed'], 'at-risk hotspot')}",
                '"Needs work" or "At risk", production NLOC',
            ],
        ],
    )


def _weight(pkg: Mapping[str, Any]) -> float:
    effort = pkg.get("effort") or {}
    return (effort.get("hours") or [0, 0, 0])[1] or effort.get("size_points") or 0


def _finding(doc: _Doc) -> str:
    by_repo: dict[str, float] = {}
    for pkg in doc.packages:
        by_repo[pkg["repo"]] = by_repo.get(pkg["repo"], 0) + _weight(pkg)
    total = sum(by_repo.values())
    if not total:
        return "No sold units: nothing in scope cleared the finding precision table."
    top = max(by_repo, key=lambda r: by_repo[r])
    lines = [
        f"{_plural(len(doc.units), 'unit')} of work in {_plural(len(doc.packages), 'work package')} "
        f"across {_plural(len(by_repo), 'repository', 'repositories')}, and "
        f"{by_repo[top] / total * 100:.0f}% of the effort sits in {top}."
    ]
    lead = next((p for p in doc.phase(2) if p.get("risk_if_not_done")), None)
    if lead:
        lines.append(
            f"The highest defect risk is in {lead['title']}: {lead['risk_if_not_done'][0]}."
        )
    critical = doc.critical()
    if critical["live_secrets"] or critical["reached_advisories"]:
        lines.append(
            f"{_plural(critical['live_secrets'], 'live credential')} and "
            f"{_plural(critical['reached_advisories'], 'reached vulnerable package')} "
            "need containment first."
        )
    return _line(" ".join(lines))


def _roadmap_rows(doc: _Doc) -> list[list[str]]:
    rows = []
    for entry in doc.d.get("roadmap") or ():
        pkgs = doc.phase(entry["phase"])
        effort = _hours(entry.get("hours")) or _points(entry.get("size_points", 0))
        rows.append([f"{entry['phase']} {entry['name']}", str(len(pkgs)), effort])
    return rows


def _first_engagement(doc: _Doc) -> list[str]:
    first = doc.phase(0) + doc.phase(1)
    if not first:
        return []
    return [
        "",
        f"**Proposed first engagement**: phases 0 and 1, {_plural(len(first), 'work package')}, "
        f"{_effort(first)}. The re-run after it (`--baseline` this document) shows each of "
        "their units closed or still open.",
    ]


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


def _kpi_moves(delta: Mapping[str, Any]) -> list[str]:
    rows = [k for k in delta.get("kpis") or () if k.get("before") != k.get("after")]
    shown = rows[:MAX_PACKAGES]
    if not shown:
        return []
    table = (
        [
            k.get("repo"),
            str(k.get("kpi", "")).replace("_", " "),
            _num(k.get("before")),
            _num(k.get("after")),
            "yes" if k.get("comparable") else "no",
        ]
        for k in shown
    )
    return [
        "",
        *_table(["Repository", "KPI", "Before", "After", "Comparable"], table),
        *_more(len(rows), len(shown), "KPI move"),
    ]


def _executive(doc: _Doc) -> list[str]:
    return [
        "",
        "## Executive summary",
        "",
        *_kpis(doc),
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


def _backlog_text(backlog: Mapping[str, Any] | None) -> str:
    backlog = backlog or {}
    effort = _hours(backlog.get("hours")) or _points(backlog.get("size_points", 0))
    units = _plural(backlog.get("units", 0), "unit")
    return f"{units}, {_plural(backlog.get('packages', 0), 'package')}, {effort}"


def _reach_text(reach: Mapping[str, Any] | None) -> str:
    reach = reach or {}
    if reach.get("basis") == "measured" and reach.get("pct") is not None:
        return f"{reach['pct']:g}% measured"
    if reach.get("share") is not None:
        return f"{_pct(reach['share'])} inferred"
    return "n/a"


def _portfolio_row(row: Mapping[str, Any]) -> list[str]:
    health = row.get("health") or {}
    activity = row.get("activity_90d") or {}
    return [
        row["repo"],
        _num(row.get("nloc")),
        " / ".join(_num(health.get(k)) for k in ("avg", "hotspot", "worst")),
        _pct(row.get("at_risk_share")),
        str(sum((row.get("critical_risks") or {}).values())),
        _reach_text(row.get("test_reach")),
        _num(row.get("bus_factor_1_critical")),
        f"{_num(activity.get('commits'))} / {_num(activity.get('authors'))}",
        _backlog_text(row.get("backlog")),
        row.get("disposition") or "none",
    ]


def _quadrant(rows: list[Mapping[str, Any]]) -> list[str]:
    def names(disposition: str) -> str:
        return ", ".join(r["repo"] for r in rows if r.get("disposition") == disposition) or "none"

    from repowise.core.report.remediation.portfolio import HEALTH_LINE

    return _table(
        ["", f"Health below {HEALTH_LINE:g}", f"Health {HEALTH_LINE:g} or above"],
        [
            ["Active", f"Invest: {names('invest')}", f"Maintain: {names('maintain')}"],
            ["Quiet", f"Contain: {names('contain')}", f"Leave: {names('leave')}"],
        ],
    )


def _heat_map(document: Mapping[str, Any]) -> list[str]:
    from repowise.core.report.remediation.portfolio import heat_map

    heat = heat_map(document)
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
    return _table([heat["by"].capitalize(), *heat["columns"]], rows)


def _portfolio(doc: _Doc) -> list[str]:
    from repowise.core.report.remediation.portfolio import DISPOSITION_NOTE

    rows = list(doc.d.get("portfolio") or ())
    head = [
        "Repository",
        "NLOC",
        "Health (avg / hotspots / worst)",
        "At risk",
        "Critical risks",
        "Test reach",
        "Bus factor 1 critical",
        "90-day commits / authors",
        "Backlog",
        "Disposition",
    ]
    return [
        "",
        "## Estate portfolio",
        "",
        *_table(head, (_portfolio_row(r) for r in rows)),
        "",
        "**Disposition quadrant**",
        "",
        *_quadrant(rows),
        "",
        DISPOSITION_NOTE,
        "",
        "**Theme heat map** (effort and the worst risk level in each cell)",
        "",
        *_heat_map(doc.d),
    ]


# ---------------------------------------------------------------------------
# 4-6. Roadmap, quick wins, work packages
# ---------------------------------------------------------------------------


def _depends(doc: _Doc, pkg: Mapping[str, Any]) -> str:
    deps = pkg.get("depends_on") or []
    return ", ".join(f"{doc.label(d['package'])} ({d['rule']})" for d in deps) or "none"


def _roadmap(doc: _Doc) -> list[str]:
    out = ["", "## Remediation roadmap"]
    for entry in doc.d.get("roadmap") or ():
        pkgs = doc.phase(entry["phase"])
        effort = _hours(entry.get("hours")) or _points(entry.get("size_points", 0))
        out += ["", f"### Phase {entry['phase']}: {entry['name']} ({effort})", ""]
        if not pkgs:
            out.append("No package.")
            continue
        shown = pkgs[:MAX_PACKAGES]
        out += _table(
            ["Package", "Title", "Effort", "Depends on"],
            ([doc.label(p["id"]), p["title"], _effort([p]), _depends(doc, p)] for p in shown),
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
    nearest = tests.get("nearest_test_file")
    return f"none reaching, nearest test file {nearest}" if nearest else "none reaching"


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
        hours = _hours((u.get("effort") or {}).get("hours")) or "n/a"
        driver = f"{size.get('value')} {str(size.get('driver', '')).replace('_', ' ')}"
        rows.append([u["id"], u["title"], _location(u), f"{size.get('bucket')} ({driver})", hours])
    return [
        *_table(["Unit", "What", "Where", "Size", "Hours"], rows),
        *_more(len(ids), len(shown), "unit"),
    ]


def _package_tests(pkg: Mapping[str, Any]) -> str:
    tests = pkg.get("protecting_tests") or {}
    text = f"{_plural(tests.get('reaching', 0), 'test file')} reach these units"
    if tests.get("top_files"):
        text += f" ({', '.join(tests['top_files'][:3])})"
    if tests.get("missing"):
        text += f". Missing: {', '.join(tests['missing'][:5])}, characterization tests first"
    return _line(text + ".")


def _card_head(doc: _Doc, pkg: Mapping[str, Any]) -> list[str]:
    owner = f" · owner team {_line(pkg['owner_team'])}" if pkg.get("owner_team") else ""
    return [
        "",
        f"### {doc.label(pkg['id'])} · {_line(pkg['title'])} · Phase {pkg['phase']}",
        "",
        f"`{pkg['id']}`{owner}",
        "",
        f"**Scope.** {_line(pkg.get('scope') or '')}",
    ]


def _files_line(pkg: Mapping[str, Any]) -> list[str]:
    files = pkg.get("files") or []
    shown = files[:MAX_UNITS_PER_PACKAGE]
    if not shown:
        return []
    text = ", ".join(
        f"{f['path']} ({', '.join(f.get('functions') or []) or 'whole file'})" for f in shown
    )
    left = len(files) - len(shown)
    tail = f", and {_plural(left, 'more file')}" if left > 0 else ""
    return ["", _line(f"**Files**: {text}{tail}.")]


def _effort_lines(doc: _Doc, pkg: Mapping[str, Any]) -> list[str]:
    breakdown = (pkg.get("effort") or {}).get("breakdown") or {}
    shown = {k: v for k, v in breakdown.items() if k != "units"}
    lines = ["", f"**Effort**: {_effort([pkg])}"]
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
        "",
        f"**Tests that protect it**: {_package_tests(pkg)}",
        "",
        f"**Agent-executable plans**: {len(plans.get('units') or [])} of "
        f"{len(pkg.get('units') or [])} units ({_pct(plans.get('share'))} of the effort).",
        "",
        "**Done when** (checked by the next run):",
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


def _package_card(doc: _Doc, pkg: Mapping[str, Any]) -> list[str]:
    return [
        *_card_head(doc, pkg),
        *_files_line(pkg),
        *_effort_lines(doc, pkg),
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


def _per_repo(doc: _Doc) -> list[str]:
    sections = doc.d.get("sections") or []
    out = ["", "## Per repository"]
    if not sections:
        return [*out, "", "This document carries no per-repository section."]
    for section in sections:
        out += section_markdown(section, level=3)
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
            f"An inferred kind is sized on a language family only at "
            f"{_pct(bar.get('precision', 0.95))} precision or more on at least "
            f"{bar.get('n', 50)} labelled findings. Measured facts are sized wherever "
            "they are computed. Everything else is an observation."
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
        "origin, a leaked provider key in any file), confidence high or medium, and a kind the "
        "finding precision table sizes for its language. Units group into work packages by "
        "repository, component and theme. A unit a reviewer marked false positive or "
        "acknowledged leaves the sold scope and stays counted.",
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
        "",
        f"{_line(doc.d.get('notice') or '')} {_OWNERS_NOTE}",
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
        None,
        *_hours_cells((unit.get("effort") or {}).get("hours")),
        loc.get("path"),
        loc.get("symbol"),
        unit.get("first_step"),
        None,
    ]


def _package_csv(pkg: Mapping[str, Any]) -> list[Any]:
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
        None,
        None,
        None,
        None,
        effort.get("size_points"),
        *_hours_cells(effort.get("hours")),
        None,
        None,
        None,
        " ".join(d["package"] for d in pkg.get("depends_on") or ()),
    ]


def render_csv(document: dict[str, Any], options: RenderOptions | None = None) -> str:
    """One row per package, then one per unit with the package that holds it."""
    packages = document.get("packages") or []
    holder = {u: p for p in packages for u in p.get("units") or ()}
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for pkg in packages:
        writer.writerow(spreadsheet_cell(v) for v in _package_csv(pkg))
    for unit in document.get("units") or ():
        writer.writerow(spreadsheet_cell(v) for v in _unit_csv(unit, holder.get(unit["id"])))
    return buf.getvalue()


def _json(document: dict[str, Any], options: RenderOptions | None = None) -> str:
    return render_json(document)


remediation_renderers.register("json", _json, default=True)
remediation_renderers.register("markdown", render_markdown)
remediation_renderers.register("csv", render_csv)

__all__ = ["CSV_COLUMNS", "generator_line", "render_csv", "render_markdown"]
