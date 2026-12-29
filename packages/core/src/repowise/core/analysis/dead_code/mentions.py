"""Which files write a name or name a path, answered from one walk over the texts.

Every step that asks "is this written somewhere" asks :class:`Mentions`; what
an answer means for a finding is decided by the caller. A text is split once
into its distinct words (:func:`words`), and every kind of token is read from
those words, so another kind needs no second scan.

A name is asked for as it is written (:meth:`Mentions.writers`) or in any
casing (:meth:`Mentions.spellers`); a file by its path (:meth:`Mentions.namers`).
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath
from typing import NamedTuple

from ...ingestion.languages.js_config_values import root_dir_literal
from ...ingestion.models import TS_JS_LANGUAGES
from .constants import is_tool_config
from .token_cache import scanned_sets

#: Identifier shape, matched over raw bytes so nothing has to be decoded — the
#: scan covers every indexed file, and decoding them all would dominate it.
#: ASCII-only is deliberate: a non-ASCII identifier that fails to match can
#: only under-suppress, which is the safe direction.
IDENTIFIER_RE = re.compile(rb"[A-Za-z_][A-Za-z0-9_]{2,}")

#: Identifier shape for JavaScript / TypeScript family (.js, .ts, .jsx, .tsx, .mjs, .cjs, .svelte, .vue, .astro).
#: Admits `$` anywhere in the identifier and allows length >= 1.
JS_IDENTIFIER_RE = re.compile(rb"[A-Za-z_$][A-Za-z0-9_$]*")

#: Shortest name this check can answer for. :data:`IDENTIFIER_RE` needs three
#: characters, so a two-character name matches nowhere — including on its own
#: declaration. Reading that as "the name appears nowhere" would turn the
#: strongest verdict into the least reliable one, so a name this short is
#: treated as a question we cannot ask rather than as an answer.
MIN_ANSWERABLE_NAME_LEN = 3
MIN_ANSWERABLE_NAME_LEN_JS = 1

_JS_TS_EXTENSIONS: frozenset[str] = frozenset(
    {".astro", ".cjs", ".cts", ".js", ".jsx", ".mjs", ".mts", ".svelte", ".ts", ".tsx", ".vue"}
)


def _is_js_ts(path: str | None) -> bool:
    if not path:
        return False
    return PurePosixPath(path).suffix.lower() in _JS_TS_EXTENSIONS


def searchable_token(name: str, path: str | None = None, language: str | None = None) -> bytes:
    """The searchable form of *name*, or empty when the scan cannot find it.

    The one rule is that the result must be something the identifier scan
    would actually match, because a token the scan cannot produce is absent
    from every file including the one that declares it — and reading that as
    "the name appears nowhere" would turn the strongest verdict into the least
    reliable one. Two shapes fail it, for different reasons:

    * a non-ASCII name, since ``encode(errors="ignore")`` drops characters
      rather than failing and would search for ``caf`` on behalf of ``café``,
      letting an unrelated ``caf`` elsewhere read as a use;
    * a name carrying a character the identifier shape does not admit, such as
      the ``$`` in a JVM synthetic name, which the scan would only ever see as
      two shorter tokens (JavaScript and TypeScript admit ``$``).
    """
    encoded = name.encode("ascii", "ignore")
    if encoded.decode("ascii") != name:
        return b""
    is_js = (
        _is_js_ts(path)
        if path is not None
        else (language in TS_JS_LANGUAGES if language is not None else False)
    )
    if is_js:
        if len(encoded) < MIN_ANSWERABLE_NAME_LEN_JS or not JS_IDENTIFIER_RE.fullmatch(encoded):
            return b""
        return encoded
    if len(encoded) < MIN_ANSWERABLE_NAME_LEN or not IDENTIFIER_RE.fullmatch(encoded):
        return b""
    return encoded


#: A path-shaped run of bytes: what a manifest, build script or doc writes when
#: it names a file. It must hold a ``.`` or a ``/`` (every key does), so the
#: regex engine skips plain words instead of handing each one to Python.
#: Whether a run names a candidate is decided by the lookup. The lookbehind and
#: possessive run only skip starts inside a word, which can never be leftmost:
#: same matches, without rescanning each word from every one of its letters.
_PATH_TOKEN_RE = re.compile(rb"(?<![A-Za-z0-9_@~+\-])[A-Za-z0-9_@~+\-]*+[./][A-Za-z0-9_.@~+\-/]*")

#: Names joined by dashes (``user-avatar``), which the identifier shape splits.
_DASHED_RE = re.compile(rb"(?<![A-Za-z0-9_$])[A-Za-z0-9_$]++(?:-[A-Za-z0-9_$]++)+")

#: Every byte a name or a path can hold; the rest separates words. Widening it
#: is safe: the patterns above decide what a word holds.
_WORD_BYTES = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_$@~+-./")
_SEPARATORS_BLANKED = bytes(b if b in _WORD_BYTES else 0x20 for b in range(256))
#: A long text is split in pieces of about this size, so that neither its copy
#: nor its repeated words are held whole.
_PIECE_BYTES = 1 << 18


class Words(NamedTuple):
    """The distinct tokens one text writes."""

    #: Its identifiers, in the shape of its language.
    names: frozenset[bytes]
    #: Identifiers of the plain shape that a JS name with ``$`` holds
    #: (``foo`` in ``foo$bar``) and that are not in :attr:`names`.
    parts: frozenset[bytes]
    #: Its path-shaped tokens.
    paths: frozenset[bytes]
    #: Its names joined by dashes, those inside a path too.
    dashed: frozenset[bytes]


def words(blob: bytes, path: str = "") -> Words:
    """The tokens of *blob*, the text of *path*, scanned once per bytes."""
    is_js = _is_js_ts(path)
    return Words(
        *scanned_sets("js_words" if is_js else "words", blob, lambda: split_words(blob, is_js))
    )


def split_words(blob: bytes, is_js: bool) -> Words:
    """:func:`words` of a text that is not kept between runs."""
    # Splitting in C and matching each distinct word once is about twice as
    # fast as matching the text itself.
    distinct = _distinct_words(blob)
    text = b"\n".join(distinct)
    names = frozenset((JS_IDENTIFIER_RE if is_js else IDENTIFIER_RE).findall(text))
    parts = IDENTIFIER_RE.findall(b"\n".join(n for n in names if b"$" in n)) if is_js else ()
    return Words(
        names,
        frozenset(parts) - names,
        frozenset(_PATH_TOKEN_RE.findall(text)),
        frozenset(_DASHED_RE.findall(b"\n".join(w for w in distinct if b"-" in w))),
    )


_SPELLED_RE = re.compile(r"[A-Za-z0-9_$.\-]+")


def any_casing(name: str) -> bytes:
    """What every spelling of *name* shares: ``UserAvatar``, ``user_avatar`` and
    ``user-avatar`` are one. Empty for a name :func:`words` cannot find."""
    if len(name) < MIN_ANSWERABLE_NAME_LEN or not _SPELLED_RE.fullmatch(name):
        return b""
    return name.encode("ascii").lower().translate(None, b"_-.")


def _distinct_words(blob: bytes) -> set[bytes]:
    found: set[bytes] = set()
    start = 0
    while start < len(blob):
        # Cut at a line end, which no word crosses.
        end = blob.find(b"\n", start + _PIECE_BYTES)
        end = len(blob) if end < 0 else end
        found.update(blob[start:end].translate(_SEPARATORS_BLANKED).split())
        start = end
    return found


def _path_keys(path: str) -> list[str]:
    """The spellings that name *path*: the repo-relative path, the path without
    its extension, and its ``dir/basename.ext`` tail.

    Never the bare stem. ``index``, ``main`` and ``utils`` name a file in every
    directory, and a stem cannot tell a mention from a coincidence. So the
    extension-less form is kept only while it still carries a directory, and a
    root-level file with no extension (a bare word) has no key at all.
    """
    keys = [path] if ("/" in path or "." in path) else []
    stem, dot, ext = path.rpartition(".")
    if dot and "/" in stem and "/" not in ext:
        keys.append(stem)
    parent, slash, base = path.rpartition("/")
    if slash:
        keys.append(f"{parent.rpartition('/')[2]}/{base}")
    return keys


def _token_spellings(token: str) -> list[str]:
    """What a path-shaped *token* could be naming.

    Every suffix that starts after a ``/``, so ``./src/a.ts``, ``../src/a.ts``
    and an absolute path all reach ``src/a.ts``; and each suffix without its
    extension, so a build output (``src/a.js``) names its source (``src/a.ts``)
    through the shared extension-less key.
    """
    token = token.strip(".")
    out: list[str] = []
    start = 0
    while True:
        suffix = token[start:]
        if suffix:
            out.append(suffix)
            stem, dot, ext = suffix.rpartition(".")
            if dot and stem and "/" not in ext:
                out.append(stem)
        slash = token.find("/", start)
        if slash < 0:
            return out
        start = slash + 1


def _tail_wanted(token: str, tails: set[str]) -> bool:
    """Whether *token*'s last segment, with or without its extension, is in *tails*."""
    tail = token.strip(".").rpartition("/")[2]
    return tail in tails or tail.rpartition(".")[0] in tails


def _targets_named_by(
    token: str, wanted: dict[str, set[str]], tails: set[str], base: str
) -> set[str]:
    """The targets one path-shaped *token* names, through any of its spellings.

    A tool resolves a relative path against the directory of the file that
    writes it (``setupFiles: ["./vitest.setup.ts"]`` in ``src/vitest.config.ts``
    is ``src/vitest.setup.ts``), so that resolution is one more spelling.
    """
    if not _tail_wanted(token, tails):
        return set()
    spellings = _token_spellings(token)
    if base and not token.startswith("/"):
        # Not through ``_token_spellings``: its dot strip would eat the
        # leading dot of a dot-directory (``.changeset/``).
        resolved = posixpath.normpath(f"{base}/{token}")
        spellings += [resolved, resolved.rpartition(".")[0]]
    return {target for spelling in spellings for target in wanted.get(spelling, ())}


def _lone_keys(path: str) -> set[str]:
    """The names that may mean *path* without its folder: its file name, and that
    without its suffix when it still looks like a file (``user.avatar``)."""
    base = path.rpartition("/")[2]
    return {name for name in (base, base.rpartition(".")[0]) if "." in name.strip(".")}


class _Targets:
    """The *targets* a path-shaped token can name.

    *files* counts how many files have each file name; with it, a target whose file
    name no other file has is named without its folder too (:meth:`named_alone_by`).
    """

    def __init__(self, targets: Iterable[str], files: Mapping[str, int] | None = None) -> None:
        targets = list(targets)
        # ``user.avatar`` may mean ``user.avatar.ts`` or ``user.avatar.js``: it names both.
        self._alone: dict[str, set[str]] = {}
        for target in targets if files else ():
            if files[target.rpartition("/")[2]] == 1:
                for key in _lone_keys(target):
                    self._alone.setdefault(key, set()).add(target)
        self._wanted: dict[str, set[str]] = {}
        for target in targets:
            for key in _path_keys(target):
                self._wanted.setdefault(key, set()).add(target)
        # The last segment of every key, checked before any suffix work: nearly
        # every path-shaped token in a repository names none of the targets.
        self._tails = {key.rpartition("/")[2] for key in self._wanted}
        # Tokens whose last segment is no target's: the same paths recur across
        # a repository, so each is ruled out once rather than once per file.
        self._unnamed: set[bytes] = set()

    def named_by(self, tokens: frozenset[bytes], writer: str) -> set[str]:
        """The targets the path-shaped *tokens* of the file *writer* name."""
        found: set[str] = set()
        if not self._wanted:
            return found
        base = writer.rpartition("/")[0]
        for token in tokens - self._unnamed:
            text = token.decode("ascii")
            if _tail_wanted(text, self._tails):
                found.update(_targets_named_by(text, self._wanted, self._tails, base))
            else:
                self._unnamed.add(token)
        return found

    def named_alone_by(self, tokens: frozenset[bytes]) -> set[str]:
        """The targets whose own file name ends one of *tokens*, whatever folder it gives.

        A relative path (``./setup.ts``) says which file it means, so it is none
        of these. Call after :meth:`named_by`, which rules most tokens out.
        """
        if not self._alone:
            return set()
        names = {
            token.decode("ascii").rstrip(".").rpartition("/")[2]
            for token in tokens - self._unnamed
            if not token.startswith((b"./", b"../"))
        }
        return {target for name in names & self._alone.keys() for target in self._alone[name]}


def names_path(text: bytes, writer: str, target: str) -> bool:
    """Whether *text*, a part of the file *writer*, names *target* by path."""
    return target in _Targets([target]).named_by(words(text).paths, writer)


class _Spellings:
    """The *wanted* names (:func:`any_casing`) a text writes, in whatever casing."""

    def __init__(self, wanted: set[bytes]) -> None:
        self._wanted = wanted
        # A word recurs across a repository, so it is folded the first time only.
        self._seen: set[bytes] = set()
        self._spelled: dict[bytes, bytes] = {}

    def written_in(self, text: Words) -> set[bytes]:
        if not self._wanted:
            return set()
        tokens = text.names | text.parts | text.dashed
        if new := list(tokens - self._seen):
            self._seen.update(new)
            folded = b"\n".join(new).lower().translate(None, b"_-").split(b"\n")
            self._spelled.update(
                (token, name)
                for token, name in zip(new, folded, strict=True)
                if name in self._wanted
            )
        return {self._spelled[token] for token in self._spelled.keys() & tokens}


def _with_root_dir_spelled(source_map: Mapping[str, bytes]) -> Mapping[str, bytes]:
    """*source_map* with each tool config's ``<rootDir>/`` spelled as its literal ``rootDir``.

    Jest resolves ``<rootDir>/setup.ts`` against the config's ``rootDir``
    (``"src"`` makes it ``./src/setup.ts``), so only the spelled-out path names
    the file the config loads. A config with no literal ``rootDir`` is left as
    written; so is every other file. The input is never modified.
    """
    spelled: dict[str, bytes] = {}
    for path, blob in source_map.items():
        if b"<rootDir>/" not in blob or not is_tool_config(path):
            continue
        root_dir = root_dir_literal(blob)
        if root_dir is not None:
            prefix = (
                f"{root_dir}/"
                if root_dir.startswith((".", "/"))
                else f"./{root_dir}/"
                if root_dir
                else "./"
            ).encode()
            spelled[path] = blob.replace(b"<rootDir>/", prefix)
    return {**source_map, **spelled} if spelled else source_map


class Mentions:
    """Which files of *source_map* write a name or name a path.

    :meth:`expect` notes what a later step will ask, so that the first question
    answers all of them in one walk. A question nobody announced is still
    answered, by another walk.
    """

    def __init__(self, source_map: Mapping[str, bytes]) -> None:
        self.source_map = _with_root_dir_spelled(source_map)
        self._writers: dict[bytes, set[str]] = {}
        self._part_writers: dict[bytes, set[str]] = {}
        self._spellers: dict[bytes, list[str]] = {}
        self._namers: dict[str, list[str]] = {}
        self._loose_namers: dict[str, list[str]] = {}
        # Names, paths and names in any casing: noted, and already answered.
        self._expected: tuple[set[bytes], set[str], set[bytes]] = (set(), set(), set())
        self._asked: tuple[set[bytes], set[str], set[bytes]] = (set(), set(), set())

    def expect(
        self,
        names: Iterable[bytes] = (),
        paths: Iterable[str] = (),
        spellings: Iterable[bytes] = (),
    ) -> None:
        """Note what later questions are about. Costs no scan."""
        for noted, new in zip(self._expected, (names, paths, spellings), strict=True):
            noted.update(new)

    def writers(self, names: set[bytes], *, parts: bool = False) -> dict[bytes, set[str]]:
        """The files whose text writes each of *names*, for those any file writes.

        *names* come from :func:`searchable_token`. With *parts*, a plain name
        that a JS file writes only inside a name with ``$`` counts too.
        """
        self._answer(names=names)
        found = {name: files for name in names if (files := self._writers.get(name))}
        if parts:
            for name in names & self._part_writers.keys():
                found[name] = found.get(name, set()) | self._part_writers[name]
        return found

    def spellers(self, spellings: set[bytes]) -> dict[bytes, list[str]]:
        """The files that write each of *spellings* (:func:`any_casing`), in path order."""
        self._answer(spellings=spellings)
        return {name: files for name in spellings if (files := self._spellers.get(name))}

    def namers(self, targets: set[str], *, loose: bool = False) -> dict[str, list[str]]:
        """The other files that name each of *targets* by path, in path order.

        With *loose*, those come last that write only its file name, or that name
        in another folder, when no other file has that name.
        """
        self._answer(paths=targets)
        found = {target: files for target in targets if (files := self._namers.get(target))}
        if loose:
            for target in targets & self._loose_namers.keys():
                found[target] = found.get(target, []) + self._loose_namers[target]
        return found

    def _answer(
        self,
        names: Iterable[bytes] = (),
        paths: Iterable[str] = (),
        spellings: Iterable[bytes] = (),
    ) -> None:
        """Walk the texts, unless everything in the question was asked before."""
        question = (names, paths, spellings)
        if all(asked.issuperset(q) for asked, q in zip(self._asked, question, strict=True)):
            return
        self.expect(*question)
        wanted, targets, spelled = (
            new - asked for new, asked in zip(self._expected, self._asked, strict=True)
        )
        self._expected = (set(), set(), set())
        for asked, new in zip(self._asked, (wanted, targets, spelled), strict=True):
            asked |= new
        files = Counter(path.rpartition("/")[2] for path in self.source_map) if targets else None
        self._walk(wanted, _Targets(targets, files), _Spellings(spelled))

    def _walk(self, wanted: set[bytes], targets: _Targets, spellings: _Spellings) -> None:
        for path, blob in sorted(self.source_map.items()):
            text = words(blob, path)
            # The intersection runs in C over the smaller of the two sets.
            for name in wanted & text.names:
                self._writers.setdefault(name, set()).add(path)
            for name in wanted & text.parts:
                self._part_writers.setdefault(name, set()).add(path)
            for name in spellings.written_in(text):
                self._spellers.setdefault(name, []).append(path)
            named = targets.named_by(text.paths, path)
            for target in named - {path}:
                self._namers.setdefault(target, []).append(path)
            for target in targets.named_alone_by(text.paths) - named - {path}:
                self._loose_namers.setdefault(target, []).append(path)
