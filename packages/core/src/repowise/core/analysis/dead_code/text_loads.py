"""A file a page, a markup file or a document loads by path is used.

The import graph has no edge for it (see
:mod:`repowise.core.ingestion.languages.text_loads`), so the file reads as
unreachable and every export of it as unused. Each match drops the finding: the
path is how the file is loaded, and deleting it breaks the page or the
documentation build.

A written path matches an indexed file by its trailing segments, since a server
maps the start of a URL to a folder, and the copy nearest the loading file wins:
a theme's page means its own ``js/login.js``, and falls back to its parent
theme's. A bare name means only the file beside the loading one. A leading
segment that names no folder (``/static/js/app.js`` served
from ``public/js/``) is dropped while two segments remain.

A script whose name is computed (``js/${key}.js``) loads the files of that
folder whose name another file writes, which is where the key comes from. A
script nothing names stays reported.

A script that computes the path of a module it requires loads each file the path
can mean (:mod:`.computed_requires`), whole, as its exports are read from a variable.

An export of a loaded script is used when a page loading it writes its name.
Documentation includes a whole class file, so all of it is used.
"""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from pathlib import Path, PurePosixPath

from ...ingestion.languages.text_loads import (
    ASCIIDOC_SUFFIXES,
    PAGE_SUFFIXES,
    ComputedLoad,
    TextLoads,
    asciidoc_loads,
    config_class_loads,
    page_loads,
    strip_comments,
)
from .computed_requires import files_loaded_by_computed_path
from .mentions import JS_IDENTIFIER_RE, Mentions
from .models import DeadCodeFindingData, DeadCodeKind
from .risk_factors import BROWSER_SCRIPT_SUFFIXES

#: Markup no grammar reads that names the scripts an application serves.
_UNREAD_MARKUP_SUFFIXES = (".xml", ".properties", ".tld")
_JVM_SUFFIXES = (".java", ".kt", ".groovy", ".scala")
_JUDGED_KINDS = (DeadCodeKind.UNREACHABLE_FILE, DeadCodeKind.UNUSED_EXPORT)


def drop_text_loaded(
    findings: list[DeadCodeFindingData],
    mentions: Mentions,
    unread: Callable[[], Iterable[tuple[str, bytes, bool]]],
    repo_root: Path | None = None,
) -> list[DeadCodeFindingData]:
    """Drop unreachable files and unused exports of files a text loads by path.

    *unread* yields ``(path, text, is_template)`` for each file ingestion did
    not parse.
    """
    judged = {f.file_path for f in findings if f.kind in _JUDGED_KINDS}
    source_map = mentions.source_map
    if not judged or not source_map:
        return findings
    index = _PathIndex(mentions, judged, repo_root)
    unread_texts = list(unread())
    whole = _wholly_loaded(index, source_map, unread_texts)
    whole |= files_loaded_by_computed_path(judged, source_map)
    pages = _pages_loading(index, judged, source_map, unread_texts)
    if not whole and not pages:
        return findings
    used_names = {script: _identifiers(texts) for script, texts in pages.items()}

    def is_used(finding: DeadCodeFindingData) -> bool:
        path = finding.file_path
        if finding.kind not in _JUDGED_KINDS:
            return False
        if path in whole:
            return True
        if finding.kind is DeadCodeKind.UNREACHABLE_FILE:
            return path in pages
        return (finding.symbol_name or "").encode() in used_names.get(path, ())

    return [f for f in findings if not is_used(f)]


def _wholly_loaded(
    index: _PathIndex,
    source_map: Mapping[str, bytes],
    unread_texts: list[tuple[str, bytes, bool]],
) -> set[str]:
    """Files used whole: a document includes them, or a config file names their class."""
    found: set[str] = set()
    for path, text in source_map.items():
        if path.endswith(ASCIIDOC_SUFFIXES):
            found |= index.loaded_by(path, asciidoc_loads(text))
    for path, text, is_template in unread_texts:
        if is_template or path.lower().endswith(_UNREAD_MARKUP_SUFFIXES):
            # A bean, servlet, filter or plugin class a config file names, or
            # a JSP's ``<jsp:useBean class>``.
            found |= index.loaded_by(path, config_class_loads(text))
    return found


def _page_texts(
    source_map: Mapping[str, bytes], unread_texts: Iterable[tuple[str, bytes, bool]]
) -> Iterator[tuple[str, bytes]]:
    """Each page, template and markup file a script can be loaded from, with its text."""
    yield from ((p, t) for p, t in source_map.items() if p.lower().endswith(PAGE_SUFFIXES))
    for path, text, is_template in unread_texts:
        if is_template or path.lower().endswith(_UNREAD_MARKUP_SUFFIXES + PAGE_SUFFIXES):
            yield path, text


def computed_script_named(
    names: Collection[bytes],
    source_map: Mapping[str, bytes],
    unread_texts: Iterable[tuple[str, bytes, bool]],
) -> bool:
    """Whether a page loads a script by a computed name and one of *names* is that name."""
    scripts = [
        path
        for path in source_map
        if path.lower().endswith(BROWSER_SCRIPT_SUFFIXES)
        and any(name in posixpath.basename(path).encode() for name in names)
    ]
    if not scripts:
        return False
    return any(
        (key := _computed_key(path, load)) is not None and key.encode() in names
        for _, text in _page_texts(source_map, unread_texts)
        for load in page_loads(text).computed
        for path in scripts
    )


def _pages_loading(
    index: _PathIndex,
    judged: set[str],
    source_map: Mapping[str, bytes],
    unread_texts: list[tuple[str, bytes, bool]],
) -> dict[str, list[bytes]]:
    """Each judged browser script, with the text of every page that loads it."""
    scripts = {p for p in judged if p.lower().endswith(BROWSER_SCRIPT_SUFFIXES)}
    if not scripts:
        return {}
    pages: dict[str, list[bytes]] = {}
    for path, text in _page_texts(source_map, unread_texts):
        for script in index.loaded_by(path, page_loads(text)) & scripts:
            pages.setdefault(script, []).append(strip_comments(text))
    return pages


def _identifiers(texts: list[bytes]) -> set[bytes]:
    return {name for text in texts for name in JS_IDENTIFIER_RE.findall(text)}


class _PathIndex:
    """The indexed files a written path can mean, when one of them is judged."""

    def __init__(
        self, mentions: Mentions, judged: set[str], repo_root: Path | None = None
    ) -> None:
        self._mentions = mentions
        self._source_map = mentions.source_map
        self._repo_root = repo_root
        names = {posixpath.basename(p) for p in judged}
        stems = {PurePosixPath(p).stem for p in judged}
        self._by_name: dict[str, list[str]] = {}
        self._by_stem: dict[str, list[str]] = {}
        for path in self._source_map:
            pure = PurePosixPath(path)
            if pure.name in names:
                self._by_name.setdefault(pure.name, []).append(path)
            if pure.stem in stems:
                self._by_stem.setdefault(pure.stem, []).append(path)
        self._judged = judged

    def loaded_by(self, loader: str, loads: TextLoads) -> set[str]:
        """The indexed files *loads*, written in *loader*, resolve to."""
        found: set[str] = set()
        for written in loads.paths:
            found.update(self._at(loader, written))
        for written in loads.urls:
            found.update(self._at(loader, written, bare_ok=True))
        for name in loads.classes:
            found.update(p for p in self._by_suffixless(name) if p.endswith(_JVM_SUFFIXES))
        for computed in loads.computed:
            found.update(self._in_folder(loader, computed))
        for candidates in loads.sections:
            found.update(next(filter(None, map(self._by_suffixless, candidates)), ()))
        return found

    def _at(self, loader: str, written: str, bare_ok: bool = False) -> list[str]:
        beside = posixpath.normpath(posixpath.join(posixpath.dirname(loader), written))
        if beside in self._source_map:
            return [beside]
        parts = [p for p in written.split("/") if p not in ("", ".", "..")]
        if not parts:
            return []
        files = self._named_files(parts[-1])
        if len(parts) == 1:
            # A bare file name means the file beside the page, checked above,
            # or, after a computed URL prefix, the one file of that name. A
            # lint suppression or a list of names is no load.
            return files if bare_ok and len(files) == 1 else []
        for start in range(len(parts) - 1):
            folder = "/".join(parts[start:-1])
            hits = [p for p in files if _is_dir_tail(posixpath.dirname(p), folder)]
            if hits:
                return _nearest(hits, loader)
        return []

    def _named_files(self, name: str) -> list[str]:
        """The files called *name*, and the source of a minified build named so.

        A page in production loads the minified build of a script kept beside
        it, unless that build is in the repository itself.
        """
        files = list(self._by_name.get(name, ()))
        source = name.replace(".min.", ".")
        if source != name:
            files += [p for p in self._by_name.get(source, ()) if not self._has_beside(p, name)]
        return files

    def _has_beside(self, path: str, name: str) -> bool:
        if self._repo_root is None:
            return False
        return (self._repo_root / posixpath.dirname(path) / name).is_file()

    def _in_folder(self, loader: str, load: ComputedLoad) -> list[str]:
        """The files of *load*'s folder whose computed key another file writes.

        The nearest folder is chosen among those files, used or not, so a used
        copy elsewhere never stands in for a dead one here.
        """

        keyed = {p: k for p in self._source_map if (k := _computed_key(p, load)) is not None}
        named = self._named_keys(keyed)
        hits = [p for p, k in keyed.items() if k in named.get(p, ())]
        return [p for p in _nearest(hits, loader) if p in self._judged]

    def _named_keys(self, keyed: dict[str, str]) -> dict[str, set[str]]:
        """For each path, its key when a file other than itself writes that key."""
        wanted = {k.encode() for k in keyed.values() if k}
        writers = self._mentions.writers(wanted)
        out: dict[str, set[str]] = {}
        for path, k in keyed.items():
            if k and set(writers.get(k.encode(), ())) - {path}:
                out[path] = {k}
        return out

    def _by_suffixless(self, written: str) -> list[str]:
        """The files at *written*, in every language the page shows a tab for."""
        folder, stem = posixpath.split(written)
        return [
            p
            for p in self._by_stem.get(stem, ())
            if _is_dir_tail(posixpath.dirname(p), folder) or (not folder and _in_default_package(p))
        ]


def _computed_key(path: str, load: ComputedLoad) -> str | None:
    """The computed part of *path*'s name when *load* can mean it."""
    folder, name = posixpath.split(path)
    if not (
        len(name) > len(load.prefix) + len(load.suffix)
        and name.startswith(load.prefix)
        and name.endswith(load.suffix)
        and _is_dir_tail(folder, load.folder)
    ):
        return None
    return name[len(load.prefix) : len(name) - len(load.suffix)]


def _in_default_package(path: str) -> bool:
    """A JVM class in no package: directly under a source root (``WEB-INF/classes/X.java``)."""
    folder = posixpath.basename(posixpath.dirname(path))
    return folder in ("java", "kotlin", "classes", "src", "")


def _is_dir_tail(directory: str, tail: str) -> bool:
    return directory == tail or directory.endswith(f"/{tail}")


def _nearest(paths: list[str], loader: str) -> list[str]:
    """The *paths* sharing the most leading directories with *loader*, every one on a tie."""

    def shared(path: str) -> int:
        common = posixpath.commonpath([posixpath.dirname(path) or ".", posixpath.dirname(loader) or "."])
        return len(common.split("/")) if common else 0

    best = max(map(shared, paths), default=0)
    return [p for p in paths if shared(p) == best]
