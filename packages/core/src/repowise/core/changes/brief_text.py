"""The "since you looked" briefing as plain text, for any surface that prints it.

The CLI prints these lines as they are. A surface that sends them elsewhere (an
email, a chat message) passes *href* to turn change refs, components and files
into links: ``href(kind, item)`` gets ``"change"`` with a change (theme change
or might-break row), ``"component"`` with a theme, or ``"file"`` with a
might-break row, and returns an absolute URL or ``None`` for plain text.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from repowise.core.changes.briefing import (
    _CITATION,
    coverage_line,
    no_breaks,
    shape_line,
    signals_text,
)
from repowise.core.changes.structure import UNCERTAIN
from repowise.core.ci.markdown import plural

#: ``href(kind, item) -> url | None``.
Href = Callable[[str, Mapping[str, Any]], str | None]

#: Components named with their share of the breaking rows.
GROUPS_NAMED = 5
#: Changes named beside each story.
STORY_REFS = 5


def _link(text: str, kind: str, item: Mapping[str, Any], href: Href | None) -> str:
    url = href(kind, item) if href else None
    return _md_link(text, url) if url else text


def _md_link(text: str, url: str) -> str:
    """``[text](url)`` that a bracket in a file name or a parenthesis in a URL cannot break."""
    label = text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
    return f"[{label}]({url.replace('(', '%28').replace(')', '%29').replace(' ', '%20')})"


def _ref(item: Mapping[str, Any], href: Href | None) -> str:
    """A change as its forge names it, its id for a row stored before refs."""
    ref = (item.get("ref") or item.get("id") or item.get("change_id") or "")[:19]
    return _link(ref, "change", item, href)


def theme_lines(themes: list[dict], plain: bool, href: Href | None = None) -> list[str]:
    lines = []
    for i, t in enumerate(themes, 1):
        name = _link(t["title"] or t["component"], "component", t, href)
        lines.append(f"{i}. {name}: {signals_text(t['signals'])}")
        for c in t["changes"]:
            # Plain reads the summary's headline where there is one.
            text = (c["headline"] or c["title"]) if plain else c["title"]
            lines.append(f"     {_ref(c, href)}  {text}")
    return lines


def story_lines(stories: list[dict], href: Href | None = None) -> list[str]:
    lines = []
    for s in stories:
        refs = ", ".join(_ref(c, href) for c in s["changes"][:STORY_REFS])
        more = s["change_count"] - STORY_REFS
        rest = f" and {more} more" if more > 0 else ""
        lines.append(f"  {s['title']}: {s['why'].rstrip('.')} ({refs}{rest})")
    return ["Main stories:", *lines] if lines else []


def break_lines(
    rows: list[dict], href: Href | None = None, coverage: dict | None = None
) -> list[str]:
    lines = ["Might break for you:"]
    for r in rows:
        # A row the comparison could not confirm is said as possible, as the web
        # says it, removals too, with the reason it is in doubt.
        removed = r.get("change") == "removed"
        if r.get("certainty") == UNCERTAIN:
            what = f": {'possible removal' if removed else 'possible change'}, not confirmed"
        else:
            what = " removed" if removed else " changed incompatibly"
        why = f" ({r['reason']})" if r.get("reason") else ""
        name = r.get("qualified") or r.get("symbol")
        path = _link(str(r.get("path")), "file", r, href)
        lines.append(f"     {_ref(r, href)}  {name} in {path}{what}{why}")
    return lines if rows else [*lines, f"     {no_breaks(coverage)}"]


def break_groups_line(groups: list[dict]) -> str:
    """``ui 364, core 40 and 25 in 6 more``."""
    named = ", ".join(f"{g['component']} {g['count']}" for g in groups[:GROUPS_NAMED])
    if rest := groups[GROUPS_NAMED:]:
        named += f" and {sum(g['count'] for g in rest)} in {len(rest)} more"
    return named


def coverage_lines(coverage: dict) -> list[str]:
    """What the shape and break lines above did not read yet, as the web briefing says it.

    Without these a window whose structure is still to read prints "0 file(s)
    added" and "Nothing measured removes or breaks a public declaration" as if measured.
    """
    lines = []
    # The pending compare is no change, and is said under "Might break for you".
    pending = coverage.get("structure_pending", 0) - bool(coverage.get("api_pending"))
    if pending > 0:
        lines.append(
            f"The structure of {plural(pending, 'larger change')} is not read yet, "
            "so these counts may grow."
        )
    if (failed := coverage.get("structure_failed")) and "api_eligible" not in coverage:
        lines.append(
            f"The structure of {plural(failed, 'change')} could not be read, so its facts are unknown."
        )
    return lines


def brief_lines(out: dict, href: Href | None = None) -> list[str]:
    """The briefing as text, without the model's prose: themes, shape, what might break."""
    w = out["window"]
    if w["kind"] == "since":
        span = f"since {w['since'][:10]}"
    else:
        span = f"in the {w['kind'][:-1]} days to {(w['until'] or '')[:10]}"
    lines = [
        f"What changed {span}: {plural(w['changes'], 'change')}, {w['production_changes']} to production"
        f" code, {plural(w['components_touched'], 'component')}.",
    ]
    # The reader's place: lost to a rebuilt store, or moved by rewritten history.
    if w.get("history_rebuilt"):
        lines.append(
            "The index was rebuilt since the last visit, so the exact place is lost:"
            f" this is every change merged since {w['since'][:10]}."
        )
    elif w.get("history_reset"):
        lines.append(
            "History was rewritten since the last visit: this is the changes stored since."
        )
    lines += story_lines(out.get("stories") or [], href)
    lines += theme_lines(out["themes"], out["depth"] == "plain", href)
    shape = out["shape"]
    # Scoped to the changes read for structure, as the web and the prose say it.
    lines.append(f"Shape: {shape_line(shape, w['changes'])}")
    if shape["dependencies"]:
        deps = ", ".join(f"{d['change']} {d['name']}" for d in shape["dependencies"])
        lines.append(f"     Dependencies: {deps}")
    lines += break_lines(out["might_break"], href, out.get("coverage"))
    if (more := out.get("might_break_total", 0) - len(out["might_break"])) > 0:
        lines.append(f"     and {more} more")
        if len(groups := out.get("might_break_groups") or []) > 1:
            lines.append(f"     By component: {break_groups_line(groups)}")
    if "api_eligible" in (out.get("coverage") or {}):
        lines.append(f"     {coverage_line(out['coverage'])}")
    if out["other_changes"]:
        lines.append(f"{plural(out['other_changes'], 'other change')}.")
    return lines + coverage_lines(out.get("coverage") or {})


def show_refs(prose: str, refs: Mapping[str, str], href: Href | None = None) -> str:
    """*prose* with each ``[pr-12]`` citation as its forge ref (``(#12)``), or a
    link to the change with *href* (``[#12](url)``). A change stored before refs
    has none: its id stays, so the claim keeps its evidence."""

    def one(m: Any) -> str:
        cid = m.group(1)
        ref = refs.get(cid) or cid
        url = href("change", {"id": cid, "change_id": cid, "ref": ref}) if href else None
        return _md_link(ref, url) if url else f"({ref})"

    return _CITATION.sub(one, prose)


__all__ = ["Href", "break_lines", "brief_lines", "coverage_lines", "show_refs", "story_lines", "theme_lines"]
