"""Where a documentation tool looks for a link that GitHub would not follow.

A tool publishes a folder as a site and may read a link from the site's root
(``zh/client/x.md`` in ``docs/zh/_sidebar.md`` is ``docs/zh/client/x.md`` to
Docsify), or publish ``x.md`` as ``x.html`` and let the document link there.
These readings are tried after the plain one, only for a document the tool
publishes, and count only when the source file exists. A link that no reading
finds is still broken.
"""

from __future__ import annotations

from collections.abc import Iterator

from .renderer import DOCSIFY, DOCUSAURUS, JEKYLL, SPHINX, RendererMap

#: Folders below the site root a link may also be read from. One row per tool
#: seen doing it in a real repository.
_LINK_ROOTS: dict[str, tuple[str, ...]] = {
    DOCSIFY: ("",),
    DOCUSAURUS: ("docs/", ""),
}

#: Tools that publish a source page as ``.html`` beside it.
_HTML_TOOLS: frozenset[str] = frozenset({JEKYLL, SPHINX})
_PAGE_SOURCES: tuple[str, ...] = (".md", ".rst", ".markdown")


def site_readings(renderers: RendererMap, doc: str, plain: str, target: str) -> tuple[str, ...]:
    """Repo paths the tool publishing *doc* may read a link as, besides *plain*.

    *plain* is the repo path GitHub opens; *target* is the link as written,
    percent-decoded and without a leading ``./`` or ``/``.
    """
    root, renderer = renderers.zone(doc)
    found = _from_root(root, _LINK_ROOTS.get(renderer, ()), target)
    if renderer in _HTML_TOOLS:
        found += _sources(plain)
    return tuple(found)


def any_site_readings(doc: str, plain: str, target: str) -> Iterator[str]:
    """Every path some tool could read the link as, whichever folder above *doc* is its site.

    For a caller with no tree to detect the tool in. Too wide to resolve a
    link; right for asking whether a path that is known to be gone was its
    target. A site at the repository root is left out: GitHub never reads a
    relative link from there, and most documents are read on GitHub.
    """
    yield from _sources(plain)
    folders = {folder for roots in _LINK_ROOTS.values() for folder in roots}
    parts = doc.split("/")[:-1]
    for depth in range(1, len(parts) + 1):
        root = "".join(f"{part}/" for part in parts[:depth])
        yield from _from_root(root, folders, target)


def _from_root(root: str, folders: tuple[str, ...] | set[str], target: str) -> list[str]:
    if target.startswith("../"):
        return []
    return [f"{root}{folder}{target}" for folder in folders]


def _sources(path: str) -> list[str]:
    stem, dot, suffix = path.rpartition(".")
    return [stem + source for source in _PAGE_SOURCES] if dot and suffix == "html" else []
