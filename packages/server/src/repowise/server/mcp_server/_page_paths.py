"""Which page identifiers name a file a caller can actually open.

A page id is ``{page_type}:{target_path}``, and ``target_path`` means a
different thing for each type. For a file page it is the file. For a module
page it is a structural group key, which reads like a directory. For an SCC
page it is ``scc-<hash>``. For an onboarding page it is a slot name. For the
repository overview it is the repository's name.

Every one of those is a legitimate thing to *rank*, and none of them is a
legitimate thing to hand back in a field named ``path`` or ``file``. An agent
told to read ``onboarding/how_it_works`` or ``pkg/cmd/release`` gets an error,
and nothing in the response says the string was never a path. This module is
the one place that distinction is written down, so the tools cannot drift on
it.
"""

from __future__ import annotations

# A search row for an indexed file that has no wiki page: its ``target_path``
# is the file, and there is no page behind its id to read.
PAGELESS_FILE = "file"

# Rows that are one whole file, with or without a page behind them.
FILE_ROW_TYPES = ("file_page", PAGELESS_FILE)

# A heading section of a document in any format: Markdown, or text an extractor
# read out of a PDF or Office file.
DOCUMENT_SECTION = "document_section"


def pageless_path(page_id: str) -> str:
    """The file a pageless row's id (``file:<path>``) names."""
    return page_id.partition(":")[2]


#: Joins the prefixes of a scope naming several directories. A newline, since
#: no repository path holds one and a comma or space can.
SCOPE_SEPARATOR = "\n"


def in_scope(path: str, scope: str | None) -> bool:
    """Whether *path* is the ``scope`` or under it, as a directory: ``pkg/a``
    holds ``pkg/a/x.py``, never ``pkg/ab/x.py``. A scope of several prefixes
    joined by :data:`SCOPE_SEPARATOR` holds what any of them holds."""
    if not scope:
        return True
    under = f"{path}/"
    return any(under.startswith(f"{p.rstrip('/')}/") for p in scope.split(SCOPE_SEPARATOR) if p)


def scope_label(scope: str) -> str:
    """A canonical scope as a reply names it: ``pkg/a/, pkg/b/``."""
    return ", ".join(f"{p}/" for p in scope.split(SCOPE_SEPARATOR))


# Page types whose ``target_path`` is a real repository-relative file path.
#
# ``symbol_spotlight`` is included because its target_path is ``file.py::Sym``:
# a page id built from a file path, so the file is recoverable by splitting.
# ``flow_page`` is the same shape: its target_path is the entry it traces,
# ``file.py::entry``, so it reduces to the entry's file.
# Everything absent from this set is named by its members or by a curated id
# (module_page by a structural group key, scc_page by ``scc-<hash>``,
# layer_page by a layer name, repo_overview by the repo name,
# architecture_diagram and onboarding by a slot), and no amount of string
# manipulation turns those into something openable.
FILE_BACKED_PAGE_TYPES: frozenset[str] = frozenset(
    {
        "file_page",
        PAGELESS_FILE,
        "symbol_spotlight",
        "flow_page",
        "api_contract",
        "infra_page",
        DOCUMENT_SECTION,
    }
)


def file_path_of(page_type: str | None, target_path: str | None) -> str | None:
    """The file *page_type*/*target_path* names, or ``None`` if it names none.

    Splits a ``symbol_spotlight``'s ``file.py::Symbol`` back to ``file.py``
    and a ``document_section``'s ``file.pdf#section`` back to ``file.pdf``.
    Returns ``None`` rather than the raw string for every page type that is not
    file-backed, so a caller cannot accidentally serve a page id as a path by
    forgetting to check the type.
    """
    if page_type not in FILE_BACKED_PAGE_TYPES:
        return None
    path = (target_path or "").split("::", 1)[0].split("#", 1)[0].strip()
    return path or None


def hit_file_path(hit: dict) -> str | None:
    """The file a single search hit resolves to, whatever kind of hit it is.

    Two hit shapes reach this. A page hit carries ``page_type`` and
    ``target_path`` and is resolved by :func:`file_path_of`, so a module page
    or an onboarding slot resolves to nothing. A symbol-index hit carries no
    page type at all and names its file directly in ``file``.

    The page-type branch is checked first and is authoritative: a page hit that
    resolves to no file must not fall through to a looser key and smuggle a
    page id out as a path.

    A hit with **no** page type is a different case from a hit with an
    unrecognised one, and they are deliberately not treated alike. An absent
    type means the hit was never hydrated against the Page table, and dropping
    it would silently lose a real file over a bookkeeping gap; so those fall
    back to whatever path they carry. An unrecognised type means the page was
    hydrated and classified as naming no file, which is an answer, not a gap.

    A served row's ``path`` was written by :func:`add_row_paths` from this
    same resolution, so it is read first: the row may no longer carry the
    ``target_path`` it was resolved from.
    """
    if hit.get("path"):
        return hit["path"]
    if hit.get("page_type"):
        return file_path_of(hit.get("page_type"), hit.get("target_path"))
    raw = hit.get("file") or hit.get("target_path") or ""
    return raw.split("::", 1)[0].strip() or None


def add_row_paths(rows: list[dict]) -> list[dict]:
    """Give every row that names a file one ``path``, in place.

    The last step before a search response leaves. A row naming no file (a
    module page's group key, an onboarding slot) gets no ``path`` at all.
    ``path`` is the one place a row names its file, so the deprecated ``file``
    alias is removed here once ``path`` has been read from it, and a page's
    ``target_path`` stays only where it is not the same string as ``path``.
    """
    for row in rows:
        path = hit_file_path(row)
        if not path:
            continue
        row["path"] = path
        row.pop("file", None)
        if row.get("page_type") and row.get("target_path") == path:
            del row["target_path"]
    return rows


def file_candidates(hits: list[dict], *, limit: int) -> list[dict]:
    """The distinct files *hits* resolve to, best first, one ``{path}`` each.

    Ranked-order dedup: two symbol pages in one file are one file to open, and
    a symbol page whose own file page also ranked is not a second place to
    look. Pages that name no file are skipped rather than emitted as a path,
    which is what keeps the block's promise that every entry can be opened.

    Nothing is fetched to build this. It reads the hits a search already has.
    """
    out: list[dict] = []
    seen: set[str] = set()
    for hit in hits:
        path = hit_file_path(hit)
        if not path or path in seen:
            continue
        seen.add(path)
        out.append({"path": path})
        if len(out) >= limit:
            break
    return out
