"""What a window of changes did to the public interface: its two ends, compared once.

A reader who was on the window's first commit and moves to its last meets the
difference between the two, whatever happened in between: a symbol added and
removed inside the window, or changed and changed back, breaks nobody. So the
"Might break for you" section reads one base-versus-head compare by the rules
of :mod:`.structure`, over every production file the window changed, instead
of each change's own.

:func:`window_ends` finds the two commits, :func:`compare_window` reads the
rows and names the change behind each, and :func:`kept` / :func:`keep` hold
the result in ``change_shapes`` under a key of its two ends.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import structlog

from repowise.core.changes import structure as st

logger = structlog.get_logger(__name__)

#: Production files compared across a window; past it the section reads not
#: compared. Every one is parsed twice, so this bounds the seconds and memory.
MAX_WINDOW_FILES = 5000


@dataclass(frozen=True, slots=True)
class Ends:
    """A window's two commits: the one its reader was on (``""`` when the
    window reaches back to the first commit), and its newest."""

    base: str
    head: str

    @property
    def key(self) -> str:
        """The two ends as one name, in the length of a commit id."""
        return hashlib.sha1(f"{self.base}..{self.head}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Interface:
    """The window's API rows (:func:`.structure.api_rows`), each with the
    ``change_id`` behind it; ``rows`` is ``None`` when it was not compared."""

    rows: list[dict[str, Any]] | None = None
    #: Why it was not compared.
    reason: str | None = None
    #: Production files that parsed on one side only, so were compared on neither.
    unparsed: list[str] = field(default_factory=list)


def _lines(root: str, args: list[str]) -> list[str]:
    from repowise.core.analysis.git_cli import run_git

    proc = run_git(["-C", root, *args])
    if proc.returncode != 0:
        raise ValueError((proc.stderr or "").strip() or f"git {args[0]} failed")
    return proc.stdout.splitlines()


def window_ends(root: str, rows: Sequence[Any]) -> Ends | None:
    """The main-line commits before and at the end of *rows*, a window's stored
    changes; ``None`` when HEAD's main line holds none of them. Blocking (one
    git read).

    The end is the newest of the window's commits on the main line. The start
    is the parent of the deepest one. A change split out of a merge sits on a
    side branch: its merge is found by time, being the first main-line commit
    no older than it.
    """
    if not rows:
        return None
    near = 2 * len(rows) + 200
    line = _main_line(root, near)
    spots = _spots(line, rows)
    if spots and len(line) == near and max(spots) + 1 >= near:  # the window reaches further back
        line = _main_line(root)
        spots = _spots(line, rows)
    if not spots:
        return None
    start = max(spots) + 1
    return Ends(line[start][0] if start < len(line) else "", line[min(spots)][0])


def _main_line(root: str, newest: int | None = None) -> list[tuple[str, int]]:
    """``(commit, its time)`` along HEAD's first parents, newest first."""
    limit = [f"-n{newest}"] if newest else []
    lines = _lines(root, ["log", "--first-parent", "--format=%H %ct", *limit, "HEAD"])
    return [(sha, int(at)) for sha, at in (ln.split() for ln in lines)]


def _spots(line: Sequence[tuple[str, int]], rows: Sequence[Any]) -> list[int]:
    """Where on the main line each of *rows* landed."""
    from repowise.core.utc import as_utc

    place = {sha: i for i, (sha, _at) in enumerate(line)}
    spots = []
    for row in rows:
        spot = place.get(row.head_sha)
        if spot is None and row.merged_at is not None:
            landed = as_utc(row.merged_at).timestamp()
            spot = max((i for i, (_sha, at) in enumerate(line) if at >= landed), default=None)
        if spot is not None:
            spots.append(spot)
    return spots


async def compare_window(
    session: Any, repo_id: str, repo_root: Path | str, ends: Ends, rows: Sequence[Any]
) -> Interface:
    """The public declarations *ends*' head removed or changed against its base."""
    from repowise.core.analysis.change_health.sources import GitRevisionSource
    from repowise.core.changes.collect import file_origins

    root = str(repo_root)
    if not ends.base:
        if await asyncio.to_thread(_lines, root, ["rev-parse", "--is-shallow-repository"]) != ["false"]:
            return Interface(reason="the clone's history starts inside this window")
        return Interface([])  # its reader had nothing yet
    source = GitRevisionSource(root, hunks=False)
    pair = await asyncio.to_thread(source.resolve, f"{ends.base}..{ends.head}")
    paths = sorted({c.path for c in pair.changes})
    origins = await file_origins(session, repo_id, paths)
    production = [p for p in paths if origins[p] == "production"]
    inputs = await st.api_inputs(
        session, repo_id, source, pair, production, max_files=MAX_WINDOW_FILES
    )
    if isinstance(inputs, str):
        return Interface(reason=inputs)
    api = await asyncio.to_thread(lambda: st.api_rows(st.api_impact(inputs), inputs))
    old_path = {new: old for old, new in pair.rename_map().items()}
    behind = await asyncio.to_thread(change_behind, root, ends, api, rows, old_path)
    named = [{**row, "change_id": cid} for row, cid in zip(api, behind, strict=True)]
    return Interface(named, unparsed=list(inputs.unparsed))


# -- the change behind a row --------------------------------------------------------

#: One commit's patch in ``git log`` output starts at this mark.
_COMMIT = "\x01"


def change_behind(
    root: str,
    ends: Ends,
    api: Sequence[Mapping[str, Any]],
    rows: Sequence[Any],
    old_path: Mapping[str, str] = {},
) -> list[str]:
    """The id of the window change each of *api* comes from: the newest one that
    touched a line naming the symbol in the row's file (for a removal, removed
    one), else the newest that touched the file. Blocking (one git read).

    Ceiling: a signature edited on a line that does not name the symbol (a
    parameter on its own line) falls back to the file's newest change.
    """
    if not api:
        return []
    paths = {p for r in api for p in (r["path"], old_path.get(r["path"], r["path"]))}
    touched = _touched_lines(root, ends, sorted(paths))
    owner = _Owners(rows)
    out = []
    for row in api:
        mine = {row["path"], old_path.get(row["path"], row["path"])}
        name = re.compile(rf"(?<![\w$]){re.escape(row['symbol'])}(?![\w$])")
        signs = "-" if row["change"] == "removed" else "+-"
        edits = [(sha, text) for sha, path, text in touched if path in mine]
        named = (sha for sha, text in edits if text[0] in signs and name.search(text))
        sha = next(named, edits[0][0] if edits else None)
        out.append(owner.of(sha, mine))
    return out


def _touched_lines(root: str, ends: Ends, paths: Sequence[str]) -> list[tuple[str, str, str]]:
    """``(commit, path, line with its sign)`` for each line of *paths* the main
    line added or removed between *ends*, newest commit first."""
    from repowise.core.analysis.git_cli import run_git

    git = ["-C", root, "--literal-pathspecs", "-c", "core.quotePath=false", "log"]
    walk = ["--first-parent", "--diff-merges=first-parent", "--no-renames", f"--format={_COMMIT}%H"]
    patch = ["-p", "-U0", "--no-ext-diff", "--no-color"]
    # Paths on stdin: a wide window names more than a Windows command line holds.
    wanted = "\n".join([f"{ends.base}..{ends.head}", "--", *paths]) + "\n"
    proc = run_git([*git, *walk, *patch, "--stdin"], input=wanted)
    if proc.returncode != 0:
        logger.debug("window_blame_failed", error=(proc.stderr or "").strip()[:200])
        return []
    out: list[tuple[str, str, str]] = []
    sha, path, in_hunk = "", "", False
    for line in proc.stdout.split("\n"):
        if line.startswith(_COMMIT):
            sha, in_hunk = line[1:].strip(), False
        elif line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line[:1] in ("+", "-"):
            out.append((sha, path, line))
        elif not in_hunk and line.startswith(("--- a/", "+++ b/")):
            path = line[6:].rstrip("\t")
    return out


class _Owners:
    """Which window change a main-line commit belongs to."""

    def __init__(self, rows: Sequence[Any]) -> None:
        from repowise.core.changes.ranking import stored_files

        self.rows = list(rows)  # newest first
        self.by_head = {r.head_sha: r.change_id for r in reversed(self.rows)}
        self.files = {r.change_id: {f["path"] for f in stored_files(r)} for r in self.rows}

    def of(self, sha: str | None, paths: Iterable[str]) -> str:
        """The change *sha* is, else the newest that lists one of *paths* (its
        merge was split into the changes it carried), else the window's newest."""
        if sha in self.by_head:
            return self.by_head[sha]
        wanted = set(paths)
        holds = (r.change_id for r in self.rows if wanted & self.files[r.change_id])
        return next(holds, self.rows[0].change_id)


# -- kept between requests ------------------------------------------------------------


async def kept(session: Any, repo_id: str, ends: Ends, version: int) -> Interface | None:
    """The compare of *ends* a request already made, or ``None``."""
    from repowise.core.persistence.crud import get_change_shapes

    data = (await get_change_shapes(session, repo_id, [ends.key], version)).get(ends.key)
    if data is None:
        return None
    return Interface(data.get("rows"), data.get("reason"), list(data.get("unparsed") or []))


async def keep(session: Any, repo_id: str, ends: Ends, found: Interface, version: int) -> None:
    from repowise.core.persistence.crud import keep_change_shapes

    await keep_change_shapes(session, repo_id, {ends.key: asdict(found)}, version)


__all__ = [
    "MAX_WINDOW_FILES",
    "Ends",
    "Interface",
    "change_behind",
    "compare_window",
    "keep",
    "kept",
    "window_ends",
]
