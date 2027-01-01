"""What the project's own docs say about the entries it declares.

Splits the root README and a top-level ``docs`` tree into heading sections and
keeps the code a reader types (inline spans, code blocks), so an entry
(:mod:`repowise.core.entries`) can be ranked by how often the docs show it in
use and a page can quote the sections that mention it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path, PurePosixPath

from repowise.core.code_origin import UNMAINTAINED_ORIGINS, path_origin
from repowise.core.entries.model import CLI, PROGRAM, ROUTE, Entry
from repowise.core.fs_walk import walk_repo
from repowise.core.fsutils import link_leaves
from repowise.core.support_paths import DOC_EXTENSIONS

_DOC_DIRS = ("docs", "doc", "documentation")
# The documentation formats whose headings the section reader below understands.
_SECTION_EXTS = tuple(sorted(DOC_EXTENSIONS & {".md", ".rst"}))
_SKIP_DOC_DIRS = frozenset({"tests", "test", "fixtures"})
_EXTERNAL_ROOTS = ("external/", "externals/")
_MAX_DOC_FILES = 3000
_RST_UNDERLINE = re.compile(r"([=\-~^\"'`#*+])\1+")


@dataclass(frozen=True)
class DocSection:
    path: str
    heading: str
    start: int  # 1-based, inclusive
    end: int
    text: str
    spans: tuple[str, ...]  # code a reader types: inline spans and code-block lines

    @property
    def cite(self) -> str:
        return f"{self.path}:{self.start}-{self.end}"

    @cached_property
    def code(self) -> str:
        """The spans as one text, for a check that is cheaper than a regex on each."""
        return "\n".join(self.spans)


def _is_root_doc(p: Path, root: Path) -> bool:
    named = p.suffix.lower() in _SECTION_EXTS and p.stem.lower() in ("readme", "contributing")
    return named and p.is_file() and not link_leaves(p, root)


def _is_doc_page(name: str) -> bool:
    low = name.lower()
    return low.endswith(_SECTION_EXTS) and "changelog" not in low


def _is_unmaintained_doc_dir(prefix: str, dirname: str) -> bool:
    candidate = f"{prefix}{dirname}/_"
    if candidate.startswith(_EXTERNAL_ROOTS):
        # Root external/ can hold first-party docs; only skip nested vendored folders inside it.
        candidate = f"_root_/{candidate}"
    return path_origin(candidate) in UNMAINTAINED_ORIGINS


def _walk_docs(root: Path, base: Path) -> Iterable[str]:
    for dirpath, dirnames, filenames in walk_repo(base, prune=lambda d: link_leaves(d, root)):
        rel = dirpath.relative_to(root).as_posix()
        prefix = "" if rel == "." else f"{rel}/"
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d.lower() not in _SKIP_DOC_DIRS
            and not d.startswith(".")
            and not _is_unmaintained_doc_dir(prefix, d)
        )
        yield from (
            f"{rel}/{f}"
            for f in sorted(filenames)
            if _is_doc_page(f) and not link_leaves(dirpath / f, root)
        )


def doc_files(root: Path) -> list[str]:
    """The root README and CONTRIBUTING (or ``.github``'s) plus every page under a docs dir."""
    out = [p.name for p in sorted(root.iterdir()) if _is_root_doc(p, root)]
    github = root / ".github"
    if github.is_dir() and not link_leaves(github, root):
        out += [f".github/{p.name}" for p in sorted(github.iterdir()) if _is_root_doc(p, root)]
    for top in _DOC_DIRS:
        if (root / top).is_dir() and not link_leaves(root / top, root):
            out += _walk_docs(root, root / top)
    # Ceiling: a docs tree past this many pages is sampled in path order.
    return out[:_MAX_DOC_FILES]


def _md_heads(lines: list[str]) -> list[int]:
    heads, fenced = [], False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,4} ", line):
            heads.append(i)
    return heads


def _rst_heads(lines: list[str]) -> list[int]:
    """reStructuredText titles: a text line underlined by one repeated punctuation char."""
    heads = []
    for i in range(len(lines) - 1):
        title, under = lines[i].rstrip(), lines[i + 1].rstrip()
        stripped = title.strip()
        if stripped and not title.startswith(" ") and len(under) >= len(stripped) >= 2 and _RST_UNDERLINE.fullmatch(under):
            heads.append(i)
    return heads


def _code_spans(text: str, rst: bool) -> tuple[str, ...]:
    spans = re.findall(r"`{1,2}([^`\n]+)`{1,2}", text)
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif fenced or (rst and line.startswith("    ")):
            spans.append(line.strip())
    return tuple(re.sub(r"^\$\s*", "", s.strip()) for s in spans if s.strip())


def split_sections(path: str, lines: list[str]) -> list[DocSection]:
    rst = path.lower().endswith(".rst")
    heads = (_rst_heads(lines) if rst else _md_heads(lines)) or [0]
    if heads[0] != 0:
        heads = [0, *heads]
    out = []
    for a, b in zip(heads, [*heads[1:], len(lines)], strict=True):
        text = "\n".join(lines[a:b]).strip()
        if text:
            out.append(DocSection(path, lines[a].lstrip("# ").strip(), a + 1, b, text, _code_spans(text, rst)))
    return out


@lru_cache(maxsize=4)
def _sections_cached(root: str, stamp: tuple[tuple[str, int, int], ...]) -> tuple[DocSection, ...]:
    out: list[DocSection] = []
    for path, _mtime, _size in stamp:
        try:
            text = (Path(root) / path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        out += split_sections(path, text.splitlines())
    return tuple(out)


def doc_sections(repo_root: Path | str | None) -> tuple[DocSection, ...]:
    """The project's documentation split by heading; cached while no file changes."""
    if not repo_root or not Path(repo_root).is_dir():
        return ()
    root = Path(repo_root)
    stamp = []
    for path in doc_files(root):
        try:
            st = (root / path).stat()
        except OSError:
            continue
        stamp.append((path, st.st_mtime_ns, st.st_size))
    return _sections_cached(str(root), tuple(stamp))


# A path parameter as docs write it: ``{id}``, ``:id``, ``<id>``.
_PARAMETER = r"(?:\{[^{}/]+\}|:\w+|<[^<>/]+>)"


def route_path(name: str) -> str:
    """The path of a route's name: ``/orders`` of ``GET /orders``."""
    return name.rpartition(" ")[2]


def mention_pattern(entry: Entry) -> re.Pattern[str]:
    """How a doc's code names *entry* the way a user types or calls it."""
    public = entry.name
    if entry.kind in (PROGRAM, CLI):
        return re.compile(rf"^{re.escape(public)}(\s|$)")
    if entry.kind == ROUTE:
        # The whole path, not the tail of a longer one: ``/{param}`` must not
        # match every ``/api/items/{id}`` in the docs. Docs name the parameter.
        path = re.escape(route_path(public)).replace(re.escape("{param}"), _PARAMETER)
        return re.compile(rf"(?<![\w/{{}}-]){path}(?![\w/{{}}-])")
    if "." in public:
        method = re.escape(public.rsplit(".", 1)[1])
        return re.compile(rf"(^|\.){method}(\(|$)|^{re.escape(public)}")
    name = re.escape(public)
    return re.compile(rf"(^|[^\w.]){name}\(|^{name}$|import .*\b{name}\b")


def _fixed_part(entry: Entry) -> str:
    """A text that every match of :func:`mention_pattern` contains."""
    if entry.kind == ROUTE:
        return max(route_path(entry.name).split("{param}"), key=len)
    if entry.kind in (PROGRAM, CLI):
        return entry.name
    return entry.name.rpartition(".")[2]


def doc_mentions(entry: Entry, sections: Iterable[DocSection]) -> int:
    """Doc sections whose code names the entry as typed."""
    rx, fixed = mention_pattern(entry), _fixed_part(entry)
    # Few sections hold the name at all, and a large repository has hundreds of
    # entries and tens of thousands of spans.
    return sum(fixed in sec.code and any(rx.search(s) for s in sec.spans) for sec in sections)


def quickstart_entries(entries: Iterable[Entry], sections: Iterable[DocSection]) -> set[str]:
    """Nodes of the entries the root README's first example shows in code.

    That example (a quickstart, a "using it" block) is what a newcomer runs
    first, so its entries are walked before better-mentioned ones elsewhere.
    """
    patterns = [(e.node, mention_pattern(e)) for e in entries]
    for sec in sections:
        if "/" in sec.path or PurePosixPath(sec.path).stem.lower() != "readme":
            continue
        shown = {node for node, rx in patterns if any(rx.search(s) for s in sec.spans)}
        if shown:
            return shown
    return set()


def is_ui_path(path: str) -> bool:
    """A UI component file: the render tree is not an operation a walkthrough tells."""
    p = PurePosixPath(path)
    parts = {s.lower() for s in p.parts[:-1]}
    return bool(parts & _UI_SEGMENTS) or p.suffix in (".tsx", ".jsx", ".vue", ".svelte")


_UI_SEGMENTS = frozenset(["ui", "web", "frontend", "components", "views", "templates", "static", "pages", "widgets"])
