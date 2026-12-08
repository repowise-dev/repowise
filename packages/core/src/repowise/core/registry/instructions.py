"""The MCP server instructions: the text an agent reads before any tool call.

Hosts that defer tool schemas show the model only tool names and this string,
so it says when to call; tests pin the key lines and a length cap. Every line
or clause that names a tool is keyed by it and kept only when the server
serves that tool: a host calls a named tool even when it is unlisted.

Pure text with no server import, so any server that serves these tools can
send the same words.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

#: The first line is all a host that defers tools shows before discovery, so it
#: says when to call.
_HEAD = "Call repowise first for where/how/why questions about this repo's code."

TOOL_LINES = {
    "search_codebase": "- search_codebase(query) finds an identifier or literal: `lines` are read "
    "from live files; `complete: true` means every match.",
    "get_context": '- get_context(targets=[symbol], include=["references"]) before a rename: a '
    '`complete` list is the whole edit set. include=["files"] on a directory '
    "lists its files and tests.",
    "get_answer": "- get_answer(question): one how/where/why question per call.",
}
CHECK_CLAUSES = {
    "get_risk": "get_risk before editing a widely imported file",
    "get_change_risk": "get_change_risk before committing",
    "get_why": "get_why before changing an established pattern",
}
#: What a server with no checkout of the repository says in place of the
#: lines above that promise live files, a verified edit set or uncommitted work.
NO_CHECKOUT_TOOL_LINES = {
    "search_codebase": "- search_codebase(query) finds an identifier or literal: `lines` come "
    "from the index, not every match; grep before editing.",
    "get_context": "- get_context(targets) for a file's docs, symbols, owners and decisions. "
    'include=["files"] on a directory lists its files and tests.',
}
NO_CHECKOUT_CHECK_CLAUSES = {
    "get_change_risk": "get_change_risk for a commit",
}
NO_INDEX_LINE = (
    "No index: tell the user to run 'repowise init --yes --no-prose' (no "
    "API key or model calls). Suggest it, do not run it yourself."
)
#: The first line for a server known to serve no index. Every tool can only
#: return the setup notice there, so a "call repowise first" head sent agents
#: through one notice per tool before they fell back to their own tools.
NO_INDEX_HEAD = (
    "repowise has no index here yet. Until the user runs 'repowise init' and "
    "reconnects this server, every repowise tool returns only that notice: "
    "use your own tools for this code."
)

#: Characters the workspace roots line lists before it names only a count, so
#: a large workspace stays well inside what hosts keep of the instructions.
_MEMBER_ROOTS_CHARS = 400

#: Opt-in workspace tools, named only in a workspace whose surface has them.
WORKSPACE_TOOL_LINES = {
    "get_architecture": "get_architecture for the workspace's coupling and architecture score",
    "get_blast_radius": "get_blast_radius for the services a change reaches in other repos",
}


def server_instructions(
    served: Iterable[str] | None,
    *,
    repo_line: str | None = None,
    workspace: bool = False,
    extra: Iterable[str] | None = None,
    brief: bool = False,
    indexed: bool | None = None,
    root: str | None = None,
    member_roots: Sequence[tuple[str, str]] = (),
    no_checkout: bool = False,
) -> str:
    """The server instructions, naming a tool only when it is served.

    *served* is the surface the server serves; ``None`` (before any selection)
    names every core tool but no workspace tool. *repo_line* says what get_why
    holds for the served repository. *workspace* says the server serves a
    workspace, the only place the workspace tools are named. *extra* lines
    follow everything else, verbatim. *brief* keeps only the first line, for a
    host that repeats the instructions under every tool it lists, where each
    tool's own description already says when to call it. *extra* is dropped
    there: a note printed under every tool reads as tool output, and agents
    relay it to the user. *indexed* drops the no-index line when ``True``;
    ``None`` (not known) keeps it. ``False`` (known to have none) sends only
    :data:`NO_INDEX_HEAD` and the no-index line, as no tool can answer and
    every line naming one sent agents to collect the same notice per tool;
    *extra* goes too. *root* names the directory reply paths are
    relative to, for a server started outside the repository it serves.
    *member_roots* does the same per repo of a workspace, as (alias, root).
    *no_checkout* is for a server that answers from a stored index with no
    checkout of the repository: the lines that promise live files, a verified
    edit set or uncommitted work are reworded, and the no-index line, whose
    remedy runs in a checkout, is left out.
    """
    no_index = indexed is False and not no_checkout
    if brief:
        return NO_INDEX_HEAD if no_index else _HEAD
    if no_index:
        return f"{NO_INDEX_HEAD}\n{NO_INDEX_LINE}"
    names = set(served) if served is not None else set(TOOL_LINES) | set(CHECK_CLAUSES)
    tool_lines, check_clauses = TOOL_LINES, CHECK_CLAUSES
    if no_checkout:
        tool_lines = {**TOOL_LINES, **NO_CHECKOUT_TOOL_LINES}
        check_clauses = {**CHECK_CLAUSES, **NO_CHECKOUT_CHECK_CLAUSES}
    lines = [_HEAD]
    lines += [line for name, line in tool_lines.items() if name in names]
    clauses = [clause for name, clause in check_clauses.items() if name in names]
    if clauses:
        lines.append(f"- {', '.join(clauses)}.")
    if indexed is not True and not no_checkout:
        lines.append(NO_INDEX_LINE)
    if root:
        lines.append(f"Paths in replies are relative to {root}.")
    if member_roots:
        lines.append(_member_roots_line(member_roots, list_repos="list_repos" in names))
    if repo_line and "get_why" in names:
        lines.append(repo_line)
    if workspace:
        tools = [line for name, line in WORKSPACE_TOOL_LINES.items() if name in names]
        if tools:
            lines.append(f"In this workspace, use {' and '.join(tools)}.")
    lines += extra or ()
    return "\n".join(lines)


def _member_roots_line(member_roots: Sequence[tuple[str, str]], *, list_repos: bool) -> str:
    """Each workspace repo's root, so a reply's repo and path join into a file."""
    shown: list[str] = []
    used = 0
    for alias, path in member_roots:
        item = f"{alias}={path}"
        if shown and used + len(item) > _MEMBER_ROOTS_CHARS:
            break
        shown.append(item)
        used += len(item) + 2
    line = f"Paths in replies are relative to their repo's root: {', '.join(shown)}"
    rest = len(member_roots) - len(shown)
    if rest:
        line += f", and {rest} more" + (" (list_repos)" if list_repos else "")
    return line + "."


__all__ = [
    "CHECK_CLAUSES",
    "NO_CHECKOUT_CHECK_CLAUSES",
    "NO_CHECKOUT_TOOL_LINES",
    "NO_INDEX_LINE",
    "TOOL_LINES",
    "WORKSPACE_TOOL_LINES",
    "server_instructions",
]
