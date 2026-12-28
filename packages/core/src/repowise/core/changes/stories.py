"""The few stories of a window: the areas its changes say they work on.

An area is the author's own word first: the scope of ``fix(workspace): ...``,
``[material-ui] ...`` or ``parser: ...``. Where most titles declare none, it is
the folder a change mostly works in. Inside an area, the changes whose titles
share a phrase ("resolve calls by type") are its main thread, and lead it.

No model is called and no intent is guessed. A type alone never makes a story,
nor a folder most of the window works in, and an area with too few changes to
matter in its window is left out: no story is better than a false one.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from repowise.core.analysis.kg_modules import GENERIC_ORG_SEGMENTS, dominant_segments
from repowise.core.fts_query import STOP_WORDS

if TYPE_CHECKING:
    from repowise.core.changes.ranking import ChangeFacts

#: Stories told, at most.
STORIES_MAX = 3
#: Paths named per story.
STORY_PATHS = 3
#: A window with fewer changes is its own list, and needs no story.
QUIET_WINDOW = 10
#: What an area needs to be a story: this many changes, and this share of the window.
AREA_CHANGES = 3
AREA_SHARE = 0.05
#: Scopes are the areas when at least this share of the titles declare one.
SCOPED_SHARE = 0.5
#: A folder that holds more of the window than this says nothing about it.
BROAD_SHARE = 0.5
#: Changes that share a phrase, each in words of its own, and their share of
#: the area, for it to be the area's main thread.
THREAD_CHANGES = 3
THREAD_SHARE = 0.1
#: Words read of one title (a squash can put its whole description there), and
#: the longest phrase looked for.
TITLE_WORDS = 40
PHRASE_WORDS = 6

#: Kinds of change that tell no story of the code. An area is left out when
#: most of its changes are of them: ``feat(docs)`` is a feature, so it counts.
QUIET_CATEGORIES = frozenset({"deps", "docs", "test", "chore"})
#: What a title opens with that says the kind of change, or its state, not where it is.
_KINDS = frozenset(
    """
    add added backport breaking bug bugfix build changed chore ci cleanup deprecated deps deps-dev docs
    doc draft enhancement feat feature fix fixed fixes hotfix improvement main maintenance major master
    merge minor misc new note patch perf poc re refactor release removed revert security skip style
    test tests todo update wip
    """.split()  # noqa: SIM905
)
#: Folders that say how a repository is laid out, not what is in them.
_NO_NAME = GENERIC_ORG_SEGMENTS | {"features", "source"}

#: ``:sparkles:`` or an emoji, before anything else.
_MARK = re.compile(r"^(?:\s|:[\w+-]+:|[^\x00-\x7f\w\s])+")
#: ``type(scope)!:``, ``[scope]`` or ``scope:``.
_DECLARED = re.compile(
    r"(?:(?P<type>[a-z]+)\((?P<scope>[^)]*)\)!?:|\[(?P<tag>[^\]]*)\]:?"
    r"|(?P<name>[^\W\d_][\w./+-]*(?:, ?[\w./+-]+)*)!?:(?=\s))\s*",
    re.IGNORECASE,
)
#: "Fixes #12:", ``[ABC-12]``: an issue, ahead of the title proper.
_ISSUE = re.compile(
    r"^\s*(?:(?i:fix|close|resolve|ref)(?i:e?[sd])?:?\s+(?:[#!]\d+[\s,]*)+(?::|--)?\s*"
    r"|[\[(]?\b[A-Z][A-Z0-9]+-\d+\b[\])]?:?\s*)+"
)
#: ``v2``, ``5.2.x``, ``release/9.0``: where a change goes to, not what it is on.
_VERSION = re.compile(r"^(?:[a-z]+[/ -])?v?\d+(?:\.[\dx]+)*$")
#: What git or a person's name puts in a title: never part of a phrase.
_NOT_SAID = re.compile(r"\(?(?:\bgh-|[#!])\d+\)?|@[\w-]+")
_ROUTINE = re.compile(r"^\s*merge\s+(?:branch|commit|pull request|remote|tag)\b", re.IGNORECASE)
_REVERT = re.compile(r"^\s*revert\b", re.IGNORECASE)
_WORD = re.compile(r"[^\W_](?:[\w+#.'/-]*[\w+#])?")


@dataclass(frozen=True, slots=True)
class Story:
    title: str
    #: Every change of the story: its main thread first, then the most production lines.
    changes: list[str]
    #: The area's folder, or for a declared scope the ones its changes work in most.
    paths: list[str]
    #: Its share of the window and its main thread, in one line.
    why: str


@cache
def _languages() -> frozenset[str]:
    """Every one-word language name: which language a change is for is a detail
    of the thread it belongs to."""
    from repowise.core.ingestion.languages.registry import REGISTRY

    return frozenset(
        s.display_name.lower() for s in REGISTRY.all_specs() if " " not in s.display_name
    )


@cache
def _code_suffixes() -> tuple[str, ...]:
    from repowise.core.ingestion.languages.registry import REGISTRY

    return tuple(REGISTRY.all_code_extensions())


def _bare(title: str) -> str:
    return _ISSUE.sub("", _MARK.sub("", title))


def _split(title: str) -> tuple[str | None, str]:
    """``(the area *title* declares, the title without what stands before it)``."""
    rest, area = _bare(title), None
    while found := _DECLARED.match(rest):
        said = found["scope"] or found["tag"] or found["name"] or ""
        # ``fix(web, server)`` is counted once, where its author put it first.
        first = said.split(",")[0].strip().lower().lstrip("@")
        named = first[:1].isalpha() and first.split()[0] not in _KINDS
        if area is None and named and not _VERSION.search(first):
            area = re.sub(r"[_\s]+", "-", first)  # ``dead_code`` is ``dead-code``
        rest = _bare(rest[found.end() :])
    return area, "" if _ROUTINE.match(rest) else rest


@dataclass(frozen=True, slots=True)
class _Told:
    """One change as the grouping reads it."""

    change_id: str
    title: str
    scope: str | None
    #: The deepest folder that holds most of its production code, ``""`` for none.
    folder: str
    lines: int
    quiet: bool


def _told(change: ChangeFacts) -> _Told:
    scope, title = _split(change.title)
    lines = sum(change.files.values())
    quiet = change.category in QUIET_CATEGORIES
    # Ceiling: translations, lock files, styles and markup name no folder.
    code = {p: n for p, n in change.files.items() if p.lower().endswith(_code_suffixes())}
    return _Told(change.change_id, title, scope, _home(code), lines, quiet)


def _above(folder: str) -> list[str]:
    """*folder* and every folder around it, the root left out."""
    path = PurePosixPath(folder)
    return [str(p) for p in (path, *path.parents) if str(p) != "."]


def _home(files: Mapping[str, int]) -> str:
    held: Counter[str] = Counter()
    for path, lines in files.items():
        for folder in _above(str(PurePosixPath(path).parent)):
            held[folder] += lines
    most = [f for f, n in held.items() if 2 * n > sum(files.values())]
    return max(most, key=len, default="")


# -- areas ---------------------------------------------------------------------------


def _by_scope(told: Sequence[_Told]) -> dict[str, list[_Told]]:
    areas: dict[str, list[_Told]] = defaultdict(list)
    for c in told:
        if c.scope:
            areas[c.scope].append(c)
    return areas


def _by_folder(told: Sequence[_Told], floor: float) -> dict[str, list[_Told]]:
    """The folders of *floor* changes or more, with a name of their own, that
    hold at most :data:`BROAD_SHARE` of the window. A folder gives way to those
    inside it that hold half of its changes: ``db/models`` says more than ``db``."""
    placed = [c for c in told if c.folder]
    no_name = _NO_NAME | dominant_segments([f"{c.folder}/_" for c in placed])
    areas: dict[str, list[_Told]] = defaultdict(list)
    for c in placed:
        for folder in _above(c.folder):
            if not {(name := PurePosixPath(folder).name), name.lower()} & no_name:
                areas[folder].append(c)
    kept: dict[str, list[_Told]] = {}
    for folder in sorted(areas, key=len, reverse=True):
        members = areas[folder]
        if not floor <= len(members) <= BROAD_SHARE * len(told):
            continue
        inside = [f for f in kept if f.startswith(f"{folder}/")]
        if 2 * sum(len(kept[f]) for f in inside) < len(members):
            for f in inside:
                del kept[f]
            kept[folder] = members
    return kept


# -- the main thread of an area ------------------------------------------------------


def _phrases(title: str) -> dict[tuple[str, ...], str]:
    """Every run of 2 to :data:`PHRASE_WORDS` words of *title*, inside one
    sentence, that starts and ends with a word that says something, as the
    title writes it. Each is read a second time without its language names, "…"
    in their place, so one change per language reads as one phrase."""
    title = _NOT_SAID.sub(";", title.replace("`", ""))
    out: dict[tuple[str, ...], str] = {}
    for part in re.split(r"[.:;!?()\[\]]+(?:\s+|$)|[;()\[\]]", title):
        words = _WORD.findall(part)[:TITLE_WORDS]
        for left_out in (frozenset(), _languages() | {"and"}):
            _runs(words, left_out, out)
    return out


def _runs(words: Sequence[str], left_out: frozenset[str], out: dict[tuple[str, ...], str]) -> None:
    kept = [i for i, w in enumerate(words) if w.lower() not in left_out]
    low = [words[i].lower() for i in kept]
    ends = [len(w) > 2 and w not in STOP_WORDS for w in low]
    for i in range(len(kept)):
        text = words[kept[i]]
        for j in range(i + 1, min(i + PHRASE_WORDS, len(kept))):
            text += (" " if kept[j] == kept[j - 1] + 1 else " … ") + words[kept[j]]
            if ends[i] and ends[j]:
                out.setdefault(tuple(low[i : j + 1]), text)


def _thread(area: str, members: Sequence[_Told]) -> tuple[str, set[str]]:
    """``(the phrase that covers most of the most titles, the changes that
    share it)``, or nothing. A title written again but for its number (a branch
    name on every merge) counts once, and a phrase that only repeats the area's
    name says nothing."""
    holding: dict[tuple[str, ...], dict[str, str]] = defaultdict(dict)
    known = set(area.lower().split())
    said = {c.change_id: re.sub(r"\d+", "", c.title.lower()).strip() for c in members}
    for c in members:
        for phrase, text in _phrases(c.title).items():
            if not known.issuperset(phrase):
                holding[phrase].setdefault(said[c.change_id], text)
    need = max(THREAD_CHANGES, THREAD_SHARE * len(members))
    real = {p: titles for p, titles in holding.items() if len(titles) >= need}
    if not real:
        return "", set()
    titles = real[max(real, key=lambda p: (len(real[p]) * len(p), p))]
    return min(titles.values()), {cid for cid, title in said.items() if title in titles}


# -- telling -------------------------------------------------------------------------


def _tell(title: str, members: Sequence[_Told], folders: Sequence[str], window: int) -> Story:
    phrase, thread = _thread(title, members)
    members = sorted(members, key=lambda c: (c.change_id not in thread, -c.lines, c.change_id))
    why = f"{len(members)} of {window} changes ({len(members) / window:.0%})"
    if thread:
        why += f", {len(thread)} of them on “{phrase}”"
    if not folders:
        held = Counter(c.folder for c in members if c.folder not in {"", *_NO_NAME})
        folders = sorted(held, key=lambda f: (-held[f], f))
    return Story(title, [c.change_id for c in members], list(folders[:STORY_PATHS]), f"{why}.")


def window_stories(changes: Sequence[ChangeFacts]) -> list[Story]:
    """The window's stories, largest first; empty when no area stands out."""
    from repowise.core.generation.concept_tree.naming import subject_title
    from repowise.core.generation.nav_titles import recase

    if len(changes) < QUIET_WINDOW:
        return []
    told = [_told(c) for c in changes if not _REVERT.match(c.title)]
    work = [c for c in told if not c.quiet]
    scoped = sum(c.scope is not None for c in work) >= SCOPED_SHARE * len(work)
    floor = max(AREA_CHANGES, AREA_SHARE * len(changes))
    named: dict[str, list[tuple[str, list[_Told]]]] = defaultdict(list)
    for name, members in (_by_scope(told) if scoped else _by_folder(told, floor)).items():
        if len(members) >= floor and 2 * sum(c.quiet for c in members) < len(members):
            title = recase(subject_title(name))
            named[title.upper() if len(title) < 3 else title].append((name, members))
    # Two areas of one title ("web/auth", "api/auth") are each told by their path.
    shown = [
        (title if len(same) == 1 else name, members, () if scoped else (name,))
        for title, same in named.items()
        for name, members in same
    ]
    shown.sort(key=lambda a: (-len(a[1]), a[0]))
    return [_tell(*area, len(changes)) for area in shown[:STORIES_MAX]]


__all__ = ["STORIES_MAX", "Story", "window_stories"]
