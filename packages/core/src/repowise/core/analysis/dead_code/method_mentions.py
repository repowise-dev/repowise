"""Where a method's name is written, and which of those places could run it.

A call is read by the resolver: it is an edge, an open call, or a call that leaves the
repository. What is left are the places no call explains: a method handed over by name,
an event handler in markup, a name in a string or a config value. Each file is searched
only for the names still in question.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any, NamedTuple

from ...fs_walk import PRUNED_DIRS, iter_files
from ...fsutils import repo_relative
from ...git_refs import tracked_paths
from ...support_paths import DOC_EXTENSIONS
from ..git_cli import untracked_paths
from .constants import VIEW_SUFFIXES
from .mentions import words

#: Files whose text names no member: prose, styles, artwork, translations, data tables, and
#: browser code, which reaches the server through marks and hubs that hold on their own.
_NO_MEMBERS = (
    ".ai", ".css", ".csv", ".editorconfig", ".gitignore", ".jsx", ".less", ".license", ".lock", ".map",
    ".min.js", ".pdf", ".po", ".pot", ".resw", ".resx", ".rtf", ".scss", ".sln", ".slnx", ".sql",
    ".svelte", ".svg", ".ts", ".tsx", ".vue", ".xlf", ".xliff",
)  # fmt: skip
_NO_MEMBER_NAMES = frozenset({"license", "licence", "copying", "notice"})
#: Markup that binds a member by its bare name.
_MARKUP = (
    *VIEW_SUFFIXES, ".xaml", ".axaml", ".aspx", ".ascx", ".ashx", ".asax", ".master", ".html", ".htm",
    ".tt", ".ttinclude", ".t4",
)
#: Read this much of a file outside the index. One that is larger is read in part.
_READ_BYTES = 4 << 20

#: Comments, then strings: raw, verbatim (where a quote is doubled), ordinary, and a character.
_COMMENT_OR_STRING = re.compile(
    rb"(?P<comment>//[^\n]*|/\*.*?(?:\*/|\Z))"
    rb'|"""+.*?"""+|(?:@\$?|\$@)"(?:[^"]|"")*"|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])\'',
    re.DOTALL,
)
_WORD_BYTE = re.compile(rb"\w")
_CALLED = re.compile(rb"\s*(?:<[^<>()]*(?:<[^<>()]*>[^<>()]*)*>)?\s*\(")
_ON_OBJECT = re.compile(rb"(?:\.|->|::)\s*\Z")
_SUBSCRIBED = re.compile(rb"[+-]=\s*\Z")
_STRING_START = re.compile(rb"[\"'.:#%]\Z")
_STRING_END = re.compile(rb"[\"'(:]")
_CONFIG_PATH = re.compile(rb"[\w)][.:#]\Z")
_CONFIG_START = re.compile(rb"(?:^|[\s\"'=:>,\[(])\Z")
_CONFIG_END = re.compile(rb"$|[\s\"'<,\])(]")
_LOOKS_COMPOUND = re.compile(rb"_|[a-z][A-Z]")
_DECLARED_WITHIN = 40
_SNIPPET = re.compile(rb"\bsnippet:\s*([\w.-]+)")
_REGION = re.compile(rb"(?m)^[^\S\n]*(?:#region|//\s*begin-snippet:)\s+([\w.-]+)")


class Mention(NamedTuple):
    """One place that writes a name and that no call explains."""

    path: str
    line: int
    #: Written without an object before it, so only code inside the type, or a
    #: static import of it, can mean the member.
    bare: bool
    #: Followed by parameters or arguments, so it may declare a method no parser read.
    called: bool = False


class Written(NamedTuple):
    """Every place that writes one name."""

    count: int
    mentions: tuple[Mention, ...]
    #: Prose that writes it as a call.
    documented: str | None


def repository_texts(
    source_map: Mapping[str, bytes], repo_root: Path | None
) -> Iterator[tuple[str, bytes]]:
    """Every text file as ``(path, bytes)``: the indexed ones, then what else git does not ignore.

    Git is asked, so a log or a build output does not change the answer. Outside git every
    file counts.
    """
    yield from source_map.items()
    if repo_root is None:
        return
    root = Path(repo_root)
    listed = set(tracked_paths(str(root)))
    if listed:
        listed.update(untracked_paths(str(root), pathspecs=(".",)))
    else:
        listed.update(filter(None, (repo_relative(file, root) for file in iter_files(root))))
    for path in sorted(listed.difference(source_map)):
        if _names_no_member(path) or not PRUNED_DIRS.isdisjoint(path.split("/")):
            continue
        try:
            with open(root / path, "rb") as handle:
                blob = handle.read(_READ_BYTES)
        except OSError:
            continue
        if b"\0" not in blob[:4096]:
            yield path, blob


def _names_no_member(path: str) -> bool:
    low = path.lower()
    return low.endswith(_NO_MEMBERS) or low.rpartition("/")[2] in _NO_MEMBER_NAMES


class NameSearch:
    """Finds the names of methods in the texts of a repository. *suffix* ends the files of
    their language, whose comments, declarations and calls are told apart."""

    def __init__(
        self, texts: Iterable[tuple[str, bytes]], graph: Any, parsed: Mapping[str, Any], suffix: str
    ) -> None:
        self._suffix = suffix
        self._texts = dict(texts)
        self._graph = graph
        self._parsed = parsed

    def files_with(self, names: AbstractSet[str]) -> Iterator[tuple[str, bytes, list[bytes]]]:
        wanted = frozenset(name.encode() for name in names)
        for path, blob in self._texts.items():
            found = wanted & words(blob, path).names
            if found:
                yield path, blob, sorted(found)

    def embedded_in_docs(self) -> set[str]:
        """The files a documentation page takes a region of: ``snippet: name`` in the page."""
        regions = {
            name
            for path, blob in self._texts.items()
            if path.lower().endswith(".md") and b"snippet:" in blob
            for name in _SNIPPET.findall(blob)
        }
        if not regions:
            return set()
        return {
            path
            for path, blob in self._texts.items()
            if path.endswith(self._suffix) and not regions.isdisjoint(_REGION.findall(blob))
        }

    def written(self, names: AbstractSet[str]) -> dict[str, Written]:
        """What the repository writes of each of *names*."""
        counts: dict[bytes, int] = defaultdict(int)
        mentions: dict[bytes, list[Mention]] = defaultdict(list)
        documented: dict[bytes, str] = {}
        for path, blob, found in self.files_with(names):
            low = path.lower()
            prose = low.endswith(tuple(DOC_EXTENSIONS))
            code = _Code(path, blob, self._declared(path), self._calls(path)) if low.endswith(self._suffix) else None
            for name in found:
                spots = list(_places(blob, name))
                counts[name] += len(spots)
                if prose:
                    if any(_CALLED.match(blob, at + len(name)) for at in spots):
                        documented.setdefault(name, path)
                elif code is not None:
                    mentions[name] += code.unexplained(name, spots)
                elif not _names_no_member(path) and "changelog" not in low:
                    mentions[name] += _in_text(path, blob, name, spots)
        return {
            name.decode(): Written(count, tuple(mentions[name]), documented.get(name))
            for name, count in counts.items()
        }

    def _declared(self, path: str) -> dict[bytes, list[int]]:
        """The first line of each declaration of a name in *path*."""
        out: dict[bytes, list[int]] = defaultdict(list)
        if self._graph.has_node(path):
            for _, node, edge in self._graph.out_edges(path, data=True):
                data = self._graph.nodes[node]
                if edge.get("edge_type") == "defines" and data.get("start_line"):
                    out[(data.get("name") or "").encode()].append(data["start_line"])
        return out

    def _calls(self, path: str) -> dict[bytes, list[int]] | None:
        """The lines of the calls of each name in *path*, None for a file no parser read.

        A call in the body of a type, outside every member, is left out: the graph keeps
        no edge for one to a method of that type.
        """
        parsed = self._parsed.get(path)
        if parsed is None:
            return None
        out: dict[bytes, list[int]] = defaultdict(list)
        for call in parsed.calls:
            caller = self._graph.nodes.get(call.caller_symbol_id, {})
            if caller.get("kind") in ("method", "function", "variable", "property", "field"):
                out[call.target_name.encode()].append(call.line)
        return out


class _Code:
    """One file of the language, asked which places of a name nothing explains."""

    def __init__(
        self,
        path: str,
        blob: bytes,
        declared: Mapping[bytes, list[int]],
        calls: Mapping[bytes, list[int]] | None,
    ) -> None:
        self._path = path
        self._blob = blob
        self._declared = declared
        self._calls = calls or {}
        self._spans = [(m.start(), m.end(), m["comment"] is not None) for m in _COMMENT_OR_STRING.finditer(blob)]
        self._newlines = [m.start() for m in re.finditer(rb"\n", blob)]

    def unexplained(self, name: bytes, spots: list[int]) -> list[Mention]:
        code: list[tuple[int, int]] = []
        out: list[Mention] = []
        for at in spots:
            span = self._span(at)
            line = bisect_left(self._newlines, at) + 1
            if span is None:
                code.append((at, line))
            elif not span[2] and self._string_names(name, at, span):
                out.append(Mention(self._path, line, bare=False))
        for start in sorted(self._declared.get(name, ())):
            _take(code, lambda at, line, start=start: start <= line < start + _DECLARED_WITHIN)
        for start in sorted(self._calls.get(name, ())):
            _take(code, lambda at, line, start=start: line >= start and self._is_called(name, at))
        for at, line in code:
            before = self._blob[max(0, at - 40) : at]
            tied = _ON_OBJECT.search(before) or _SUBSCRIBED.search(before)
            out.append(Mention(self._path, line, bare=not tied, called=self._is_called(name, at)))
        return out

    def _is_called(self, name: bytes, at: int) -> bool:
        return _CALLED.match(self._blob, at + len(name)) is not None

    def _span(self, at: int) -> tuple[int, int, bool] | None:
        i = bisect_right(self._spans, (at, len(self._blob), True)) - 1
        return self._spans[i] if i >= 0 and self._spans[i][1] > at else None

    def _string_names(self, name: bytes, at: int, span: tuple[int, int, bool]) -> bool:
        """Whether a string is the name, ends in it as a path, or holds it in an interpolation."""
        before, after = self._blob[span[0] : at], self._blob[at + len(name) : span[1]]
        if _STRING_START.search(before) and _STRING_END.match(after):
            return True
        return b"$" in before[:3] + self._blob[span[0] - 1 : span[0]] and b"{" in before


def _take(places: list[tuple[int, int]], fits: Callable[[int, int], bool]) -> None:
    """Drop the first of *places* that *fits*."""
    for i, (at, line) in enumerate(places):
        if fits(at, line):
            del places[i]
            return


def _in_text(path: str, blob: bytes, name: bytes, spots: list[int]) -> list[Mention]:
    """The places of a name in a file of another kind: any in markup, a path or a whole value elsewhere."""
    markup = path.lower().endswith(_MARKUP)
    compound = _LOOKS_COMPOUND.search(name.strip(b"_")) is not None
    out: list[Mention] = []
    for at in spots:
        line_start = blob.rfind(b"\n", 0, at) + 1
        before = blob[max(line_start, at - 40) : at]
        after = blob[at + len(name) : at + len(name) + 1]
        value = compound and _CONFIG_START.search(before) and _CONFIG_END.match(after)
        if markup or value or _CONFIG_PATH.search(before):
            out.append(Mention(path, blob.count(b"\n", 0, at) + 1, bare=False))
    return out


def _places(blob: bytes, name: bytes) -> Iterator[int]:
    """The offset of each place that writes *name* as a whole word."""
    size = len(name)
    at = blob.find(name)
    while at >= 0:
        around = blob[at - 1 : at] if at else b"", blob[at + size : at + size + 1]
        if not any(_WORD_BYTE.match(byte) for byte in around):
            yield at
        at = blob.find(name, at + size)
