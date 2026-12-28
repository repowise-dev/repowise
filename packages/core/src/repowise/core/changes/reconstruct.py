"""Merged changes read back from git: one per first-parent commit of HEAD.

The main line's first-parent chain is the sequence of things that landed. A
merge commit lands the commits its other parents bring in (``M^1..M^2``), with
the files it changed against its first parent; a squash or lone commit lands
itself. Rebase merges leave no grouping in git, so each rebased commit reads
as its own change.

A merge that names no change of its own (``Merge branch 'main' of …``, a
release branch brought back) often carries changes that do: squash commits
and PR merges made on the other side. Those come out as their own changes, and
the merge keeps only the commits nothing else claims; a merge left with none
is bookkeeping and is dropped. Every change's ``merged_at`` is when it reached
the main line: a change split out of a merge takes the merge's time, not the
time it landed on the branch the merge brought in.

Identity, first that applies: the Perforce changelist a git-p4 or p4-fusion
mirror wrote into the message (:mod:`repowise.core.changelist`), the PR or MR
number the message names (:func:`~repowise.core.forges.changes.change_number`),
a Gerrit ``Change-Id`` trailer, the merge commit, the commit.

Git calls per run: the first-parent walk with ``--numstat``; when it met a
merge, one metadata walk over the commits merges brought in; and when a merge
was split, one ``--numstat`` read of the commits split out of it. A read of the
whole window takes the rows the index already holds from there.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from repowise.core.changelist import (
    changelist_number,
    split_changelist,
    without_changelist_number,
)
from repowise.core.forges import ForgeKind, change_number, get_forge

from .category import classify_change

SHAPE_MERGE = "merge"
SHAPE_SQUASH = "squash"
SHAPE_COMMIT = "commit"

KIND_PR = "pr"
KIND_CHANGE_ID = "change_id"
KIND_CHANGELIST = "changelist"
KIND_MERGE = "merge"
KIND_COMMIT = "commit"

_ID_PREFIX = {
    KIND_PR: "pr",
    KIND_CHANGE_ID: "change",
    KIND_CHANGELIST: "cl",
    KIND_MERGE: "merge",
    KIND_COMMIT: "commit",
}
_NAMED = (KIND_PR, KIND_CHANGE_ID, KIND_CHANGELIST)

_CHANGE_ID_RE = re.compile(r"^Change-Id:\s*(I[0-9a-f]{40})\s*$", re.MULTILINE)
#: Merge subjects that are boilerplate; the change's title is the body's first line.
_BOILERPLATE_MERGE = (
    "Merge pull request ",
    "Merge branch ",
    "Merge remote-tracking branch ",
    "Merged in ",
)
_AZURE_MERGED = re.compile(r"^Merged PR \d+:\s*(.+)$")
#: A git trailer's key has no digits, so an issue key (``FINERACT-2455: …``)
#: never reads as one.
_TRAILER_KEY = re.compile(r"^([A-Za-z][A-Za-z-]*):\s")
_KNOWN_TRAILERS = frozenset({"change-id", "cc", "reviewed-on"})
_GITLAB_MERGE_REF = "See merge request "
#: Shas per ``git log --no-walk`` call, well under Windows' command-line limit.
_SHA_BATCH = 200


@dataclass
class ReconstructedChange:
    change_id: str
    identity_kind: str
    identity_value: str
    shape: str
    forge: str
    forge_ref: str | None
    title: str
    merged_at: datetime | None
    head_sha: str
    author_name: str
    author_email: str
    #: Non-merge commits the change landed, newest first.
    commit_shas: list[str]
    #: ``(path, added, deleted)``, renames at their new path.
    files: list[tuple[str, int, int]]
    category: str
    #: The head commit's message body. Read by metadata sources, never stored.
    body: str = field(default="", repr=False)

    @property
    def lines_added(self) -> int:
        return sum(added for _, added, _ in self.files)

    @property
    def lines_deleted(self) -> int:
        return sum(deleted for _, _, deleted in self.files)


@dataclass(frozen=True)
class _Commit:
    sha: str
    parents: tuple[str, ...]
    author_name: str
    author_email: str
    ts: int
    subject: str
    body: str
    # Read before the mirror trailer was cut from subject and body.
    changelist: str | None = None

    @property
    def is_merge(self) -> bool:
        return len(self.parents) > 1


def _is_trailer(line: str, in_final_paragraph: bool) -> bool:
    if not (m := _TRAILER_KEY.match(line)):
        return False
    key = m.group(1).lower()
    return in_final_paragraph or key.endswith("-by") or key in _KNOWN_TRAILERS


def _body_title(body: str) -> str | None:
    """A merge body's first line that is neither a trailer nor git's own text."""
    lines = [line.strip() for line in body.strip().splitlines()]
    # Git keeps trailers in the final paragraph; a body of one paragraph is
    # the title (``fix: x``), save a known trailer such as ``Signed-off-by``.
    final = next((i for i in range(len(lines) - 1, 0, -1) if not lines[i - 1] and lines[i]), 0)
    for i, line in enumerate(lines):
        if line in ("Conflicts:", "# Conflicts:"):
            return None  # git's conflict list, kept when a merge commit is not edited
        if line and not line.startswith(_GITLAB_MERGE_REF) and not _is_trailer(line, 0 < final <= i):
            return line
    return None


def change_title(subject: str, body: str, is_merge: bool) -> str:
    """The change's title: a merge's own boilerplate subject gives way to its body."""
    if not is_merge:
        return subject
    if m := _AZURE_MERGED.match(subject):
        return m.group(1).strip()
    if subject.startswith(_BOILERPLATE_MERGE):
        return _body_title(body) or subject
    return subject


#: A squash title's trailing ``(#N)`` (GitHub) or ``(!N)`` (GitLab).
_OWN_REF_SUFFIX = re.compile(r"\s*\((?:#|!)(\d+)\)\s*$")


def without_own_ref(title: str, number: str) -> str:
    """*title* less a trailing ``(#N)``/``(!N)`` naming its own change *number*.

    Surfaces print the ref beside the title, so the forge's suffix repeats it.
    A suffix naming another change stays.
    """
    m = _OWN_REF_SUFFIX.search(title)
    if m and m.group(1) == number and m.start() > 0:
        return title[: m.start()]
    return title


def _shown_title(head: _Commit, kind: str, value: str) -> str:
    """The change's title less the ref a surface prints beside it."""
    title = change_title(head.subject, head.body, head.is_merge)
    if kind == KIND_PR:
        return without_own_ref(title, value)
    if kind == KIND_CHANGELIST:
        return without_changelist_number(title, value) or title
    return title


def change_identity(
    subject: str,
    body: str,
    sha: str,
    is_merge: bool,
    forge: ForgeKind | str,
    changelist: str | None = None,
) -> tuple[str, str, str | None]:
    """``(kind, value, forge_ref)`` in the order changelist, PR number, Change-Id, merge, commit.

    *changelist* is the number a parser read before cutting the mirror trailer
    from *subject* and *body*.
    """
    if changelist := changelist or changelist_number(f"{subject}\n{body}"):
        return KIND_CHANGELIST, changelist, f"CL {changelist}"
    number = change_number(subject, body, forge)
    if number is not None:
        return KIND_PR, str(number), get_forge(forge).format_change_ref(number)
    ids = _CHANGE_ID_RE.findall(body)
    if ids:
        return KIND_CHANGE_ID, ids[-1], None
    return (KIND_MERGE if is_merge else KIND_COMMIT), sha, None


def _folded_files(numstat_lines: list[str]) -> list[tuple[str, int, int]]:
    from repowise.core.ingestion.git_commit_index import _parse_numstat

    changes, _moved = _parse_numstat(numstat_lines)
    folded: dict[str, tuple[int, int]] = {}
    for path, added, deleted in changes:
        if path:
            a, d = folded.get(path, (0, 0))
            folded[path] = (a + added, d + deleted)
    return [(path, a, d) for path, (a, d) in folded.items()]


def _merged_files(*file_lists: list[tuple[str, int, int]]) -> list[tuple[str, int, int]]:
    return _folded_files([f"{a}\t{d}\t{p}" for files in file_lists for p, a, d in files])


def _first_parent_records(
    repo: Any, rev: str, limit: int, kept: Mapping[str, str]
) -> list[tuple[dict, list[str]]]:
    """The newest *limit* first-parent commits of *rev*, each with its numstat rows.

    *kept* are raw records of non-merge commits by sha, from the index's own
    walk of the same history; only the commits it lacks are diffed.
    """
    from repowise.core.ingestion.git_commit_index import _record_sha
    from repowise.core.ingestion.git_indexer.records import _parse_commit_record

    raw = None
    if kept:
        order = repo.git.rev_list(f"-{limit}", "--first-parent", rev).split()
        records = {sha: kept[sha] for sha in order if sha in kept}
        lacking = [sha for sha in order if sha not in kept]
        for i in range(0, len(lacking), _SHA_BATCH):
            chunk = lacking[i : i + _SHA_BATCH]
            for record in _against_first_parent(repo, "--no-walk=unsorted", *chunk):
                records[_record_sha(record)] = record
        if len(records) == len(order):
            raw = [records[sha] for sha in order]
    if raw is None:
        raw = _against_first_parent(repo, f"-{limit}", rev)
    return [parsed for record in raw if (parsed := _parse_commit_record(record)) is not None]


def _kept_records(repo: Any, cache_dir: Path | None, head: str, limit: int) -> dict[str, str]:
    """The index's records of the newest *limit* first-parent commits and all they merged."""
    from repowise.core.ingestion.git_commit_index import cached_records

    if cache_dir is None:
        return {}
    line = repo.git.rev_list(f"-{limit}", "--first-parent", head).split()
    if not line:
        return {}
    merged = repo.git.rev_list("--no-merges", head, f"^{line[-1]}").split()
    return cached_records(repo, cache_dir, head, [*line, *merged])


def _against_first_parent(repo: Any, *revisions: str) -> list[str]:
    """Raw ``--numstat`` records, a merge's against its first parent."""
    from repowise.core.ingestion.git_indexer.records import _LOG_FORMAT, _RECORD_SEP

    # ``-m`` with ``--first-parent`` diffs a merge against its first parent
    # only, on old and new git alike.
    options = ("-m", "--first-parent", "-M", "--numstat", f"--format={_LOG_FORMAT}")
    raw = repo.git.log(*options, *revisions)
    return [record for record in raw.split(_RECORD_SEP) if record.strip()]


def _graph(repo: Any, head: str, exclude: list[str]) -> dict[str, _Commit]:
    """Every commit reachable from *head* and from none of *exclude*."""
    raw = repo.git.log(
        "--format=%x00%H%x1f%P%x1f%aN%x1f%aE%x1f%ct%x1f%s%x1f%b",
        head,
        *(f"^{sha}" for sha in exclude),
    )
    graph: dict[str, _Commit] = {}
    for record in raw.split("\x00"):
        parts = record.split("\x1f")
        if len(parts) < 7:
            continue
        sha, parents, name, email, ts, subject = parts[:6]
        try:
            stamp = int(ts)
        except ValueError:
            stamp = 0
        sha = sha.strip()
        subject, body, changelist = split_changelist(subject, "\x1f".join(parts[6:]))
        graph[sha] = _Commit(
            sha, tuple(parents.split()), name, email, stamp, subject, body, changelist
        )
    return graph


def _numstats(
    repo: Any, shas: list[str], kept: Mapping[str, str]
) -> dict[str, list[tuple[str, int, int]]]:
    """Each commit's files against its first parent; *kept* as in :func:`_first_parent_records`."""
    from repowise.core.ingestion.git_indexer.records import _diff_rows

    out = {sha: _folded_files(_diff_rows(kept[sha])) for sha in shas if sha in kept}
    shas = [sha for sha in shas if sha not in out]
    for i in range(0, len(shas), _SHA_BATCH):
        raw = repo.git.log(
            "--no-walk=unsorted",
            "-m",
            "--first-parent",
            "-M",
            "--numstat",
            "--format=%x00%H",
            *shas[i : i + _SHA_BATCH],
        )
        for record in raw.split("\x00"):
            lines = record.strip().splitlines()
            if lines:
                out[lines[0].strip()] = _folded_files([ln for ln in lines[1:] if ln.strip()])
    return out


def _is_ancestor(repo: Any, sha: str, head: str) -> bool:
    try:
        repo.git.merge_base("--is-ancestor", sha, head)
    except Exception:
        return False
    return True


def _landed_by(repo: Any, sha: str, head: str) -> str:
    """The first-parent commit of *head* that landed *sha*: *sha* itself when
    it is on the main line, else the merge that brought it in.

    The newest stored change can be one split out of a merge (it shares the
    merge's time), so its head is off the main line. Reading ``sha..head``
    from there would read that merge again and store it a second time.
    """
    try:
        path = repo.git.rev_list("--first-parent", "--ancestry-path", f"{sha}..{head}").split()
    except Exception:
        return sha
    if not path:
        return sha
    oldest = path[-1]
    try:
        first_parent = repo.git.rev_parse(f"{oldest}^1")
    except Exception:
        return sha
    return sha if first_parent == sha else oldest


def _landed_at(repo: Any, sha: str, when: datetime | None) -> bool:
    """Whether first-parent commit *sha* is the merge a split-out change stored
    at *when* landed with (it takes the merge's time; see :meth:`_Builder._emit`)."""
    if when is None:
        return False
    try:
        stamp = int(repo.git.log("-1", "--format=%ct", sha).strip())
    except Exception:
        return False
    return stamp == int(when.timestamp())


def reconstruct_changes(
    repo: Any,
    forge: ForgeKind | str,
    *,
    limit: int,
    since_sha: str | None = None,
    taken: Mapping[str, str] | None = None,
    since_at: datetime | None = None,
    cache_dir: Path | None = None,
) -> list[ReconstructedChange] | None:
    """Changes landed on HEAD's first-parent line, newest first.

    *limit* bounds the first-parent commits read. With *since_sha* only
    changes after it are read; ``None`` is returned when it is no longer an
    ancestor of HEAD (a rebase or branch switch), and the caller rebuilds.
    *since_at* is that change's stored ``merged_at``: when *since_sha* is off
    the main line (a change split out of a merge), the merge that lands it must
    have that time, else the history was rewritten and ``None`` is returned.
    *taken* maps stored change ids to their head sha, so a repeated identity
    (a PR number cherry-picked twice) gets a distinct id while the change that
    holds it keeps its own across runs. *cache_dir* is where the index keeps its
    commit records, which a read of the whole window takes its rows from.
    """
    try:
        head = repo.head.commit.hexsha
    except Exception:
        return []
    if since_sha:
        if since_sha == head:
            return []
        if not _is_ancestor(repo, since_sha, head):
            return None
        landing = _landed_by(repo, since_sha, head)
        if landing != since_sha and not _landed_at(repo, landing, since_at):
            # Off the main line and brought in by a merge other than the one
            # it was stored from: the main line was rewritten around it.
            return None
        since_sha = landing
        if since_sha == head:
            return []
    rev = f"{since_sha}..{head}" if since_sha else head
    # Not for the few new commits of an update: opening the records costs more.
    kept = {} if since_sha else _kept_records(repo, cache_dir, head, limit)
    records = _first_parent_records(repo, rev, limit, kept)
    if not records:
        return []

    graph: dict[str, _Commit] = {}
    if any(header["is_merge"] for header, _ in records):
        oldest_parents = records[-1][0]["parents"]
        graph = _graph(repo, head, [*oldest_parents[:1], *([since_sha] if since_sha else [])])

    builder = _Builder(repo, forge, graph, taken, kept)
    builder.claimed.update(header["sha"] for header, _ in records)
    # Oldest first: a branch merged twice belongs to the first merge, and the
    # first holder of a repeated identity keeps the plain id.
    for header, numstat_lines in reversed(records):
        builder.landed(header, _folded_files(numstat_lines))
    builder.out.sort(key=lambda c: (c.merged_at or datetime.min.replace(tzinfo=UTC)), reverse=True)
    return builder.out


def _moment(ts: int) -> datetime | None:
    return datetime.fromtimestamp(ts, tz=UTC) if ts > 0 else None


class _Builder:
    def __init__(
        self,
        repo: Any,
        forge: ForgeKind | str,
        graph: Mapping[str, _Commit],
        taken: Mapping[str, str] | None,
        kept: Mapping[str, str],
    ) -> None:
        self.repo = repo
        self.kept = kept
        self.forge = forge
        self.graph = graph
        self.ids = dict(taken or {})
        self.claimed: set[str] = set()
        self.out: list[ReconstructedChange] = []

    def _members(self, starts: tuple[str, ...], within: set[str] | None = None) -> list[str]:
        """Commits reachable from *starts* that nothing has landed yet."""
        found: list[str] = []
        stack = list(starts)
        while stack:
            sha = stack.pop()
            if sha in self.claimed or sha not in self.graph:
                continue
            if within is not None and sha not in within:
                continue
            self.claimed.add(sha)
            found.append(sha)
            stack.extend(self.graph[sha].parents)
        return found

    def _reach(self, start: str, within: set[str]) -> set[str]:
        """Commits of *within* reachable from *start*, *start* included."""
        seen: set[str] = set()
        stack = [start]
        while stack:
            sha = stack.pop()
            if sha in seen or sha not in within:
                continue
            seen.add(sha)
            stack.extend(self.graph[sha].parents)
        return seen

    def _own(self, shas: list[str]) -> list[str]:
        own = [s for s in shas if not self.graph[s].is_merge]
        own.sort(key=lambda s: self.graph[s].ts, reverse=True)
        return own

    def landed(self, header: dict, files: list[tuple[str, int, int]]) -> None:
        """Record the change one first-parent commit landed."""
        commit = _Commit(
            header["sha"],
            tuple(header["parents"]),
            header["author_name"],
            header["author_email"],
            header["ts"],
            header["subject"],
            header["body"],
            header.get("changelist"),
        )
        kind, value, ref = self._identity(commit)
        if not commit.is_merge:
            self._emit(commit, kind, value, ref, [commit.sha], files)
            return
        members = self._members(commit.parents[1:])
        if kind in _NAMED:
            self._emit(commit, kind, value, ref, self._own(members), files)
            return
        self._split(commit, kind, value, ref, members, files)

    def _split(
        self,
        merge: _Commit,
        kind: str,
        value: str,
        ref: str | None,
        members: list[str],
        files: list[tuple[str, int, int]],
    ) -> None:
        """An unnamed merge: changes it carried come out on their own."""
        pool = set(members)
        named = sorted(
            (s for s in members if self._identity(self.graph[s])[0] in _NAMED),
            # Merges first, so a commit inside a named branch stays with it.
            key=lambda s: (not self.graph[s].is_merge, self.graph[s].ts),
        )
        if not named:
            self._emit(merge, kind, value, ref, self._own(members), files)
            return
        self.claimed.difference_update(pool)
        groups: list[tuple[_Commit, list[str]]] = []
        for sha in named:
            if sha in self.claimed:
                continue
            self.claimed.add(sha)
            node = self.graph[sha]
            inner = []
            if node.is_merge:
                # ``M^1..M^2``: what was already on the branch it merged into
                # (a squash landed there before, say) is not this merge's.
                inner = self._members(node.parents[1:], pool - self._reach(node.parents[0], pool))
            groups.append((node, inner))
        rest = self._own([s for s in members if s not in self.claimed])
        self.claimed.update(pool)
        stats = _numstats(self.repo, [node.sha for node, _ in groups] + rest, self.kept)
        for node, inner in groups:
            k, v, r = self._identity(node)
            commits = self._own(inner) if node.is_merge else [node.sha]
            # Landed on the main line when the outer merge did: a PR merged into
            # a release branch in November that reaches main in December belongs
            # to December's window, not to a window the reader already saw.
            self._emit(node, k, v, r, commits, stats.get(node.sha, []), landed=merge.ts)
        if rest:
            self._emit(merge, kind, value, ref, rest, _merged_files(*(stats.get(s, []) for s in rest)))

    def _identity(self, commit: _Commit) -> tuple[str, str, str | None]:
        return change_identity(
            commit.subject, commit.body, commit.sha, commit.is_merge, self.forge, commit.changelist
        )

    def _title(self, head: _Commit, kind: str, value: str, commits: list[str]) -> str:
        title = _shown_title(head, kind, value)
        if kind == KIND_MERGE and commits and title.startswith(_BOILERPLATE_MERGE):
            # A plain ``git merge`` leaves only git's own subject. The oldest
            # commit on the branch names the work, as its author opened it.
            return self.graph[commits[-1]].subject.strip() or title
        return title

    def _emit(
        self,
        head: _Commit,
        kind: str,
        value: str,
        ref: str | None,
        commits: list[str],
        files: list[tuple[str, int, int]],
        *,
        landed: int | None = None,
    ) -> None:
        """Record one change; *landed* is when it reached the main line, when
        that was a later first-parent commit than *head* (a split merge)."""
        change_id = f"{_ID_PREFIX[kind]}-{value}"
        if self.ids.get(change_id, head.sha) != head.sha:
            change_id = f"{change_id}-{head.sha[:12]}"
        self.ids[change_id] = head.sha
        author_name, author_email = head.author_name, head.author_email
        if head.is_merge and commits:
            # The oldest commit's author opened the branch; the merge's author
            # only pressed the button.
            oldest = self.graph[commits[-1]]
            author_name, author_email = oldest.author_name, oldest.author_email
        if head.is_merge:
            shape = SHAPE_MERGE
        elif kind == KIND_PR:
            shape = SHAPE_SQUASH
        else:
            shape = SHAPE_COMMIT
        title = self._title(head, kind, value, commits)
        self.out.append(
            ReconstructedChange(
                change_id=change_id,
                identity_kind=kind,
                identity_value=value,
                shape=shape,
                forge=str(ForgeKind(self.forge)),
                forge_ref=ref,
                title=title,
                merged_at=_moment(head.ts if landed is None else landed),
                head_sha=head.sha,
                author_name=author_name,
                author_email=author_email,
                commit_shas=commits,
                files=files,
                category=classify_change(title, files).category,
                body=head.body,
            )
        )


__all__ = [
    "KIND_CHANGELIST",
    "KIND_CHANGE_ID",
    "KIND_COMMIT",
    "KIND_MERGE",
    "KIND_PR",
    "SHAPE_COMMIT",
    "SHAPE_MERGE",
    "SHAPE_SQUASH",
    "ReconstructedChange",
    "change_identity",
    "change_title",
    "reconstruct_changes",
]
