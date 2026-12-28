"""``repowise export`` — export wiki pages to markdown, HTML, or JSON."""

from __future__ import annotations

import html
import json
import urllib.parse
from pathlib import Path
from typing import Any

import click
from rich.progress import Progress

from repowise.cli.helpers import (
    console,
    cross_repo_cut_inputs,
    get_db_url_for_repo,
    require_index,
    resolve_repo_path,
    run_async,
)

# Rows per page of the export walk. Large enough that a big wiki costs few
# round trips, small enough that one batch is never the whole database in
# memory at once.
_EXPORT_PAGE_BATCH = 1000

_CSS = """
:root { color-scheme: light; --ink: #1d232a; --muted: #5b6672; --line: #d7dde3;
  --band: #f3f5f7; }
body { margin: 0 auto; max-width: 64rem; padding: 2rem 1rem; color: var(--ink);
  background: #fff; font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
h1 { font-size: 1.6rem; margin: 0 0 .5rem; }
h2 { font-size: 1.15rem; margin: 2rem 0 .25rem; border-bottom: 1px solid var(--line); }
table { width: 100%; border-collapse: collapse; margin: .5rem 0; table-layout: fixed; }
th, td { text-align: left; vertical-align: top; padding: .3rem .5rem;
  border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }
th { background: var(--band); font-weight: 600; }
code { font: 12px ui-monospace, SFMono-Regular, Consolas, monospace; }
pre { overflow-x: auto; background: var(--band); padding: .6rem .8rem; }
pre code { font-size: 12px; line-height: 1.45; }
nav { color: var(--muted); font-size: 13px; margin-bottom: .75rem; }
"""


def _safe_name(target_path: str) -> str:
    return (
        target_path.replace("/", "_")
        .replace("::", "__")
        .replace("->", "--")
        .replace(">", "")
        .replace("<", "")
        .replace(":", "_")
        .replace("\\", "_")
        .replace("|", "_")
        .replace("?", "")
        .replace("*", "")
        .replace('"', "")
    )


def _file_names(
    pages: list[Any], suffix: str, reserved: set[str] | None = None
) -> dict[str, str]:
    ordered = sorted(pages, key=lambda page: page.id)
    names: dict[str, str] = {}
    taken: set[str] = {name.casefold() for name in (reserved or ())}
    leftovers = []
    for page in ordered:
        name = _safe_name(page.target_path)
        key = f"{name}{suffix}".casefold()
        if key in taken:
            leftovers.append((page, name))
            continue
        taken.add(key)
        names[page.id] = f"{name}{suffix}"
    for page, name in leftovers:
        n = 2
        while f"{name}-{n}{suffix}".casefold() in taken:
            n += 1
        candidate = f"{name}-{n}{suffix}"
        taken.add(candidate.casefold())
        names[page.id] = candidate
    return names


def _href(filename: str) -> str:
    return urllib.parse.quote(filename, safe="")


def _sort_key(page: Any) -> tuple[int, str, str]:
    return (page.display_order or 0, page.title, page.id)


def _wiki_links(metadata_json: str | None) -> list[tuple[str, str]]:
    if not metadata_json:
        return []
    try:
        metadata = json.loads(metadata_json)
    except (TypeError, ValueError):
        return []
    if not isinstance(metadata, dict):
        return []
    raw = metadata.get("wiki_links")
    if not isinstance(raw, list):
        return []
    links: list[tuple[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        target_id = item.get("target_page_id")
        anchor = item.get("anchor")
        if isinstance(target_id, str) and target_id and isinstance(anchor, str) and anchor:
            links.append((target_id, anchor))
    return links


def _render_index(pages: list[Any], file_names: dict[str, str], html_page_fn: Any) -> str:
    by_id = {page.id: page for page in pages}
    children: dict[str, list[Any]] = {}
    roots: list[Any] = []
    ordered = sorted(pages, key=_sort_key)
    for page in ordered:
        parent_id = page.parent_page_id
        if parent_id and parent_id in by_id and parent_id != page.id:
            children.setdefault(parent_id, []).append(page)
        else:
            roots.append(page)

    visited: set[str] = set()

    def _render_item(page: Any) -> str:
        visited.add(page.id)
        label = (
            f"{page.section_number} {page.title}"
            if page.section_number
            else page.title
        )
        href = _href(file_names[page.id])
        sub = [
            _render_item(child)
            for child in children.get(page.id, ())
            if child.id not in visited
        ]
        nested = f"<ul>{''.join(sub)}</ul>" if sub else ""
        return f'<li><a href="{href}">{html.escape(label)}</a>{nested}</li>'

    items: list[str] = []
    for root in roots:
        if root.id not in visited:
            items.append(_render_item(root))
    for page in ordered:
        if page.id not in visited:
            # Walk up parent links so a child sorting ahead of a cycle member
            # is nested under its parent instead of emitted at the top level.
            entry = page
            seen: set[str] = set()
            while (
                entry.parent_page_id
                and entry.parent_page_id in by_id
                and entry.parent_page_id not in visited
            ):
                if entry.id in seen:
                    break
                seen.add(entry.id)
                entry = by_id[entry.parent_page_id]
            items.append(_render_item(entry))

    return html_page_fn(
        "Wiki Index",
        _CSS,
        ["<h1>Wiki Index</h1>", f"<ul>{''.join(items)}</ul>"],
    )


@click.command("export")
@click.argument("path", required=False, default=None)
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["markdown", "html", "json", "structurizr"]),
    default="markdown",
    help="Output format. 'structurizr' writes one Structurizr DSL file "
    "describing the architecture rather than a directory of wiki pages.",
)
@click.option(
    "--output",
    "-o",
    "output_dir",
    default=None,
    help="Output directory (default: .repowise/export). For --format structurizr, "
    "a path ending in .dsl names the file itself.",
)
@click.option(
    "--full",
    "full_export",
    is_flag=True,
    default=False,
    help="Include decisions, dead code, git metadata, and provenance in JSON export.",
)
@click.option(
    "--standalone",
    is_flag=True,
    default=False,
    help="structurizr only: emit a complete workspace with default views instead "
    "of a model fragment to include from your own workspace.dsl.",
)
@click.option(
    "--components",
    "include_components",
    is_flag=True,
    default=False,
    help="structurizr only: include the component level (one box per directory).",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="structurizr only: overwrite the output file even if Repowise did not "
    "write it. --standalone targets workspace.dsl, which may be your own.",
)
@click.option(
    "--no-externals",
    "include_externals",
    flag_value=False,
    default=True,
    help="structurizr only: leave third-party dependencies out of the model.",
)
def export_command(
    path: str | None,
    fmt: str,
    output_dir: str | None,
    full_export: bool = False,
    standalone: bool = False,
    include_components: bool = False,
    include_externals: bool = True,
    force: bool = False,
) -> None:
    """Export wiki pages, or the architecture model, to files."""
    repo_path = require_index(resolve_repo_path(path))

    if fmt == "structurizr":
        from repowise.cli.commands.export_structurizr import export_structurizr

        code = export_structurizr(
            repo_path,
            output=output_dir,
            standalone=standalone,
            include_components=include_components,
            include_externals=include_externals,
            force=force,
        )
        if code:
            raise SystemExit(code)
        return

    out = repo_path / ".repowise" / "export" if output_dir is None else Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)

    # Load pages (and optionally decisions/dead-code/git) from DB
    extra_data: dict = {}

    async def _load_pages():
        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_repository_by_path,
            get_session,
            list_pages,
        )

        url = get_db_url_for_repo(repo_path)
        engine = create_engine(url)
        sf = create_session_factory(engine)

        async with get_session(sf) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                await engine.dispose()
                return []
            # A reader-facing export drops tombstones so it does not write a
            # page for a file that no longer exists. --full is the archival
            # mode, so it keeps them for a complete record.
            # Paged through rather than fetched with a raised cap. `list_pages`
            # is the paginated listing helper whose limit defaults to 100; the
            # single `limit=10000` call this replaces silently stopped an export
            # at 10000 pages, so a larger wiki exported a truncated archive that
            # looked complete. Export needs whole rows, so this walks the pages
            # rather than narrowing the columns.
            pages = []
            while True:
                batch = await list_pages(
                    session,
                    repo.id,
                    include_tombstones=full_export,
                    limit=_EXPORT_PAGE_BATCH,
                    offset=len(pages),
                )
                pages.extend(batch)
                if len(batch) < _EXPORT_PAGE_BATCH:
                    break

            if full_export and fmt == "json":
                from sqlalchemy import select

                from repowise.core.persistence.crud.decision_private import servable_rows
                from repowise.core.persistence.models import (
                    DeadCodeFinding,
                    DecisionRecord,
                    GitMetadata,
                )

                # Decisions
                dr = await session.execute(
                    select(DecisionRecord).where(
                        DecisionRecord.repository_id == repo.id,
                        await servable_rows(session),
                    )
                )
                extra_data["decisions"] = [
                    {
                        "title": d.title,
                        "status": d.status,
                        "decision": d.decision,
                        "rationale": d.rationale,
                        "confidence": d.confidence,
                        "staleness_score": d.staleness_score,
                        "source": d.source,
                        "affected_files": json.loads(d.affected_files_json),
                        "created_at": d.created_at.isoformat() if d.created_at else None,
                    }
                    for d in dr.scalars().all()
                ]

                # Dead code findings
                dc = await session.execute(
                    select(DeadCodeFinding).where(
                        DeadCodeFinding.repository_id == repo.id,
                        DeadCodeFinding.status == "open",
                    )
                )
                from repowise.cli._helpers.paths import find_workspace_root
                from repowise.core.analysis.dead_code.serving import is_safe, serve_findings

                cut = cross_repo_cut_inputs(repo_path, find_workspace_root(repo_path))
                extra_data["dead_code"] = [
                    {
                        "file_path": f.file_path,
                        "symbol_name": f.symbol_name,
                        "kind": f.kind,
                        "confidence": f.confidence,
                        "safe_to_delete": is_safe(f),
                    }
                    for f in serve_findings(list(dc.scalars().all()), **cut)
                ]

                # Git metadata (hotspots)
                gm = await session.execute(
                    select(GitMetadata)
                    .where(
                        GitMetadata.repository_id == repo.id,
                        GitMetadata.is_hotspot == True,  # noqa: E712
                    )
                    .limit(50)
                )
                extra_data["hotspots"] = [
                    {
                        "file_path": g.file_path,
                        "churn_percentile": g.churn_percentile,
                        "commit_count_90d": g.commit_count_90d,
                        "primary_owner": g.primary_owner_name,
                        "bus_factor": g.bus_factor,
                    }
                    for g in gm.scalars().all()
                ]

        await engine.dispose()
        return pages

    pages = run_async(_load_pages())

    if not pages:
        console.print("[yellow]No pages found. Run 'repowise init' first.[/yellow]")
        return

    files_written = 0
    with Progress(console=console) as progress:
        task = progress.add_task(f"Exporting {len(pages)} pages as {fmt}...", total=len(pages))

        if fmt == "markdown":
            file_names = _file_names(pages, ".md")
            for page in pages:
                filepath = out / file_names[page.id]
                filepath.write_text(
                    f"# {page.title}\n\n{page.content}",
                    encoding="utf-8",
                )
                progress.advance(task)
            files_written = len(file_names)

        elif fmt == "html":
            from markdown_it import MarkdownIt

            from repowise.core.report.render import html_page

            md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
            file_names = _file_names(pages, ".html", reserved={"index.html"})
            by_id = {page.id: page for page in pages}
            for page in pages:
                content = page.content
                first_line, _, rest = content.partition("\n")
                if first_line == f"# {page.title}":
                    content = rest
                nav_parts = ['<a href="index.html">Index</a>']
                parent_id = page.parent_page_id
                if parent_id and parent_id in by_id and parent_id != page.id:
                    parent = by_id[parent_id]
                    parent_href = _href(file_names[parent_id])
                    nav_parts.append(
                        f'Parent: <a href="{parent_href}">{html.escape(parent.title)}</a>'
                    )
                body_parts = [
                    f'<nav>{" &middot; ".join(nav_parts)}</nav>',
                    f"<h1>{html.escape(page.title)}</h1>",
                    md.render(content),
                ]
                resolved_links = [
                    (target_id, anchor)
                    for target_id, anchor in _wiki_links(page.metadata_json)
                    if target_id in file_names
                ]
                if resolved_links:
                    items = "".join(
                        f'<li><a href="{_href(file_names[target_id])}">'
                        f"{html.escape(anchor)}</a></li>"
                        for target_id, anchor in resolved_links
                    )
                    body_parts.append(f"<h2>Links from this page</h2><ul>{items}</ul>")
                document = html_page(page.title, _CSS, body_parts)
                (out / file_names[page.id]).write_text(document, encoding="utf-8")
                progress.advance(task)
            (out / "index.html").write_text(
                _render_index(pages, file_names, html_page),
                encoding="utf-8",
            )
            files_written = len(file_names) + 1

        elif fmt == "json":
            data = []
            for page in pages:
                entry: dict = {
                    "page_id": page.id,
                    "page_type": page.page_type,
                    "title": page.title,
                    "content": page.content,
                    # Agent material kept off the body; machine consumers want it.
                    "digest": page.digest,
                    "target_path": page.target_path,
                    # Hierarchy columns, so a JSON consumer can rebuild the
                    # stored tree instead of re-deriving one from path strings.
                    "parent_page_id": page.parent_page_id,
                    "display_order": page.display_order,
                    "section_number": page.section_number,
                    "structural_key": page.structural_key,
                }
                if full_export:
                    entry["confidence"] = page.confidence
                    entry["freshness_status"] = page.freshness_status
                    entry["version"] = page.version
                    entry["model_name"] = getattr(page, "model_name", None)
                    entry["provider_name"] = getattr(page, "provider_name", None)
                data.append(entry)
                progress.advance(task)

            export_obj: dict = {"pages": data}
            if full_export and extra_data:
                export_obj.update(extra_data)

            filepath = out / "wiki_pages.json"
            filepath.write_text(json.dumps(export_obj, indent=2), encoding="utf-8")
            files_written = 1

    console.print(
        f"[bold green]Exported {len(pages)} pages to {files_written} files in {out}[/bold green]"
    )
