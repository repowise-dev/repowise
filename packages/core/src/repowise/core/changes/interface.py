"""What a window of changes did to the public interface: its two ends, compared once.

A reader who was on the commit before the window and moves to its last meets
the difference between the two, whatever happened in between: a symbol added and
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
from collections import defaultdict
from collections.abc import Container, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from repowise.core.changes import structure as st
from repowise.core.single_flight import SingleFlight

if TYPE_CHECKING:
    from repowise.core.ingestion.parse_cache import ParseCache

logger = structlog.get_logger(__name__)

#: Production files compared across a window; past it the section reads not
#: compared. Every one is parsed twice, so this bounds the seconds and memory.
MAX_WINDOW_FILES = 5000

#: The reason of a window whose commits are not all on this clone's main line.
NOT_HERE = "not every commit of this window is in this clone"
#: The reason while git fails.
UNREADABLE = "the window's two ends could not be read"


@dataclass(frozen=True, slots=True)
class Ends:
    """A window's two commits: the one its reader was on (``""`` when the
    window reaches back to the first commit), and its newest."""

    base: str
    head: str
    #: The window's change ids as one name: the rows are kept with the change
    #: behind each, and a rebuild can split a merge into other changes.
    changes: str = ""
    #: ``{head commit of a window change: the main-line commit that landed it}``.
    landed: Mapping[str, str] = field(default_factory=dict, compare=False)

    @property
    def key(self) -> str:
        """The compare's name, in the length of a commit id."""
        return hashlib.sha1(f"{self.base}..{self.head} {self.changes}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Interface:
    """The window's API rows (:func:`.structure.api_rows`), each with the
    ``change_id`` behind it; ``rows`` is ``None`` when it was not compared."""

    rows: list[dict[str, Any]] | None = None
    #: Why it was not compared.
    reason: str | None = None
    #: Production files that parsed on one side only, so were compared on
    #: neither, under both names of a renamed one.
    unparsed: list[str] = field(default_factory=list)
    #: Rows left out, as a commit that landed no change of the window made them.
    outside: int = 0
    #: The compare failed and is made again after a wait.
    failed: bool = False


def _lines(root: str, args: list[str], given: str | None = None) -> list[str]:
    """A git command's output lines, *given* on its stdin; raises when it fails."""
    from repowise.core.analysis.git_cli import run_git

    proc = run_git(["-C", root, *args], input=given)
    if proc.returncode != 0:
        raise ValueError((proc.stderr or "").strip() or f"git {args[0]} failed")
    # Not splitlines: a source line can hold a form feed.
    return proc.stdout.removesuffix("\n").split("\n") if proc.stdout else []


def window_ends(root: str, rows: Sequence[Any], indexed: str | None = None) -> Ends | None:
    """The main-line commits before and at the end of *rows*, a window's stored
    changes; ``None`` when one of them is not on the main line. Raises when git
    cannot read ``HEAD``. Blocking (git reads).

    The line is the *indexed* commit's, as the checkout may be on another
    branch or behind it; ``HEAD``'s when the store does not say or that commit
    is gone. The end is the newest commit that landed one of *rows*, the start
    the parent of the oldest.
    """
    if not rows:
        return None
    near = 2 * len(rows) + 200
    for tip in dict.fromkeys(filter(None, (indexed, "HEAD"))):
        try:
            line = _main_line(root, tip, near)
            spots = _spots(root, line, rows)
            if len(line) == near and (spots is None or max(spots) + 1 == near):
                line = _main_line(root, tip)  # the window reaches further back
                spots = _spots(root, line, rows)
        except ValueError as exc:
            if tip == "HEAD":
                raise
            logger.debug("window_line_failed", tip=tip, error=str(exc)[:200])
            continue
        if spots is not None:
            start = max(spots) + 1
            base = line[start].sha if start < len(line) else ""
            ids = " ".join(str(r.change_id) for r in rows)
            named = hashlib.sha1(ids.encode()).hexdigest()
            landed = {r.head_sha: line[i].sha for r, i in zip(rows, spots, strict=True)}
            return Ends(base, line[min(spots)].sha, named, landed)
    return None


@dataclass(frozen=True, slots=True)
class _Landing:
    """A main-line commit."""

    sha: str
    at: int
    merge: bool


def _main_line(root: str, tip: str, newest: int | None = None) -> list[_Landing]:
    """*tip* and its first parents, newest first."""
    limit = [f"-n{newest}"] if newest else []
    lines = _lines(root, ["log", "--first-parent", "--format=%H %ct %P", *limit, tip, "--"])
    split = (ln.split() for ln in lines)
    return [_Landing(sha, int(at), len(parents) > 1) for sha, at, *parents in split]


def _spots(root: str, line: Sequence[_Landing], rows: Sequence[Any]) -> list[int] | None:
    """Where on the main line each of *rows* landed; ``None`` when one did not.

    A change split out of a merge is stored with the merge's time, so the merge
    of that second landed it; of two in one second, the oldest that holds it.
    """
    from repowise.core.utc import as_utc

    place = {c.sha: i for i, c in enumerate(line)}
    merges: dict[int, list[int]] = defaultdict(list)
    for i, c in enumerate(line):
        if c.merge:
            merges[c.at].append(i)
    spots = []
    for row in rows:
        spot = place.get(row.head_sha)
        if spot is None and row.merged_at is not None:
            found = merges.get(int(as_utc(row.merged_at).timestamp()), [])
            if len(found) > 1:
                found = [i for i in found if _holds(root, line[i].sha, row.head_sha)]
            spot = found[-1] if found else None
        if spot is None:
            return None
        spots.append(spot)
    return spots


def _holds(root: str, commit: str, sha: str) -> bool:
    from repowise.core.analysis.git_cli import run_git

    return run_git(["-C", root, "merge-base", "--is-ancestor", sha, commit]).returncode == 0


def missing_history(root: str, ends: Ends, rows: Sequence[Any]) -> str | None:
    """Why this clone does not hold the whole of a window, if it does not: a
    fetch may bring the rest, so it is asked again and never kept. Blocking (git reads)."""
    between = f"{ends.base}..{ends.head}" if ends.base else ends.head
    if not {r.head_sha for r in rows} <= set(_lines(root, ["rev-list", between])):
        return NOT_HERE
    if not ends.base and _lines(root, ["rev-parse", "--is-shallow-repository"]) != ["false"]:
        return "the clone's history starts inside this window"
    return None


def _index_parses(root: str) -> ParseCache:
    """The parses the last index kept: most files of the window's newest side.
    Read only, and empty when there are none or another parser made them."""
    from repowise.core.ingestion.parse_cache import ParseCache

    cache = ParseCache(Path(root) / ".repowise")
    cache.load()
    return cache


async def compare_window(
    session: Any, repo_id: str, repo_root: Path | str, ends: Ends, rows: Sequence[Any]
) -> Interface:
    """The public declarations *ends*' head removed or changed against its base."""
    from repowise.core.analysis.change_health.sources import GitRevisionSource
    from repowise.core.changes.collect import file_origins

    root = str(repo_root)
    if not ends.base:
        return Interface([])  # its reader had nothing yet
    source = GitRevisionSource(root, hunks=False)
    pair = await asyncio.to_thread(source.resolve, f"{ends.base}..{ends.head}")
    paths = sorted({c.path for c in pair.changes})
    origins = await file_origins(session, repo_id, paths)
    production = [p for p in paths if origins[p] == "production"]
    inputs = await st.api_inputs(
        session,
        repo_id,
        source,
        pair,
        production,
        max_files=MAX_WINDOW_FILES,
        cache=await asyncio.to_thread(_index_parses, root),
    )
    if isinstance(inputs, str):
        return Interface(reason=inputs)
    api = await asyncio.to_thread(lambda: st.api_rows(st.api_impact(inputs), inputs))
    old_path = {new: old for old, new in pair.rename_map().items()}
    signatures = _signatures(inputs)
    behind = await asyncio.to_thread(change_behind, root, ends, api, rows, old_path, signatures)
    named = [{**row, "change_id": c} for row, c in zip(api, behind, strict=True) if c is not None]
    unparsed = {p for new in inputs.unparsed for p in (new, old_path.get(new, new))}
    return Interface(named, unparsed=sorted(unparsed), outside=len(api) - len(named))


def _signatures(inputs: Any) -> dict[str, str]:
    """``{symbol id: how its file declared it}``, at the base where it was there."""
    return {
        s.id: s.signature or ""
        for pf in (*inputs.head_parsed, *inputs.base_parsed)
        for s in pf.symbols or ()
    }


# -- the change behind a row --------------------------------------------------------

#: One commit's patch in ``git log`` output starts at this mark.
_COMMIT = "\x01"
#: Changes whose patches are read per git call, newest first: enough to find
#: most rows in one, few enough to hold in memory.
_PATCHES = 50


def change_behind(
    root: str,
    ends: Ends,
    api: Sequence[Mapping[str, Any]],
    rows: Sequence[Any],
    old_path: Mapping[str, str] | None = None,
    signatures: Mapping[str, str] | None = None,
) -> list[str | None]:
    """The id of the window change each of *api* comes from. Blocking (git reads).

    First the main-line commit that made it: the newest between the two ends
    whose patch touches the symbol's declaration in the row's file (for a
    removal, removes it), else a line naming the symbol, else the file. Then
    the window change that commit landed, and of the several a merge carried,
    the one whose own patch reads so. ``None`` when a commit that landed none
    made the row: one with an older date lies outside the window, though
    between its ends.

    Ceilings: a signature edited on a line that does not name the symbol (a
    parameter on its own line) falls back to the file's newest change, a later
    edit further along the declaration's line reads as the declaration's, two
    classes' methods of one name are not told apart, and what was done under
    the name between two renames is credited to one of the renames.
    """
    if not api:
        return []
    seeks = _seeks(api, old_path or {}, signatures or {})
    wanted = sorted({p for s in seeks for p in s.paths})
    line = _lines(
        root,
        ["--literal-pathspecs", "rev-list", "--first-parent", "--stdin"],
        "\n".join([ends.head, *([f"^{ends.base}"] if ends.base else []), "--", *wanted]) + "\n",
    )
    carried: dict[str, list[Any]] = defaultdict(list)
    for r in rows:
        carried[ends.landed.get(r.head_sha, r.head_sha)].append(r)
    # A commit outside the window owns a row only by its declaration.
    _read_patches(root, line, wanted, seeks, carried)
    landed = [carried.get(s.found or "", []) for s in seeks]
    parts = _parts(root, rows, wanted, seeks, landed)
    out: list[str | None] = []
    for seek, part, own in zip(seeks, parts, landed, strict=True):
        if part is not None:
            out.append(_carrier(seek, part, own).change_id)
        else:
            out.append(own[0].change_id if own else None)
    return out


def _seeks(
    api: Sequence[Mapping[str, Any]], old_path: Mapping[str, str], signatures: Mapping[str, str]
) -> list[_Seek]:
    seeks = []
    for row in api:
        paths = {row["path"], old_path.get(row["path"], row["path"])}
        seeks.append(_Seek(row, paths, signatures.get(row.get("symbol_id") or "", "")))
    return seeks


def _parts(
    root: str,
    rows: Sequence[Any],
    wanted: Sequence[str],
    seeks: Sequence[_Seek],
    landed: Sequence[Sequence[Any]],
) -> list[_Seek | None]:
    """Each of *seeks* again over the patches of the changes *landed* with it,
    ``None`` where that is at most one: the merge's own patch holds every
    change's it carried, so it does not tell them apart."""
    parts = [
        seek.anew({r.head_sha for r in own} - {seek.found}) if len(own) > 1 else None
        for seek, own in zip(seeks, landed, strict=True)
    ]
    begun = [p for p in parts if p is not None]
    shas = [r.head_sha for r in rows if any(r.head_sha in p.among for p in begun)]
    _read_patches(root, shas, wanted, begun, shas)
    return parts


def _carrier(seek: _Seek, part: _Seek, landed: Sequence[Any]) -> Any:
    """Which of the changes a merge *landed* made the row *seek* found in it;
    *part* is the same search over their own patches."""
    of = {r.head_sha: r for r in landed}
    if not part.declared and seek.declared in of:
        return of[seek.declared]  # the merge's own doing, or of a commit no change claims
    if part.found:
        return of[part.found]
    # The merge's own doing, and it is no change of the window: one it carried.
    return next((r for r in landed if seek.paths & _paths(r)), landed[0])


def _paths(row: Any) -> set[str]:
    from repowise.core.changes.ranking import stored_files

    return {f["path"] for f in stored_files(row)}


def _read_patches(
    root: str,
    shas: Sequence[str],
    paths: Sequence[str],
    seeks: Sequence[_Seek],
    lesser: Container[str],
) -> None:
    """Show each of *seeks* the patches of *shas* in order, until every one has
    found its declaration; a lesser hit counts in the commits of *lesser* only."""
    for i in range(0, len(shas), _PATCHES):
        if all(s.declared for s in seeks):
            return
        batch = shas[i : i + _PATCHES]
        patches = _patches(root, batch, paths)
        for sha in batch:
            for path, lines in patches.get(sha, {}).items():
                for seek in seeks:
                    seek.read(sha, path, lines, sha in lesser)


class _Seek:
    """One row's search for the commit behind it, over patches read newest first."""

    def __init__(
        self,
        row: Mapping[str, Any],
        paths: set[str],
        signature: str,
        among: Container[str] | None = None,
    ) -> None:
        self._of = (row, paths, signature)
        #: The commits it reads; ``None`` is every one.
        self.among = among
        self.paths = paths
        self.signs = "-" if row["change"] == "removed" else "+-"
        name = re.escape(row["symbol"])
        self.names = re.compile(rf"(?<![\w$]){name}(?![\w$])")
        first = signature.split("\n")[0]
        at = self.names.search(first)
        before = first[: at.start()].split() if at else []
        lead = rf"(?<!\S){re.escape(before[-1])}\s+" if before else r"^\s*"
        self.declares = re.compile(rf"{lead}{name}(?![\w$])")
        self.declared: str | None = None
        self.named: str | None = None
        self.touched: str | None = None

    def anew(self, among: Container[str]) -> _Seek:
        """The same search, not begun, over the commits *among* only."""
        return _Seek(*self._of, among)

    @property
    def found(self) -> str | None:
        return self.declared or self.named or self.touched

    def read(self, sha: str, path: str, lines: Sequence[str], lesser: bool = True) -> None:
        if self.declared or path not in self.paths:
            return
        if self.among is not None and sha not in self.among:
            return
        self.touched = self.touched or (sha if lesser else None)
        for line in lines:
            if line[0] not in self.signs or not self.names.search(line):
                continue
            self.named = self.named or (sha if lesser else None)
            if self.declares.search(line[1:]):
                self.declared = sha
                return


def _patches(
    root: str, shas: Sequence[str], paths: Sequence[str]
) -> dict[str, dict[str, list[str]]]:
    """``{commit: {path: its lines added and removed, with their sign}}``, each
    commit against its first parent; a renamed file's removed lines are under
    its old name."""
    quiet = ["-c", "core.quotePath=false", "-c", "log.showRoot=true"]
    walk = ["--no-walk=unsorted", "--first-parent", "--diff-merges=first-parent", "-M"]
    patch = [f"--format={_COMMIT}%H", "-p", "-U0", "--no-ext-diff", "--no-color"]
    prefixes = ["--src-prefix=a/", "--dst-prefix=b/"]
    # On stdin: a wide window names more than a Windows command line holds.
    wanted = "\n".join([*shas, "--", *paths]) + "\n"
    args = ["--literal-pathspecs", *quiet, "log", *walk, *patch, *prefixes, "--stdin"]
    out: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    sha, side, in_hunk = "", {"-": "", "+": ""}, False
    for line in _lines(root, args, wanted):
        if line.startswith(_COMMIT):
            sha, in_hunk = line[1:].strip(), False
        elif line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line[:1] in ("+", "-"):
            out[sha][side[line[0]]].append(line)
        elif not in_hunk and line.startswith(("--- a/", "+++ b/")):
            side[line[0]] = line[6:].rstrip("\t")
    return out


# -- kept between requests ------------------------------------------------------------


#: Failed compares: not stored, as git may recover, and not repeated by a page
#: that polls for one.
_RUNS: SingleFlight[None] = SingleFlight("window_interface_failed")


def failed(repo_id: str, ends: Ends) -> None:
    """Remember that the compare of *ends* failed, so it waits before the next try."""
    _RUNS.failed((repo_id, ends.key))


async def kept(session: Any, repo_id: str, ends: Ends, version: int) -> Interface | None:
    """The compare of *ends* a request already made, or ``None``."""
    from repowise.core.persistence.crud import get_change_shapes

    if _RUNS.cooling((repo_id, ends.key)):
        return Interface(reason=UNREADABLE, failed=True)
    data = (await get_change_shapes(session, repo_id, [ends.key], version)).get(ends.key)
    if data is None:
        return None
    return Interface(
        data.get("rows"),
        data.get("reason"),
        list(data.get("unparsed") or []),
        int(data.get("outside") or 0),
    )


async def keep(session: Any, repo_id: str, ends: Ends, found: Interface, version: int) -> None:
    from repowise.core.persistence.crud import keep_change_shapes

    await keep_change_shapes(session, repo_id, {ends.key: asdict(found)}, version)


__all__ = [
    "MAX_WINDOW_FILES",
    "Ends",
    "Interface",
    "change_behind",
    "compare_window",
    "failed",
    "keep",
    "kept",
    "missing_history",
    "window_ends",
]
