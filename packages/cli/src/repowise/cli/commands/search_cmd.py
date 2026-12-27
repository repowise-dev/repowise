"""``repowise search`` — the CLI adapter over the ``search_codebase`` MCP tool.

This command used to carry its own retrieval: an FTS query, a LanceDB query,
a ``LIKE`` over ``wiki_symbols``, and a workspace fan-out that fused them. All
of that is what ``search_codebase`` already does, better — it fuses FTS and
vector legs through RRF rather than picking one, honours per-repo excludes and
tombstones, demotes decision and test pages on queries that did not ask for
them, and can route an identifier-shaped query to the symbol index. The command
is now a thin adapter, so a CLI answer and an MCP answer are the same answer.

Two things are deliberately preserved across the collapse.

**The flag vocabulary.** ``--mode fulltext|semantic|symbol`` still works and is
still what ``--help`` documents; the tool's own ``auto|concept|path|hybrid``
are accepted as additional choices. Nobody's script breaks.

**The payload.** The default projection emits the keys this command has always
emitted (``score/title/page_type/path/snippet``), so the collapse is
payload-neutral by default; ``--full`` returns the tool's raw dict, the same
switch the other adapter commands carry.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import click
from rich.table import Table

from repowise.cli.commands import _tool_adapters as _ta
from repowise.cli.helpers import console
from repowise.cli.output import emit_json, format_option, full_option
from repowise.cli.output import notice_console as _notices

# Rank-fusion damping for the workspace fan-out. The tool federates internally
# through a workspace registry the CLI does not build (see ``tool_bridge``), so
# ``--all`` calls it once per repo and fuses the ranked lists here. k=60 is the
# same constant ``_federated_search`` uses, so a fanned-out CLI search ranks the
# way a fanned-out MCP search does.
_WORKSPACE_RRF_K = 60

#: CLI mode spelling -> the tool's ``mode=`` argument.
#:
#: ``fulltext`` and ``semantic`` both land on ``concept``: the tool's concept
#: branch fuses the full-text and vector legs through RRF instead of choosing
#: between them, so it is the successor to both, and it drops the vector leg by
#: itself on a keyless index (``_safe_vector``) exactly where ``--mode
#: semantic`` used to fall back to full text by hand.
_MODE_ALIASES = {"fulltext": "concept", "semantic": "concept", "symbol": "symbol"}

#: What ``--mode`` accepts. The legacy three first, because they are the
#: documented spelling and one of them is still the default.
_MODE_CHOICES = ["fulltext", "semantic", "symbol", "auto", "concept", "path", "hybrid"]


def _tool_mode(requested: str) -> str:
    """The tool's ``mode=`` for a CLI ``--mode``; tool spellings pass through."""
    return _MODE_ALIASES.get(requested, requested)


def _result_kind(item: dict) -> str:
    """``symbol`` / ``file`` / ``page`` for one result, whatever mode produced it.

    Symbol and path search tag their results with ``type``; the concept path
    does not tag its pages at all except inside a hybrid interleave, so an
    untagged hit is a page.
    """
    kind = item.get("type")
    return kind if kind in ("symbol", "file") else "page"


def _row_title(item: dict) -> str:
    """The row's title, or the location it names when the server omitted it.

    The server drops a structural title (``File: a.py``) because ``path`` and
    ``symbol_id`` already say it, so a table that wants a title column reads
    the location instead.
    """
    return item.get("title") or item.get("symbol_id") or item.get("path") or ""


def _project_result(item: dict, *, multi: bool) -> dict:
    """One tool result, trimmed to the keys this command has always emitted.

    Three result shapes reach here and they do not share a payload, so the
    projection dispatches on :func:`_result_kind` rather than taking a fixed
    key list. Each shape keeps the columns its table has always shown, plus
    the one handle that makes the hit actionable:

    ==========  ==============================================================
    page        ``score`` (from ``relevance_score``), ``title``, ``page_type``,
                ``path`` (``target_path`` for a pathless page), ``snippet``
    symbol      ``name``, ``kind``, ``path``, ``line`` (from ``start_line``),
                and ``symbol_id`` — the id ``repowise symbol`` takes, without
                which a symbol hit cannot be followed anywhere
    file        ``score``, ``title``, ``path``
    ==========  ==============================================================

    A symbol row has no ``score``: the tool ranks symbol rows by order and
    serves none. Dropped: ``page_id``, ``sources``, ``confidence_score``,
    ``end_line``, ``signature`` and ``source``, all of them in ``--full``.

    ``type`` is emitted on every row although the old payload had none. It was
    unambiguous when every row in a response was a page; ``hybrid`` interleaves
    symbol hits with page hits, so without it a consumer cannot tell which keys
    a row even has.
    """
    kind = _result_kind(item)
    out: dict = {"type": kind}
    if kind != "symbol":
        score = item.get("relevance_score") if kind == "page" else item.get("score")
        out["score"] = round(float(score or 0.0), 6)
    if kind == "symbol":
        out.update(
            {
                "name": item.get("name") or "",
                "kind": item.get("kind") or "",
                "path": item.get("path") or "",
                "line": item.get("start_line"),
                "symbol_id": item.get("symbol_id") or "",
            }
        )
    elif kind == "file":
        out.update({"title": _row_title(item), "path": item.get("path") or ""})
    else:
        out.update(
            {
                "title": _row_title(item),
                "page_type": item.get("page_type") or "",
                "path": item.get("path") or item.get("target_path") or "",
                "snippet": item.get("snippet") or "",
            }
        )
    if multi:
        out["repo"] = item.get("repo") or ""
    return out


def project(payload: dict, query: str, *, multi: bool) -> dict:
    """``search_codebase``'s dict, trimmed to what a CLI caller reads.

    Kept beside ``results``: ``candidates`` (the distinct openable files the
    hits resolve to — some results are pages, and this is what to read),
    ``exact_match`` and ``note`` (an identifier query that matched no indexed
    symbol still returns fuzzy neighbours; the note is what stops a caller
    anchoring on one), ``grep_hint`` (the zero-result recovery path),
    ``lines``, ``complete``, ``lines_omitted`` (source lines read from live files
    for identifier queries), and the freshness half of ``_meta``. Each of those
    changes the answer rather than its size, which is the line this trim draws.

    Dropped: the timing and token halves of ``_meta``, and the per-result keys
    named in :func:`_project_result`.
    """
    out: dict = {
        "query": query,
        # Only the structured branches report the mode they resolved to. The
        # concept branch and the federated one are concept by construction and
        # report nothing, so an absent key is not an unknown.
        "mode": payload.get("mode") or "concept",
        "results": [_project_result(r, multi=multi) for r in payload.get("results") or []],
    }
    for key in (
        "candidates",
        "exact_match",
        "note",
        "grep_hint",
        "lines",
        "complete",
        "lines_omitted",
    ):
        if payload.get(key) is not None:
            out[key] = payload[key]
    note = _ta.index_note(payload)
    if note:
        out["index"] = note
    return out


@click.command("search")
@click.argument("query")
@click.argument("path", required=False, default=None)
@click.option(
    "--mode",
    type=click.Choice(_MODE_CHOICES),
    default="auto",
    help="Search mode. auto (default) routes on the query's shape; fulltext/semantic "
    "both run the tool's fused concept search.",
)
@click.option("--limit", type=int, default=5, help="Max results (the search_codebase default).")
@click.option(
    "--repo",
    "repo_alias",
    default=None,
    help="Workspace repo alias to search (implies workspace mode).",
)
@click.option(
    "--all",
    "search_all",
    is_flag=True,
    default=False,
    help="In workspace mode, fan out across every indexed repo.",
)
@click.option(
    "--no-workspace",
    is_flag=True,
    default=False,
    help="Force single-repo mode even when invoked from a workspace.",
)
@format_option()
@full_option()
def search_command(
    query: str,
    path: str | None,
    mode: str,
    limit: int,
    repo_alias: str | None,
    search_all: bool,
    no_workspace: bool,
    fmt: str,
    full: bool,
) -> None:
    """Search wiki pages by keyword, meaning, or symbol name.

    Runs the same hybrid retrieval as the search_codebase MCP tool: the
    full-text and vector legs are fused rather than chosen between, and
    --mode symbol/path/hybrid reach the structural indexes.

    In workspace mode, defaults to the primary repo; pass --repo <alias>
    for a specific one or --all to search across every indexed repo.
    """
    from repowise.cli.helpers import ensure_repowise_dir, resolve_command_target

    fmt = _ta.resolve_format_for(fmt, full)
    tool_mode = _tool_mode(mode)
    target = resolve_command_target(
        path=path,
        no_workspace_flag=no_workspace,
        repo_alias=repo_alias,
    )
    notices = _notices(fmt)
    target.notice(notices, command=f"search ({mode})")

    repo_paths: list[Path] = []
    # Workspace alias per repo: two members can share a folder name
    # (services/x/api and services/y/api), their aliases never do.
    labels: dict[Path, str] = {}
    if target.is_workspace:
        assert target.ws_root is not None and target.ws_config is not None
        if search_all:
            labels = {(target.ws_root / e.path).resolve(): e.alias for e in target.ws_config.repos}
            repo_paths = list(labels)
        else:
            repo_paths = [target.single_repo_path()]
    else:
        assert target.repo_path is not None
        repo_paths = [target.repo_path]

    repo_paths = [p for p in repo_paths if (p / ".repowise").is_dir()]
    if not repo_paths:
        notices.print("[yellow]No indexed repos to search. Run 'repowise init' first.[/yellow]")
        # Every early return owes stdout a document: a json caller cannot tell
        # an empty pipe from a crash.
        if fmt == "json":
            from repowise.server.mcp_server._query_shape import _resolve_mode

            resolved = _resolve_mode(query, tool_mode)
            emit_json({"query": query, "mode": resolved, "results": []})
        return

    if len(repo_paths) == 1:
        repo_path = repo_paths[0]
        ensure_repowise_dir(repo_path)
        # A repo's saved keys and endpoint belong to every command that embeds
        # a query, not only to the ones that index one. Without this the
        # embedder reads the process environment instead, so a key stored for a
        # local endpoint goes to the global one (#6829).
        from repowise.cli.ui import load_dotenv

        load_dotenv(repo_path)
        payload = _run_search(repo_path, query, limit, tool_mode)
        if full:
            _ta.emit_full(payload)
            return
        _ta.emit_error(payload, fmt, extra={"query": query, "mode": tool_mode})
        _warn_if_lexical_only(payload, mode, notices, repo_path)
        projected = project(payload, query, multi=False)
        if fmt == "json":
            emit_json(projected)
            return
        _render(projected, query, mode, multi=False)
        _ta.print_index_note(payload, fmt)
        return

    _fan_out(repo_paths, query, limit, mode, tool_mode, fmt, full, notices, labels=labels)


def _first_reason(raw: dict, failures: list[str]) -> str | None:
    """The reason the first failed repo's tool gave, for a fan-out where all failed."""
    return next((getattr(raw[name], "error_reason", None) for name in failures), None)


def _run_search(repo_path, query: str, limit: int, tool_mode: str) -> dict:
    """One ``search_codebase`` call against one repo."""

    arguments = {"query": query, "limit": limit, "mode": tool_mode}

    def _factory():
        from repowise.server.mcp_server.tool_search import search_codebase

        return search_codebase(**arguments)

    # Symbol and path search are SQL lookups: neither reads the vector store.
    reads_vectors = tool_mode not in ("symbol", "path")
    return _ta.run(
        repo_path, _factory, "search_codebase", reads_vectors=reads_vectors, arguments=arguments
    )


def _warn_if_lexical_only(payload: dict, requested: str, notices, repo_path=None) -> None:
    """Say when ``--mode semantic`` was answered lexically, and why.

    ``_meta`` carries ``semantic_search: false`` whenever the vector leg could
    not be ranked on — a keyless index, or a pinned embedder that would not
    build — which is the condition this command used to detect for itself
    before the tool did it. Rendering those rows without saying so is how
    someone concludes semantic retrieval is bad when what they have is no
    embedder.

    Only ``--mode semantic`` is warned about: it is the spelling that promises
    semantic matching. ``fulltext`` never claimed it, and the tool's own
    spellings are the tool's contract, where ``_meta`` already says this.
    """
    if requested != "semantic":
        return
    meta = payload.get("_meta") or {}
    if meta.get("semantic_search") is not False:
        return
    # Worded for both states. A repo pinned to a real embedder whose key has
    # gone away carries the tool's own reason, which names it; telling that
    # user "no embedder configured" would contradict their own config.
    why = meta.get("embedder_warning") or (
        "No embedder configured for this repo, so there is no semantic index to search."
    )
    from repowise.cli.providers import semantic_search_command

    notices.print(
        f"[yellow]{why}[/yellow]\nShowing full-text results instead. Run "
        f"[cyan]{semantic_search_command(repo_path)}[/cyan] for semantic search."
    )


def _fan_out(
    repo_paths,
    query: str,
    limit: int,
    mode: str,
    tool_mode: str,
    fmt: str,
    full: bool,
    notices,
    *,
    labels: dict[Path, str] | None = None,
) -> None:
    """``--all``: one tool call per repo, fused on rank, rendered once.

    Each repo is reported under its workspace alias from ``labels`` (the name
    ``--repo`` accepts), falling back to its folder name.

    Rank fusion rather than raw score: each repo scores its own list
    independently (RRF within a repo for concept mode, a token-overlap score
    for symbol mode), so the numbers are only comparable within a repo. This is
    what ``_federated_search`` does with the same constant.
    """
    payloads: list[dict] = []
    raw: dict[str, dict] = {}
    failures: list[str] = []
    from repowise.cli.ui import load_dotenv

    for rp in repo_paths:
        label = (labels or {}).get(rp, rp.name)
        # Per repo: a workspace holds several, each with its own .repowise/.env.
        # load_dotenv never overwrites a variable that is already set, so the
        # environment is restored after each repo. Without it the first repo's
        # keys and endpoint would be reused for every repo after it, and for a
        # repo that ships no .env at all.
        before = dict(os.environ)
        try:
            load_dotenv(rp)
            payload = _run_search(rp, query, limit, tool_mode)
        finally:
            os.environ.clear()
            os.environ.update(before)
        raw[label] = payload
        if payload.get("error"):
            # One unreadable repo must not take the fan-out down; the others
            # still have answers. Matches the pre-collapse behaviour.
            #
            # Escaped: the shaped error interpolates the exception verbatim and
            # those routinely carry brackets, so an unescaped ``[/x]`` would
            # raise MarkupError and take the command down with an empty stdout —
            # the state every early return in this file exists to avoid.
            from rich.markup import escape

            failures.append(label)
            notices.print(
                f"[yellow]search failed for {escape(label)}: {escape(str(payload['error']))}[/yellow]"
            )
            continue
        payload["_repo"] = label
        payloads.append(payload)
        _warn_if_lexical_only(payload, mode, notices, rp)
        for item in payload.get("results") or []:
            item["repo"] = label

    if full:
        # Every repo's own payload, unmerged and unprojected. There is no single
        # tool call here to return the payload *of*, and synthesising one would
        # hand back a dict no tool ever produced while calling it raw.
        out: dict = {"repos": raw}
        if not payloads:
            out["error"] = f"search failed in every repo: {', '.join(failures)}"
        _ta.emit_full(out, reason=_first_reason(raw, failures))
        return

    served = _without_fallback_pages(payloads)
    lead = next((p for p in served if p.get("results")), payloads[0] if payloads else {})
    merged = [pair for p in served for pair in enumerate(p.get("results") or [])]
    merged.sort(key=lambda pair: 1.0 / (pair[0] + _WORKSPACE_RRF_K), reverse=True)
    results = [item for _, item in merged[:limit]]

    fused: dict = {"results": results}
    # Mode and note describe the rows, so they come from the first repo with any.
    if lead.get("mode"):
        fused["mode"] = lead["mode"]
    # Recomputed over the fused window rather than concatenated: the block
    # promises distinct openable paths, best first, and per-repo lists overlap.
    from repowise.server.mcp_server._page_paths import file_candidates

    if candidates := file_candidates(results, limit=limit):
        fused["candidates"] = candidates
    # A hint or an exact-match verdict is about the query, not the repo, and is
    # only attached when that repo found nothing — so it is true of the fan-out
    # only when every repo that answered agrees.
    for key in ("grep_hint", "note"):
        if payloads and all(p.get(key) for p in payloads):
            fused[key] = lead[key]
    if payloads and all("exact_match" in p for p in payloads):
        fused["exact_match"] = any(p["exact_match"] for p in payloads)
    fused.update(_fuse_lines(payloads, query))
    fused["_meta"] = _worst_freshness(payloads)

    # "Nothing matched" and "nothing could be searched" are different answers,
    # and the second one is a failure the exit code has to carry.
    if not results and not payloads:
        _ta.emit_error(
            {"error": f"search failed in every repo: {', '.join(failures)}"},
            fmt,
            extra={"query": query, "mode": tool_mode},
            reason=_first_reason(raw, failures),
        )
    projected = project(fused, query, multi=True)
    if fmt == "json":
        emit_json(projected)
        return
    _render(projected, query, mode, multi=True)
    _ta.print_index_note(fused, fmt)


def _without_fallback_pages(payloads: list[dict]) -> list[dict]:
    """*payloads* without the pages of repos where a word named no symbol
    (``mode: concept``, set only by that fallback), once another repo has symbols for it."""
    if not any(p.get("mode") == "symbol" and p.get("results") for p in payloads):
        return payloads
    return [p for p in payloads if p.get("mode") != "concept"]


def _line_cap(query: str) -> int:
    from repowise.server.mcp_server._line_hits import MAX_LINES, MAX_LINES_MIXED, _literal

    literal = _literal(query)
    mixed = not literal and len(query.split()) > 1
    return MAX_LINES_MIXED if mixed else MAX_LINES


def _fuse_lines(payloads: list[dict], query: str) -> dict[str, Any]:
    """Combine per-repo line hits bounded identically to the MCP tool."""
    if not any("lines" in p for p in payloads):
        return {}
    all_lines: list[dict] = []
    for p in payloads:
        repo_name = p.get("_repo", "")
        for line_item in p.get("lines") or []:
            line_entry = dict(line_item)
            line_entry.setdefault("repo", repo_name)
            all_lines.append(line_entry)

    cap = _line_cap(query)
    lines = all_lines[:cap]
    omitted = (len(all_lines) - len(lines)) + sum(p.get("lines_omitted", 0) for p in payloads)
    is_complete = omitted == 0 and all(p.get("complete", False) for p in payloads if "lines" in p)

    out: dict[str, Any] = {"lines": lines, "complete": is_complete}
    if omitted > 0:
        out["lines_omitted"] = omitted
    return out


def _worst_freshness(payloads: list[dict]) -> dict:
    """The freshness of the fan-out, which is the freshness of its worst repo.

    Without this the fan-out reports no ``index`` block and prints no staleness
    notice, so ``repowise search foo`` would warn that the index is behind while
    ``repowise search foo --all`` said nothing — and the answer drawn from the
    most repos is the one most likely to have a stale one among them.
    """
    meta: dict = {}
    for payload in payloads:
        repo_meta = payload.get("_meta") or {}
        if repo_meta.get("stale_warning") and not meta.get("stale_warning"):
            meta["stale_warning"] = repo_meta["stale_warning"]
        if repo_meta.get("index_behind"):
            meta["index_behind"] = True
            # Named so the notice can say which checkout it means; the first
            # behind repo wins rather than an invented merge of several SHAs.
            meta.setdefault("indexed_commit", repo_meta.get("indexed_commit", "?"))
            meta.setdefault("live_head", repo_meta.get("live_head", "?"))
        age = repo_meta.get("index_age_days")
        if age is not None:
            meta["index_age_days"] = max(age, meta.get("index_age_days", age))
    return meta


# ---------------------------------------------------------------------------
# Table rendering
# ---------------------------------------------------------------------------


def _render(projected: dict, query: str, mode: str, *, multi: bool) -> None:
    """The human path: one table per result shape, then the tool's own notes.

    A hybrid search interleaves symbol hits and page hits, and the two do not
    share columns, so they are grouped rather than forced into one table. The
    groups keep the order they first appear in, which is the tool's ranking.
    """
    results = projected.get("results") or []
    groups: dict[str, list[dict]] = {}
    for row in results:
        groups.setdefault(row.get("type") or "page", []).append(row)

    if not results:
        from rich.markup import escape

        where = " across the workspace" if multi else ""
        if mode == "symbol" or projected.get("mode") == "symbol":
            console.print(f"[yellow]No symbols matching '{escape(query)}'{where}[/yellow]")
        else:
            console.print(f"[yellow]No results found{where}.[/yellow]")
    for kind, rows in groups.items():
        if kind == "symbol":
            console.print(_symbol_table(rows, query, multi=multi))
        elif kind == "file":
            console.print(_file_table(rows, query, multi=multi))
        else:
            effective_mode = projected.get("mode") or mode
            console.print(_page_table(rows, query, effective_mode, multi=multi))

    _render_notes(projected)


def _render_notes(projected: dict) -> None:
    """``note``, ``grep_hint``, ``candidates`` and ``lines`` — kept keys owe a renderer.

    Escaped, because a table cell and ``console.print`` both parse rich markup:
    a hint quoting ``mode="symbol"`` is harmless but a note quoting a
    bracketed type would be eaten, and a stray closing tag raises.
    """
    from rich.markup import escape

    # ``exact_match: false`` is covered by the note the tool attaches with it;
    # ``true`` has no note, and silence there leaves a table reader unable to
    # tell an exact symbol hit from the fuzzy neighbours it ranks beside.
    if projected.get("exact_match") is True:
        console.print("[green]Exact symbol match.[/green]")
    for key in ("note", "grep_hint"):
        if projected.get(key):
            console.print(f"[dim]{escape(_ta.as_cli_prose(str(projected[key])))}[/dim]")
    candidates = projected.get("candidates") or []
    if candidates:
        console.print("\n[bold]Files to read[/bold]")
        for entry in candidates:
            console.print(f"  [cyan]{escape(str(entry.get('path', '')))}[/cyan]")
    _render_lines(projected)


def _format_line_entry(entry: dict) -> str:
    from rich.markup import escape

    repo_prefix = f"{escape(str(entry['repo']))}: " if entry.get("repo") else ""
    path = escape(str(entry.get("path") or ""))
    line_no = entry.get("line") if entry.get("line") is not None else ""
    kind = entry.get("kind") or ""
    text = escape(str(entry.get("text") or ""))
    kind_str = f" [dim]({escape(kind)})[/dim]" if kind else ""
    return f"  [cyan]{repo_prefix}{path}:{line_no}[/cyan]{kind_str}  {text}"


def _render_lines(projected: dict) -> None:
    lines = projected.get("lines") or []
    if not lines:
        return
    console.print("\n[bold]Lines[/bold]")
    for entry in lines:
        console.print(_format_line_entry(entry))
    if omitted := projected.get("lines_omitted"):
        console.print(f"  [dim]... {omitted} more lines omitted[/dim]")


def _titled(query: str, mode: str, *, multi: bool) -> str:
    # Escaped: a Table title is markup-parsed like any cell, so a query
    # containing a bracket (`search 'list[str]'`) would lose it, and one
    # containing a closing tag would raise MarkupError.
    from rich.markup import escape

    query = escape(query)
    label = {
        "fulltext": "Full-text search",
        "semantic": "Semantic search",
        "symbol": "Symbol search",
        "path": "Path search",
        "hybrid": "Hybrid search",
        "concept": "Concept search",
        "auto": "Search",
    }.get(mode, f"{mode.capitalize()} search")
    return f"{label}: '{query}' (workspace)" if multi else f"{label}: '{query}'"


def _page_table(rows: list[dict], query: str, mode: str, *, multi: bool) -> Table:
    table = Table(title=_titled(query, mode, multi=multi))
    table.add_column("Score", justify="right", style="green")
    if multi:
        table.add_column("Repo", style="magenta")
    table.add_column("Title", style="cyan")
    table.add_column("Type")
    table.add_column("Path")
    table.add_column("Snippet", max_width=50)
    from rich.markup import escape

    for row in rows:
        cells = [f"{float(row.get('score') or 0.0):.3f}"]
        if multi:
            cells.append(str(row.get("repo", "")))
        cells += [
            str(row.get("title") or ""),
            str(row.get("page_type") or ""),
            str(row.get("path") or ""),
            # The table clips the snippet to fit its column; the JSON payload
            # does not, because a consumer has no column to fit.
            str(row.get("snippet") or "")[:50],
        ]
        table.add_row(*(escape(c) for c in cells))
    return table


def _symbol_table(rows: list[dict], query: str, *, multi: bool) -> Table:
    table = Table(title=_titled(query, "symbol", multi=multi))
    table.add_column("Name", style="cyan")
    if multi:
        table.add_column("Repo", style="magenta")
    table.add_column("Symbol ID")
    table.add_column("Kind")
    table.add_column("File")
    table.add_column("Line", justify="right")
    from rich.markup import escape

    for row in rows:
        cells = [str(row.get("name") or "")]
        if multi:
            cells.append(str(row.get("repo", "")))
        cells += [
            str(row.get("symbol_id") or ""),
            str(row.get("kind") or ""),
            str(row.get("path") or ""),
            "" if row.get("line") is None else str(row["line"]),
        ]
        table.add_row(*(escape(c) for c in cells))
    return table


def _file_table(rows: list[dict], query: str, *, multi: bool) -> Table:
    from rich.markup import escape

    table = Table(title=_titled(query, "path", multi=multi))
    table.add_column("Score", justify="right", style="green")
    if multi:
        table.add_column("Repo", style="magenta")
    table.add_column("Title", style="cyan")
    table.add_column("Path")
    for row in rows:
        cells = [f"{float(row.get('score') or 0.0):.3f}"]
        if multi:
            cells.append(str(row.get("repo", "")))
        cells += [str(row.get("title") or ""), str(row.get("path") or "")]
        table.add_row(*(escape(c) for c in cells))
    return table
