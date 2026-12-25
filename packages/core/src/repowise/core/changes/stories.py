"""The few stories of a window: changes whose titles and files say they belong together.

A window's largest changes one by one say little ("resolve C# calls by type",
"resolve Rust calls by type", ...). :func:`window_stories` groups them by what
each change says of itself, and by where it worked. No model is called and no
intent is guessed, so a group needs both kinds of evidence:

* **the words**: every title of a story holds the same words, once its type,
  scope, issue numbers, language names and words that say nothing ("add", "fix",
  "support") are left out. Words few other titles of the window use weigh more
  (:data:`WAYS` has the three ways to pass);
* **the place**: its changes are joined by code files or folders they share,
  leaving out the ones a large part of the window touches.

Titles that say nothing ("fix", "wip", a branch name on every merge) are grouped by folder instead. A
type, a scope, a component or a date alone never makes a story, and a change
that fits none stays out: no story is better than a false one.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cache
from itertools import pairwise
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from repowise.core.fts_query import STOP_WORDS

if TYPE_CHECKING:
    from repowise.core.changes.ranking import ChangeFacts

#: Stories told, at most.
STORIES_MAX = 3
#: Paths named per story.
STORY_PATHS = 3

#: Kinds of change that tell no story of the code: version bumps, releases,
#: notes. ``feat(docs)`` is a feature, so it still counts.
QUIET_CATEGORIES = frozenset({"deps", "docs", "test", "chore"})


@dataclass(frozen=True, slots=True)
class _Way:
    """What a group whose titles share words this way needs to be a story."""

    #: How much of an average title, by weight, the shared words must be.
    share: float
    changes: int


#: ``words``: any two or more shared words, which must then be most of the
#: title. ``phrase``: two words side by side in every title ("dark mode") name a
#: thing, so less of the title will do, over more changes. ``word``: a single one.
WAYS = {"words": _Way(0.5, 2), "phrase": _Way(0.25, 3), "word": _Way(0.4, 3)}
#: Changes in one folder whose titles say nothing, for a story named by the folder.
UNTITLED_CHANGES = 3
#: A file or folder more than this share of the window's changes touch joins
#: nothing, and a single word more than half of it use names no topic.
COMMON_SHARE = 0.2
#: Below this many changes a file, folder or word is never called common.
COMMON_MIN = 3

_PREFIX = re.compile(r"^\s*(?:\[[^\]]*\]\s*|[a-z]+(?:\([^)]*\))?!?:\s*)+", re.IGNORECASE)
#: "Fixes #12:" before the title proper.
_CLOSES = re.compile(
    r"^\s*(?:fix|close|resolve)(?:e?[sd])?:?\s+(?:[#!]\d+[\s,]*)+:?\s*", re.IGNORECASE
)
_ISSUE = re.compile(r"\(?(?:\bgh-|[#!])\d+\)?|\b[A-Z][A-Z0-9]+-\d+\b")
_WORD = re.compile(r"[^\W\d_](?:[\w+#.]*[\w+#])?")
#: Longest first, so "ations" is tried before "s".
_ENDINGS = (
    "ations",
    "ation",
    "ions",
    "ion",
    "ings",
    "ing",
    "ies",
    "ers",
    "er",
    "ed",
    "es",
    "s",
    "e",
)
#: Words of a title that say that something changed, not what.
_NOTHING = """
add adds added adding allow allows bug bugfix bugfixes bugs bump change changed changes clean
cleanup close closes commit commits correct correctly do edit final fix fixed fixes fixing followup
followups further general give gives handle handles handling implement improve improved improvement
improvements improves initial introduce issue issues keep keeps let lets make makes making merge
minor misc miscellaneous more move new now only own patch pr pull ref refactor refactored refactoring
refs release remove removed removes rename request revert review set sets show shows small some stop
stuff support supported supports temp tests tidy tidyup tidyups tmp try tweak tweaks typo typos
update updated updates updating upgrade use uses using various version wip work works
after all also before between both each even every first fully into its last left long longer name
names next off one open other out over per right same so step still than them then under until up
when where which while without yet
"""
_SAYS_NOTHING = frozenset(_NOTHING.split())


@dataclass(frozen=True, slots=True)
class Story:
    title: str
    #: Every change of the story, most production lines first.
    changes: list[str]
    #: The files most of them touched, else the folders.
    paths: list[str]
    #: The evidence, in one line.
    why: str


@cache
def _languages() -> frozenset[str]:
    """Every one-word language name: which language a change is for is a detail
    of the story it belongs to."""
    from repowise.core.ingestion.languages.registry import REGISTRY

    return frozenset(
        s.display_name.lower() for s in REGISTRY.all_specs() if " " not in s.display_name
    )


@cache
def _code_suffixes() -> tuple[str, ...]:
    from repowise.core.ingestion.languages.registry import REGISTRY

    return tuple(REGISTRY.all_code_extensions())


@dataclass(frozen=True, slots=True)
class _Word:
    text: str
    #: What it is matched by; ``None`` for a word that says nothing.
    key: str | None
    start: int
    end: int

    @property
    def same(self) -> str:
        return self.key or self.text.lower()


def _key(text: str) -> str | None:
    word = text.lower()
    if len(word) < 3 or word in STOP_WORDS or word in _SAYS_NOTHING or word in _languages():
        return None
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)] + ("y" if ending == "ies" else "")
    return word


def plain_title(title: str) -> str:
    """*title* without its type, scope, tags and issue numbers."""
    named = _PREFIX.sub("", _CLOSES.sub("", _PREFIX.sub("", title)))
    return " ".join(_ISSUE.sub(" ", named).split()).rstrip(" ,.;:")


@dataclass(frozen=True, slots=True)
class _Told:
    """One change as the grouping reads it."""

    change_id: str
    title: str
    words: list[_Word]
    keys: frozenset[str]
    #: The words that stand side by side, as pairs.
    pairs: frozenset[frozenset[str]]
    #: Production lines by code file, and those files' folders.
    files: Mapping[str, int]
    folders: frozenset[str]
    #: The words of the whole title, type and scope too, no numbers.
    said: tuple[str, ...]

    @property
    def lines(self) -> int:
        return sum(self.files.values())

    @property
    def places(self) -> set[str]:
        """Its files and folders, a folder told by its last slash."""
        return {*self.files, *(f"{d}/" for d in self.folders)}


def _told(change: ChangeFacts) -> _Told | None:
    # Ceiling: a change to markup, styles or data files alone tells no story.
    files = {p: n for p, n in change.files.items() if p.lower().endswith(_code_suffixes())}
    if not files or change.category in QUIET_CATEGORIES:
        return None
    title = plain_title(change.title)
    words = [_Word(m.group(), _key(m.group()), *m.span()) for m in _WORD.finditer(title)]
    keys = [w.key for w in words]
    pairs = {frozenset(p) for p in pairwise(keys) if None not in p}
    return _Told(
        change.change_id,
        title,
        words,
        frozenset(k for k in keys if k),
        frozenset(p for p in pairs if len(p) == 2),  # type: ignore[arg-type]
        files,
        frozenset(str(PurePosixPath(p).parent) for p in files),
        tuple(_WORD.findall(_ISSUE.sub(" ", change.title.lower()))),
    )


def _without_repeats(changes: Sequence[_Told]) -> list[_Told]:
    """*changes*, with a title written word for word more than once read as one
    that says nothing: a branch name, a template, a routine."""

    times = Counter(c.said for c in changes)
    return [
        replace(c, keys=frozenset(), pairs=frozenset()) if times[c.said] > 1 else c for c in changes
    ]


# -- grouping ------------------------------------------------------------------------


class _Window:
    """The window's changes, with how common each word, file and folder is in it."""

    def __init__(self, changes: Sequence[_Told]) -> None:
        self.changes = changes
        self.limit = max(COMMON_MIN, len(changes) * COMMON_SHARE)
        self.holding: dict[str, set[int]] = defaultdict(set)
        for i, c in enumerate(changes):
            for key in c.keys:
                self.holding[key].add(i)
        self._places = Counter(p for c in changes for p in c.places)
        self._weight = {
            key: math.log((len(changes) + 1) / len(held)) for key, held in self.holding.items()
        }

    def weight(self, keys: Iterable[str]) -> float:
        # Summed in one order: a sum of floats depends on it, and a set has none.
        return sum(self._weight[k] for k in sorted(keys))

    def joined(self, members: Iterable[int]) -> list[int]:
        """The largest part of *members* held together by shared places. One a
        large part of the window touches holds nothing, unless most of those
        that touch it are members: a small window's story is a large part of it."""
        at: dict[str, list[int]] = defaultdict(list)
        places = {i: self.changes[i].places for i in members}
        for i, found in places.items():
            for p in found:
                at[p].append(i)
        for p, held in list(at.items()):
            if self.limit < self._places[p] >= 2 * len(held):
                at[p] = []
        best: list[int] = []
        left = set(places)
        for first in sorted(places):
            if first not in left:
                continue
            left.discard(first)
            part = [first]
            for i in part:  # grows as it is read
                near = {j for p in places[i] for j in at[p]} & left
                left -= near
                part += sorted(near)
            if len(part) > len(best):
                best = part
        return best


def _shared_words(window: _Window) -> set[tuple[frozenset[str], str]]:
    """``(words two or more titles share, which of WAYS they share them)``."""
    found: set[tuple[frozenset[str], str]] = set()
    for key, held in window.holding.items():
        if len(held) <= max(COMMON_MIN, window.limit / 2):
            found.add((frozenset((key,)), "word"))
    for i, a in enumerate(window.changes):
        for j in {j for k in a.keys for j in window.holding[k] if j > i}:
            b = window.changes[j]
            if len(both := a.keys & b.keys) >= 2:
                found.add((both, "words"))
            found.update((pair, "phrase") for pair in a.pairs & b.pairs)
    return found


@dataclass(frozen=True, slots=True)
class _Group:
    members: list[int]
    #: The words its titles share; empty when they say nothing.
    keys: frozenset[str]
    score: float


def _score(window: _Window, members: Sequence[int], share: float) -> float:
    """More changes and closer titles first. Lines count by their logarithm, so
    one huge change never outranks a real group."""
    lines = sum(window.changes[i].lines for i in members)
    return math.log2(1 + len(members)) * (0.3 + share) * (1 + math.log10(1 + lines))


def _by_words(window: _Window) -> Iterable[_Group]:
    """The largest group of each set of shared words."""
    largest: dict[frozenset[str], _Group] = {}
    whole = [window.weight(c.keys) for c in window.changes]
    for keys, name in _shared_words(window):
        way, weight = WAYS[name], window.weight(keys)
        members = [
            i
            for i in sorted(set.intersection(*(window.holding[k] for k in keys)))
            if (name != "phrase" or keys in window.changes[i].pairs)
            and weight >= way.share * whole[i]
        ]
        if len(members) >= way.changes and len(part := window.joined(members)) >= way.changes:
            share = weight * len(part) / sum(whole[i] for i in part)
            group = _Group(part, keys, _score(window, part, share))
            if keys not in largest or len(part) > len(largest[keys].members):
                largest[keys] = group
    return largest.values()


def _by_folder(window: _Window) -> Iterable[_Group]:
    at: dict[str, list[int]] = defaultdict(list)
    for i, c in enumerate(window.changes):
        if not c.keys:
            at[str(PurePosixPath(max(c.files, key=lambda p: (c.files[p], p))).parent)].append(i)
    for folder, members in at.items():
        if folder != "." and len(members) >= UNTITLED_CHANGES:
            yield _Group(members, frozenset(), _score(window, members, 0.0))


def _best(window: _Window) -> list[_Group]:
    """The top groups, no change in two of them."""
    groups = sorted(
        [*_by_words(window), *_by_folder(window)],
        key=lambda g: (-g.score, sorted(g.members), sorted(g.keys)),
    )
    out: list[_Group] = []
    used: set[int] = set()
    for group in groups:
        if used.isdisjoint(group.members):
            out.append(group)
            used.update(group.members)
            if len(out) == STORIES_MAX:
                break
    return out


# -- telling -------------------------------------------------------------------------


def _common_run(a: list[_Word], b: list[_Word]) -> list[_Word]:
    """The words of *a* that *b* has in the same order (longest common subsequence)."""
    size = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in reversed(range(len(a))):
        for j in reversed(range(len(b))):
            same = a[i].same == b[j].same
            size[i][j] = size[i + 1][j + 1] + 1 if same else max(size[i + 1][j], size[i][j + 1])
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        if a[i].same == b[j].same:
            out.append(a[i])
            i, j = i + 1, j + 1
        elif size[i + 1][j] >= size[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def _quoted(title: str, start: int, end: int) -> str:
    """The part of *title* with the backtick that opens before it or closes
    after it; without any when that leaves one of a pair."""
    if title[start - 1 : start] == "`":
        start -= 1
    if title[end : end + 1] == "`":
        end += 1
    part = title[start:end]
    return part.replace("`", "") if part.count("`") % 2 else part


def _shared_title(members: Sequence[_Told], keys: frozenset[str]) -> str | None:
    """The words every title has in one order, as one title writes them: whole
    in it but for language names ("resolve C# calls by type"). ``None`` when no
    title does, as the rest would not read."""
    run = members[0].words
    for other in members[1:]:
        run = _common_run(run, other.words)
    while run and run[0].key not in keys:
        run = run[1:]
    while run and run[-1].key not in keys:
        run = run[:-1]
    if not run or not keys <= {w.key for w in run}:
        return None
    want = [w.same for w in run]
    skipped = _languages() | {"and"}
    for told in members:
        words = told.words
        for at in range(len(words) - len(want) + 1):
            if [w.same for w in words[at : at + len(want)]] == want:
                return _quoted(told.title, words[at].start, words[at + len(want) - 1].end)
        kept = [w for w in words if w.text.lower() not in skipped]
        for at in range(len(kept) - len(want) + 1):
            if [w.same for w in kept[at : at + len(want)]] == want:
                return " ".join(w.text for w in kept[at : at + len(want)])
    return None


def _paths(members: Sequence[_Told]) -> list[str]:
    """What most of *members* touched: files two or more share, else folders."""
    places: tuple[Callable[[_Told], Iterable[str]], ...] = (lambda c: c.files, lambda c: c.folders)
    for of in places:
        count = Counter(p for c in members for p in of(c))
        shared = sorted((p for p, n in count.items() if n > 1), key=lambda p: (-count[p], p))
        if shared:
            return shared[:STORY_PATHS]
    return []


def _capital(text: str) -> str:
    # "gRPC" and "iOS" are written so on purpose.
    return text[:1].upper() + text[1:] if text[:2].islower() or len(text) == 1 else text


def _tell(window: _Window, group: _Group) -> Story:
    members = sorted(
        (window.changes[i] for i in group.members), key=lambda c: (-c.lines, c.change_id)
    )
    lines = f"{sum(c.lines for c in members):,} production lines"
    paths = _paths(members)
    if not group.keys:
        folder = str(
            PurePosixPath(max(members[0].files, key=lambda p: (members[0].files[p], p))).parent
        )
        why = f"{len(members)} changes in this folder with no telling title, {lines}."
        return Story(f"Changes in {folder}", [c.change_id for c in members], paths, why)
    shared = _shared_title(members, group.keys)
    if shared:
        said = f"“{shared}”"
    else:  # the words, as the largest change writes them
        texts = dict.fromkeys(w.text.lower() for w in members[0].words if w.key in group.keys)
        said = f"the words “{' '.join(texts)}”"
    why = f"{len(members)} titles share {said} and the changes touch the same code, {lines}."
    title = _capital(shared or members[0].title)
    return Story(title, [c.change_id for c in members], paths, why)


def window_stories(changes: Sequence[ChangeFacts]) -> list[Story]:
    """The window's stories, best first; empty when its changes make none."""
    window = _Window(_without_repeats([t for t in map(_told, changes) if t is not None]))
    return [_tell(window, g) for g in _best(window)]


__all__ = ["STORIES_MAX", "Story", "plain_title", "window_stories"]
