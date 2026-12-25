"""Which renderer turns a given document's headings into anchors.

Anchor checking is the one class that does not generalize. A heading's anchor
is whatever the *renderer* decides it is, and renderers disagree. Phase 1 ran a
GitHub slug algorithm over fastapi and produced 93 anchor findings, every one
of them false: fastapi's docs are MkDocs, which slugs differently. On this
repository the same algorithm was 3/3 correct, because GitHub is what actually
renders those files.

So the class is gated. If a document is published through a renderer whose slug
algorithm this module does not implement, the anchor class stands down for that
document and reports ``uncheckable`` rather than guessing.

The gate is **per subtree, not per repository.** A repo can ship a Jekyll site
at ``website/_config.yml`` that publishes the documents under ``website/`` and
nothing else, while the ``docs/`` tree and ``.github/CONTRIBUTING.md`` beside
it are read on GitHub. A repo-global gate reads one marker file and stands the
whole class down, losing every real finding outside the site directory. A
marker governs the directory that contains it, and documents
outside every marked subtree are rendered by the forge.

GitHub, VitePress/VuePress, Docsify and Sphinx slugs are implemented. Adding
MkDocs or Docusaurus support later means implementing its slug function here, listing it
in ``_SLUGGERS`` and dropping its tag from :data:`UNSUPPORTED_RENDERERS`. No
other module changes.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable

#: Renderer whose slug algorithm is implemented and measured.
GITHUB = "github"

#: VitePress and VuePress 2 share one slug function (``@mdit-vue/shared``).
VITEPRESS = "vitepress"
VUEPRESS = "vuepress"

DOCSIFY = "docsify"
DOCUSAURUS = "docusaurus"
JEKYLL = "jekyll"
MINTLIFY = "mintlify"
SPHINX = "sphinx"

#: Renderers this module can *detect* but cannot slug for. Detecting one is
#: what makes the anchor class stand down for the documents it governs; the
#: alternative is fastapi's 93 false findings.
UNSUPPORTED_RENDERERS: frozenset[str] = frozenset({"mkdocs", DOCUSAURUS, JEKYLL, MINTLIFY})

#: Marker filename -> renderer tag. A marker governs the directory it sits in
#: and everything beneath it.
_MARKERS: dict[str, str] = {
    "mkdocs.yml": "mkdocs",
    "mkdocs.yaml": "mkdocs",
    "docusaurus.config.js": DOCUSAURUS,
    "docusaurus.config.ts": DOCUSAURUS,
    "docusaurus.config.mjs": DOCUSAURUS,
    "_config.yml": JEKYLL,
    "mint.json": MINTLIFY,
}

#: Config directory -> renderer tag. The site root is the directory that holds
#: it (``docs/.vitepress/config.mts`` publishes ``docs/``).
# Shortcut: a VitePress site with no ``.vitepress/`` dir (``vitepress`` in
# package.json only, default config) reads as GitHub. Detecting that means
# reading package.json contents here; add it if such a site shows up.
_MARKER_DIRS: dict[str, str] = {
    ".vitepress": VITEPRESS,
    ".vuepress": VUEPRESS,
}


class RendererMap:
    """Which renderer publishes each document.

    Built once per run from the tracked paths; queried per document.
    """

    __slots__ = ("_zones",)

    def __init__(self, zones: list[tuple[str, str]]) -> None:
        #: ``(prefix, renderer)`` ordered longest-prefix first, so a site
        #: nested inside another site wins for its own documents.
        self._zones = zones

    @classmethod
    def detect(
        cls, tracked_paths: Iterable[str], on_disk: Callable[[str], bool] | None = None
    ) -> RendererMap:
        """Find every renderer marker in the tree and the subtree it governs.

        *on_disk* answers for a file the caller's list leaves out, such as the
        ``index.rst`` of a Sphinx site.

        A marker buried in ``node_modules`` or a test fixture says nothing
        about how this project publishes its own prose, so only markers
        outside those trees count. Import is local to avoid a cycle:
        :mod:`.constants` does not depend on this module.
        """
        from repowise.core.test_paths import is_test_related_path

        from .constants import VENDORED_DIR_PARTS

        tracked = frozenset(tracked_paths)

        def exists(path: str) -> bool:
            return path in tracked or (on_disk is not None and on_disk(path))

        zones: set[tuple[str, str]] = set()
        for path in tracked:
            found = _zone_marked_by(path, exists)
            if found is None:
                continue
            prefix, renderer = found
            if prefix and set(prefix.split("/")) & VENDORED_DIR_PARTS:
                continue
            if is_test_related_path(path):
                continue
            if renderer == MINTLIFY and not _has_mdx(tracked, prefix):
                continue
            zones.add((f"{prefix}/" if prefix else "", renderer))
        # Longest prefix first, then by name so a tie never depends on set
        # order. The repo root ("") sorts last and so acts as the fallback
        # zone when a site is configured at the root.
        ordered = sorted(zones, key=lambda z: (-len(z[0]), z))
        return cls(ordered)

    def for_document(self, doc_path: str) -> str:
        """Name the renderer that publishes *doc_path*.

        Defaults to :data:`GITHUB`, which is the honest answer for a document
        no site generator picks up: it is read on the forge.
        """
        return self.zone(doc_path)[1]

    def zone(self, doc_path: str) -> tuple[str, str]:
        """``(site root, renderer)`` for *doc_path*; the root is ``""`` or ends in ``/``."""
        for prefix, renderer in self._zones:
            if not prefix or doc_path.startswith(prefix):
                return prefix, renderer
        return "", GITHUB

    def checkable(self, doc_path: str) -> bool:
        """Whether the anchor class may produce findings about *doc_path*."""
        return self.for_document(doc_path) in _SLUGGERS

    def sluggers(self, doc_path: str) -> tuple[Callable[[str], str], ...]:
        """The heading slug functions of the renderer that publishes *doc_path*.

        Only meaningful where :meth:`checkable` holds; GitHub otherwise.
        """
        return _SLUGGERS.get(self.for_document(doc_path), (github_slug,))

    def summary(self) -> str:
        """A short label for the report, naming what was detected.

        ``"github"`` when nothing else was found, otherwise the detected
        renderers and the subtrees they cover, so a reader can see why an
        anchor finding they expected is absent.
        """
        if not self._zones:
            return GITHUB
        return ",".join(f"{r}:{p or '/'}" for p, r in self._zones)


def _zone_marked_by(path: str, exists: Callable[[str], bool]) -> tuple[str, str] | None:
    """``(site root, renderer)`` when *path* marks a documentation site, else ``None``."""
    prefix, _, name = path.rpartition("/")
    if name in _MARKERS:
        return prefix, _MARKERS[name]
    parts = path.split("/")
    hit = next((i for i, part in enumerate(parts[:-1]) if part in _MARKER_DIRS), None)
    if hit is not None:
        return "/".join(parts[:hit]), _MARKER_DIRS[parts[hit]]
    base = f"{prefix}/" if prefix else ""
    if name == "docs.json":
        return prefix, MINTLIFY
    # Many tools have a ``conf.py``; Sphinx's sits beside the site's first page.
    if name == "conf.py" and (exists(f"{base}index.rst") or exists(f"{base}index.md")):
        return prefix, SPHINX
    root = _docsify_root(parts[:-1], exists) if name == "_sidebar.md" else None
    return None if root is None else (root, DOCSIFY)


def _docsify_root(folders: list[str], exists: Callable[[str], bool]) -> str | None:
    """The nearest folder, from *folders* up, that holds the ``index.html`` Docsify serves.

    Shortcut: a site with no sidebar file reads as GitHub, since telling it
    apart means reading every ``index.html``.
    """
    roots = ("/".join(folders[:depth]) for depth in range(len(folders), -1, -1))
    return next((r for r in roots if exists(f"{r}/index.html" if r else "index.html")), None)


def _has_mdx(tracked: frozenset[str], prefix: str) -> bool:
    """Whether *prefix* holds an ``.mdx`` page: ``docs.json`` alone names no tool."""
    under = f"{prefix}/" if prefix else ""
    return any(p.endswith(".mdx") and p.startswith(under) for p in tracked)


# ---------------------------------------------------------------------------
# GitHub's slug algorithm
# ---------------------------------------------------------------------------

_MARKUP_RE = re.compile(r"[`*~\[\]()]")
_NON_WORD_RE = re.compile(r"[^\w\s-]")
_WHITESPACE_RE = re.compile(r"\s")

# A heading is slugged from its RENDERED text, so these have to be reduced to
# their visible part before anything else runs. Stripping only the punctuation
# keeps the invisible half: ``## [Contributing](CONTRIBUTING.md)`` slugged to
# ``contributingcontributingmd`` where GitHub produces ``contributing``, and
# ``## <code>foo</code>`` to ``codefoocode`` rather than ``foo``. Both shapes
# are ordinary in a README, and both produced findings at the highest
# confidence this detector issues.
_MD_LINK_TEXT_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")

#: Splits a heading on inline code spans, so their contents land on the odd
#: indices and can be passed through untouched.
_CODE_SPAN_RE = re.compile(r"`([^`]*)`")


def _rendered_text(heading: str) -> str:
    """*heading* reduced to the text a reader sees, code spans kept verbatim."""
    # Rendered text first, but ONLY outside inline code spans. Inside a span
    # the angle brackets are literal: ``### `repowise distill <command>` ``
    # renders the word "command" and GitHub slugs it in, so treating it as a
    # tag to strip invents a broken link out of a correct one. Four of this
    # repository's own CLI-reference links were reported that way.
    parts = _CODE_SPAN_RE.split(heading.strip())
    rendered: list[str] = []
    for i, part in enumerate(parts):
        if i % 2:  # odd indices are the contents of a code span
            rendered.append(part)
            continue
        part = _MD_IMAGE_RE.sub("", part)
        part = _MD_LINK_TEXT_RE.sub(r"\1", part)
        rendered.append(_HTML_TAG_RE.sub("", part))
    return "".join(rendered)


def github_slug(heading: str) -> str:
    """GitHub's heading-anchor slug for *heading*.

    Each whitespace character becomes its own dash. Collapsing runs instead
    turns ``SQL + dbt`` into ``sql-dbt`` where GitHub produces ``sql--dbt``,
    because the ``+`` is stripped and the two spaces around it each survive as
    a dash. That one character of regex --- ``\\s`` rather than ``\\s+`` ---
    accounted for 70% of this class's findings in Phase 1's first run.
    """
    s = _rendered_text(heading).lower()
    s = _MARKUP_RE.sub("", s)
    s = _NON_WORD_RE.sub("", s)
    return _WHITESPACE_RE.sub("-", s).strip("-")


# ---------------------------------------------------------------------------
# VitePress / VuePress 2 slug algorithm (``@mdit-vue/shared`` ``slugify``)
# ---------------------------------------------------------------------------

_VP_COMBINING_RE = re.compile(r"[\u0300-\u036f]")
_VP_CONTROL_RE = re.compile(r"[\u0000-\u001f]")
_VP_SPECIAL_RE = re.compile(r"[\s~`!@#$%^&*()\-_+=\[\]{}|\\;:\"'\u201c\u201d\u2018\u2019<>,.?/]+")


def vitepress_slug(heading: str) -> str:
    """VitePress's heading-anchor slug for *heading*.

    Unlike GitHub, runs of punctuation and whitespace collapse to one dash, and
    a leading digit is prefixed with ``_``.
    """
    s = unicodedata.normalize("NFKD", _rendered_text(heading))
    s = _VP_COMBINING_RE.sub("", s)
    s = _VP_CONTROL_RE.sub("", s)
    s = _VP_SPECIAL_RE.sub("-", s).strip("-")
    s = re.sub(r"^(\d)", r"_\1", s)
    return s.lower()


# ---------------------------------------------------------------------------
# Docsify and Sphinx slug algorithms
# ---------------------------------------------------------------------------

_DOCSIFY_DROP_RE = re.compile(r"[\u2000-\u206f\u2e00-\u2e7f\\'!\"#$%&()*+,./:;<=>?@\[\]^`{|}~]")


def docsify_slug(heading: str) -> str:
    """Docsify's heading id: punctuation dropped, dashes collapsed, ``_`` before a digit."""
    s = _DOCSIFY_DROP_RE.sub("", _rendered_text(heading).lower())
    s = re.sub(r"-+", "-", _WHITESPACE_RE.sub("-", s))
    return re.sub(r"^(\d)", r"_\1", s)


def sphinx_slug(heading: str) -> str:
    """The section id docutils gives a heading: ASCII, dashes collapsed, no leading digits."""
    s = unicodedata.normalize("NFKD", _rendered_text(heading).lower())
    s = re.sub(r"[^a-z0-9]+", "-", s.encode("ascii", "ignore").decode("ascii"))
    return re.sub(r"^[-0-9]+|-+$", "", s)


#: Renderers whose slug algorithm is implemented. Anything else detected
#: stands the anchor class down for the documents it governs. Docsify and
#: Sphinx pages are also read on the forge, and MyST can be set to give
#: headings GitHub's ids, so either form counts there.
_SLUGGERS: dict[str, tuple[Callable[[str], str], ...]] = {
    GITHUB: (github_slug,),
    VITEPRESS: (vitepress_slug,),
    VUEPRESS: (vitepress_slug,),
    DOCSIFY: (docsify_slug, github_slug),
    SPHINX: (sphinx_slug, github_slug),
}
