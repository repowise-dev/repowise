"""Post-generation interlinking — resolve refs to wiki page IDs.

After every page is generated, this module scans the markdown for
backtick-quoted references to files / symbols, and for bold names of other
pages, and resolves them to ``page_id``s of *other* generated pages. Resolved
hits land in
``page.metadata["wiki_links"]``; the reverse index is materialized as
``page.metadata["backlinks"]`` on each target. The frontend MDX
preprocessor reads these maps to render anchor tags.

No LLM call — pure regex + dict lookup. Runs in roughly
``O(N_pages * avg_refs_per_page)`` and is therefore cheap enough to
run on every generation.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from itertools import islice
from pathlib import PurePosixPath
from typing import Any

import structlog

from repowise.core.analysis.decisions.rule_check import code_shaped
from repowise.core.code_origin import path_origin

from .models import MODEL_WRITTEN_PAGE_TYPES, GeneratedPage, compute_page_id

log = structlog.get_logger(__name__)


# Backtick-wrapped identifier-ish strings: file paths, symbol names,
# qualified names. The same expression used by the hallucination
# validator — we now repurpose it as a *resolver* instead of a *warner*.
_BACKTICK_REF_RE = re.compile(r"(?<!`)` *([A-Za-z_/.][\w./\-]*?) *`(?!`)")

# A page names another page in bold, by its title. The first branch steps over a
# code span, whose own ``**`` (a glob, ``**kwargs``) opens no bold.
_BOLD_REF_RE = re.compile(r"`[^`\n]*`|\*\*((?:[^*`\n]|`[^`\n]*`)+)\*\*")

# Markdown code fence — content inside is verbatim source, not refs.
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)

# Page types whose target_path is a real file path. Shared with
# related_pages, which widens the same index the same way.
FILE_BACKED_PAGE_TYPES = frozenset({"file_page", "api_contract", "infra_page", "document_section"})

#: As many as the reader shows.
_BACKLINK_CAP = 25


# ---------------------------------------------------------------------------
# Link index
# ---------------------------------------------------------------------------


def _file_name(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def _add_file(files: dict[str, str | set[str]], name: str, path: str) -> None:
    """Record that *path* has *name*. Few names are shared, so few need a set."""
    known = files.setdefault(name, path)
    if isinstance(known, set):
        known.add(path)
    elif known != path:
        files[name] = {known, path}


def _defining_file(name: str, files: str | set[str] | None) -> str:
    """The one production file among the *files* that share *name*, else ``""``.

    Only for a name shaped like code: a plain word such as ``json`` rarely means
    the symbol that happens to have it.
    """
    if not isinstance(files, set) or not code_shaped(name):
        return ""
    production = [path for path in files if path_origin(path) == "production"]
    return production[0] if len(production) == 1 else ""


@dataclass
class LinkIndex:
    """Lookup tables that map a ref string to a target page_id.

    Built once per generation run; queried per page. A bare file or symbol name
    maps to the file that has it, or to a set of files when several do.
    """

    by_path: dict[str, str] = field(default_factory=dict)
    by_target: dict[str, str] = field(default_factory=dict)
    files_by_name: dict[str, str | set[str]] = field(default_factory=dict)
    files_by_symbol: dict[str, str | set[str]] = field(default_factory=dict)
    #: Page title → the pages that have it. Only pages prose calls by title.
    pages_by_title: dict[str, set[str]] = field(default_factory=dict)
    #: Whether the run's parsed files are in, so every source file has its name here.
    has_files: bool = False

    @classmethod
    def build(
        cls,
        pages: list[GeneratedPage],
        parsed_files: Iterable[Any] | None = None,
    ) -> LinkIndex:
        """Compose lookup tables from generated pages + parsed files."""
        idx = cls()

        # Path / target → page_id. ``target_path`` is the canonical key: a
        # file path, or "file::name" on a symbol page. A document has a page per
        # section, all with its path, and a link to it opens the first.
        for page in pages:
            idx._add_title(page.page_id, page.title)
            if not page.target_path:
                continue
            idx.by_target.setdefault(page.target_path, page.page_id)
            if page.page_type in FILE_BACKED_PAGE_TYPES:
                idx.by_path.setdefault(page.target_path, page.page_id)
                _add_file(idx.files_by_name, _file_name(page.target_path), page.target_path)

        # Every parsed file counts, with a page or not: a name two files share
        # is ambiguous either way. A symbol resolves to its host file's page.
        for pf in parsed_files or ():
            idx.has_files = True
            path = pf.file_info.path
            _add_file(idx.files_by_name, _file_name(path), path)
            for sym in pf.symbols:
                qname = getattr(sym, "qualified_name", "") or sym.name
                _add_file(idx.files_by_symbol, qname, path)
                # Last-segment match for `Foo.bar` → `bar`
                _add_file(idx.files_by_symbol, qname.rsplit(".", 1)[-1], path)

        return idx

    def _add_title(self, page_id: str, title: str) -> None:
        # File, symbol and document titles are paths or headings, which bold
        # prose matches by accident ("**Privacy**").
        if title and page_id.partition(":")[0] in MODEL_WRITTEN_PAGE_TYPES:
            self.pages_by_title.setdefault(title, set()).add(page_id)

    def add_prior_titles(self, titles: Mapping[str, str]) -> None:
        """Add the titles of stored pages. What this run wrote wins, by page and by name:
        the stored one is an older version, or is about to be removed."""
        taken = set(self.pages_by_title)
        written = set().union(*self.pages_by_title.values())
        for page_id, title in titles.items():
            if title not in taken and page_id not in written:
                self._add_title(page_id, title)

    def resolve_title(self, title: str) -> str | None:
        """The page called *title*; ``None`` when no page or several have that name."""
        found = self.pages_by_title.get(title, ())
        return next(iter(found)) if len(found) == 1 else None

    def add_prior_page_ids(self, prior_page_ids: Any) -> None:
        """Widen resolution with page ids persisted from prior runs.

        On an incremental update only the affected pages are in the run's
        page set, so a ref to any unchanged file would fail to resolve and
        the regenerated pages would lose their cross-page links. A page_id
        is ``"{page_type}:{target_path}"``, so the persisted ids carry
        enough to rebuild the path tables. Current-run pages always win
        (``setdefault``); the reader drops links whose target no longer
        exists, so stale prior ids are harmless as targets. The name of a file
        page counts only without parsed files: with them, a name not known yet is
        of a file that is gone, and must not make a live one ambiguous. Only
        file-backed, module and symbol pages and the overview are added. The
        overview comes last: the name of the repository means it only when no
        file or module has that name.
        """
        ids = [str(pid) for pid in prior_page_ids or ()]
        for pid in sorted(ids, key=lambda pid: pid.startswith("repo_overview:")):
            ptype, _, tpath = pid.partition(":")
            if not tpath:
                continue
            if ptype in FILE_BACKED_PAGE_TYPES:
                self.by_target.setdefault(tpath, pid)
                self.by_path.setdefault(tpath, pid)
                if ptype != "file_page" or not self.has_files:
                    _add_file(self.files_by_name, _file_name(tpath), tpath)
            elif ptype in ("module_page", "repo_overview") or (ptype == "symbol_spotlight" and "::" in tpath):
                self.by_target.setdefault(tpath, pid)

    def resolve(self, ref: str, page_path: str = "") -> str | None:
        """Resolve a single ref to a ``page_id``; ``None`` if unmatched.

        *page_path* is the target of the page the ref is on. It decides which
        file a shared name means; a name it does not decide gets no link.
        """
        if not ref:
            return None
        own_file = page_path.partition("::")[0]
        # Bare file name (e.g. "wiki.py" → packages/.../wiki.py).
        named = self.files_by_name.get(ref) if "." in ref else None
        near = _near_paths(own_file, ref) if isinstance(named, set) else ()
        if page_id := self._page_of(named, near):
            return page_id
        # A path or page target written in full.
        if ref in self.by_target:
            return self.by_target[ref]
        files = self.files_by_symbol.get(ref)
        return self._page_of(files, (own_file, _defining_file(ref, files)))

    def _page_of(self, files: str | set[str] | None, near: tuple[str, ...]) -> str | None:
        """The page of the only file, or of the first *near* path among several."""
        if isinstance(files, set):
            files = next((path for path in near if path in files), None)
        return self.by_path.get(files) if files else None


def _near_paths(own_file: str, name: str) -> tuple[str, ...]:
    """The files a shared *name* can mean on a page: the page's own file, then one in
    the folder the page is about, then one beside its file."""
    folder = PurePosixPath(own_file)
    return (own_file, str(folder / name), str(folder.parent / name))


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WikiLink:
    anchor: str  # the user-visible text matched by the ref
    target_page_id: str
    kind: str  # "file" | "symbol" | "page"


def _strip_code_fences(content: str) -> str:
    """Drop fenced code blocks so source examples don't generate refs."""
    return _FENCE_RE.sub("", content)


def resolve_wiki_links(
    page: GeneratedPage,
    index: LinkIndex,
    *,
    max_links_per_page: int = 50,
) -> list[WikiLink]:
    """Return the set of resolved wiki links for *page*.

    Deduplicates by ``target_page_id`` — a page that mentions
    ``foo/bar.py`` ten times yields one link, not ten. A page's title gets its
    own link beside a code reference to it: the reader matches each by its text.
    *max_links_per_page* bounds the code references only.
    """
    text = _strip_code_fences(page.content or "")
    links: list[WikiLink] = []
    seen_targets: set[str] = set()
    for raw_ref in _BACKTICK_REF_RE.findall(text):
        ref = raw_ref.strip()
        target = index.resolve(ref, page.target_path)
        if target is None or target == page.page_id:
            continue
        if target in seen_targets:
            continue
        if len(links) >= max_links_per_page:
            break
        seen_targets.add(target)
        kind = (
            "file"
            if "/" in ref
            or ref.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java"))
            else "symbol"
        )
        links.append(WikiLink(anchor=ref, target_page_id=target, kind=kind))
    return _title_links(text, page, index) + links


def _title_links(text: str, page: GeneratedPage, index: LinkIndex) -> list[WikiLink]:
    """One link per page that *page* names in bold.

    A document section is the repository's own prose, so its bold words are not
    names of wiki pages.
    """
    if page.page_type == "document_section":
        return []
    # The reader looks a name up by its rendered text, which has no backticks.
    names = dict.fromkeys(raw.replace("`", "").strip() for raw in _BOLD_REF_RE.findall(text))
    found = ((name, index.resolve_title(name)) for name in names)
    return [
        WikiLink(anchor=name, target_page_id=target, kind="page")
        for name, target in found
        if target and target != page.page_id
    ]


# ---------------------------------------------------------------------------
# Top-level orchestration
# ---------------------------------------------------------------------------


def stored_titles(prior_pages: Mapping[str, Any] | None) -> dict[str, str]:
    """``page id -> title`` of the stored pages a new page may point at.

    A removed page keeps its row, but nothing may lead to it.
    """
    return {
        page_id: page.title
        for page_id, page in (prior_pages or {}).items()
        if page.freshness_status != "tombstone"
    }


def attach_backlinks(pages: list[Any]) -> None:
    """Set ``metadata['backlinks']`` to the pages among *pages* that link to each.

    Read from their ``wiki_links``, so it needs no page text.
    """
    sources_of: dict[str, list[tuple[str, str, Any]]] = {page.page_id: [] for page in pages}
    for page in pages:
        for link in page.metadata.get("wiki_links") or []:
            sources = sources_of.get(link.get("target_page_id"))
            if sources is not None:
                sources.append((page.page_id, link.get("anchor", ""), page))
    for page in pages:
        # By page and anchor, whatever order the pages came in; a page that
        # links with several anchors counts once.
        first: dict[str, tuple[str, Any]] = {}
        for source_id, anchor, source in sorted(sources_of[page.page_id], key=lambda s: s[:2]):
            first.setdefault(source_id, (anchor, source))
        page.metadata["backlinks"] = [
            {
                "source_page_id": source_id,
                "source_title": source.title,
                "source_page_type": source.page_type,
                "anchor": anchor,
            }
            for source_id, (anchor, source) in islice(first.items(), _BACKLINK_CAP)
        ]


def attach_wiki_links_and_backlinks(
    pages: list[GeneratedPage],
    parsed_files: Iterable[Any] | None = None,
    prior_page_ids: Any = None,
    prior_titles: Mapping[str, str] | None = None,
) -> None:
    """Populate ``metadata['wiki_links']`` and ``metadata['backlinks']``.

    Mutates each :class:`GeneratedPage` in place. Idempotent and safe
    to call on a partially-populated page set — pages with no resolved
    refs simply get empty lists.

    ``prior_page_ids`` widens forward-link resolution to pages persisted
    from earlier runs (see :meth:`LinkIndex.add_prior_page_ids`); without
    it an incremental update can only link within its own diff.
    ``prior_titles`` (page id → title) does the same for names. Backlinks
    here come from this run's pages only; storing them reads the links of
    every page (``backfill_related_pages``).
    """
    if not pages:
        return

    index = LinkIndex.build(pages, parsed_files)
    index.add_prior_page_ids(prior_page_ids)
    index.add_prior_titles(prior_titles or {})

    # First pass — resolve forward links per page.
    for page in pages:
        wiki_links = resolve_wiki_links(page, index)
        page.metadata["wiki_links"] = [
            {"anchor": w.anchor, "target_page_id": w.target_page_id, "kind": w.kind}
            for w in wiki_links
        ]

    attach_backlinks(pages)

    log.info(
        "wiki_links.resolved",
        pages=len(pages),
        total_forward_links=sum(len(p.metadata.get("wiki_links") or []) for p in pages),
        pages_with_backlinks=sum(1 for p in pages if p.metadata.get("backlinks")),
    )


__all__ = [
    "LinkIndex",
    "WikiLink",
    "attach_backlinks",
    "attach_wiki_links_and_backlinks",
    "resolve_wiki_links",
    "stored_titles",
]


# Re-export for type hints
_ = compute_page_id
