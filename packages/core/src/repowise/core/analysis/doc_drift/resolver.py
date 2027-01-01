"""Resolution of extracted references against the real repository tree.

Four verdicts, not two. ``UNCHECKABLE`` and ``AMBIGUOUS`` are what separate a
detector from a noise generator, and each exists because Phase 1 measured the
cost of collapsing it into ``MISSING``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from urllib.parse import unquote

from repowise.core.config_text import load_json
from repowise.core.ingestion.special_handlers import iter_make_targets

from .constants import ORIGIN_CONFIDENCE
from .history import is_historical_record
from .models import DocReference, DriftKind, DriftVerdict
from .renderer import MINTLIFY, RendererMap, github_slug
from .site_links import site_readings

_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")

# A narrow, explicit phrase set, not a fuzzy heuristic: "you can find it in
# `src/index.ts`" must still be checked, so a bare "your" is not enough on its
# own. Each phrase names the reader's own project, never this one.
_READER_PROJECT_RE = re.compile(
    r"\byour\s+(?:project|app|repo|own|codebase)\b"
    r"|\b(?:in|to)\s+your\b"
    r"|\byour\b[^.!?]{0,40}'s\b",
    re.I,
)

def _is_tool_config_path(target: str) -> bool:
    """Whether *target* is a well-known agent/editor config path.

    Docs that reference these almost always tell the reader to create them in
    their own repository (``.github/copilot-instructions.md``,
    ``.vscode/settings.json``), not a file that exists in the scanned repo.
    A non-existent path of this kind is a reader-project reference, not drift
    about this repository (#3175). The set is deliberately small and explicit:
    whole-directory exemptions only for ``.cursor/`` and ``.kiro/`` (which hold
    nothing but tooling), plus the specific files the issue names.

    A path in this set that DOES exist in the repo still resolves normally,
    because the exact/relative checks above run first. Each file exemption
    also matches at its exact documented depth: a same-named file nested
    deeper is an ordinary repository path, so its deletion is still reported.
    """
    parts = target.split("/")
    first = parts[0]
    base = parts[-1]

    if first in (".cursor", ".kiro"):
        return True
    if len(parts) == 1 and base in ("AGENTS.md", "CLAUDE.md"):
        return True
    if first == ".vscode" and len(parts) == 2 and base in ("mcp.json", "settings.json"):
        return True
    if first == ".github":
        if len(parts) == 2 and base == "copilot-instructions.md":
            return True
        # `.github/instructions/<name>.instructions.md`
        if (
            len(parts) == 3
            and parts[1] == "instructions"
            and base.endswith(".instructions.md")
        ):
            return True
    return False

# "Create `src/plugins/mine.py`", "Create a workflow file at `...`": the reader
# makes this file, so the tree not holding it is what the document says. Not
# "Create a story following `docs/x.md`", which names a file to read.
_READER_CREATES_RE = re.compile(
    r"\bcreate:?\s+(?:(?:an?|the|new)\s+)*"
    r"(?:(?:(?!(?:to|that|which|and|then|by|from|with|for)\b)[\w-]+\s+){0,4}(?:at|named|called)\s+)?`\Z",
    re.I,
)

# ``.claude/settings.local.json``: one person's copy of a tool's settings. A
# ``docker-compose.local.yml`` outside such a folder is often committed.
_LOCAL_COPY_RE = re.compile(r"(?:^|/)\.[^/]+/[^/]*\.local\.[a-z0-9]+$", re.I)

# ``src/foo.py``: a name nobody gives a real file. Not ``bar``, a common chart folder.
_INVENTED_NAME_RE = re.compile(r"(?:^|[/:])(?:foo|baz|qux)(?=[./]|$)|:X$")

# Prose around a path or command that makes no claim about this repository.
# "(e.g. `src/mine.py`)", "For example, put it at `src/mine.py`", "Example
# (`tools/mine.py`):". Not "For example, retries live in `src/retry.py`".
_EXAMPLE_BEFORE_RE = re.compile(
    r"(?:\bfor (?:example|instance)|\be\.g\.)"
    r"(?:(?:[\s,:]|\band\b|\bor\b){0,9}|,?\s+(?:add|create|place|put|save)\b[^.!?)]{0,80})`?\Z"
    r"|^\W{0,9}example\b[^.!?:(]{0,80}[:(]\W{0,9}\Z",
    re.I,
)
# "There is no `x`", "are no longer registered in `x`": right because it is absent.
_ABSENT_BEFORE_RE = re.compile(
    r"\b(?:there (?:is|are) no|no longer\b[^.!?`,;:]{0,40})\s*`\Z", re.I
)
# "Read `x` if it exists".
_IF_PRESENT_AFTER_RE = re.compile(
    r"\A`?\W{0,4}if (?:it|one|that \w+|the file) (?:exists|is present)\b", re.I
)

_IMAGE_SUFFIXES = frozenset({".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"})

# The same kind of phrase for a path in another repository: "run that
# repository's `tools/validate.py`", "the upstream repo keeps `src/x.py`", "in
# the acme/scanner repo, `tools/lint.py`". A qualifier is required, so "this
# repository" and a bare "repository" still read as this one, and so does
# "the upstream tool calls our `src/x.py`". Words that also describe this
# repository ("like any other project", "their codebase") are left out.
_OTHER_REPOSITORY = (
    r"(?:\b(?:that|another|upstream|external|sibling)\s+(?:repo|repository|project|codebase)"
    r"|\bthe\s+[\w-]+/[\w.-]+\s+(?:repo|repository))"
    r"(?:'s|s'|s)?(?!\w)"
)
_OTHER_REPOSITORY_RE = re.compile(_OTHER_REPOSITORY, re.I)
# The same qualifier right after the path, or after a list the path opens:
# "`tools/validate.py` in that repository", "`a.py` and `b.py` from the
# upstream repo". Never across a sentence end.
_OTHER_REPOSITORY_AFTER_RE = re.compile(
    r"\A`?(?:\s*(?:,|and|or)\s*`[^`]*`)*[`),;:\]]{0,3}\s*(?:in|from|of)\s+"
    r"(?:the\s+(?=upstream|external|sibling))?" + _OTHER_REPOSITORY,
    re.I,
)
# A code span, blanked before looking for a sentence end: the dot in
# `tools/validate.py` does not end a sentence.
_CODE_SPAN_RE = re.compile(r"`[^`]*`")
# A dot with a letter or digit after it is inside a name (``acme/scanner.js``).
# Any other dot ends the sentence, also before closing marks ("project.** The").
_SENTENCE_END_RE = re.compile(r"[!?]|\.(?![^\W_])")

# Setext headings. ``Title`` over ``=====`` or ``-----`` is a heading, and
# GitHub gives it an anchor exactly as it does an ATX one; recognising only
# ``#`` reports every inbound link to a setext heading as broken.
_SETEXT_UNDERLINE_RE = re.compile(r"^(?:=+|-{2,})\s*$")

# ``<h3>Sponsors</h3>``: GitHub gives it an id as it does ``### Sponsors``.
_HTML_HEADING_RE = re.compile(r"<h([1-6])\b[^>]*>(.{1,300}?)</h\1>", re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")

# Explicit anchors. A document that writes an <a id="..."> above a section is
# declaring a link target that no heading slug reproduces, and a checker that
# reads only headings reports every one of them as broken. This was the single
# largest false-positive family in Phase 1's first run.
#
# Any element, not just ``<a>``, and an unquoted value too: GitHub honours
# ``<div id="x">`` and ``<a href="..." id="x">`` as link targets, and requiring
# ``id`` to follow ``<a`` immediately missed both.
_HTML_ANCHOR_RE = re.compile(
    r"<[a-z][a-z0-9]*\s[^>]*?\b(?:id|name)\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s>]+))",
    re.I,
)

# A heading attribute block, ``### Format Strings {#format-strings}``
# (VitePress, VuePress, markdown-it-attrs, kramdown, Pandoc, Hugo). The ``#id``
# is the anchor those renderers give the heading; GitHub renders the braces as
# text. The id is registered on every renderer, so it resolves wherever it is
# written, beside the heading slug the document's renderer really produces.
_HEADING_ATTRS_RE = re.compile(r"\s*\{[^{}]*?#([^\s{}]+)[^{}]*\}\s*$")


@dataclass
class Resolution:
    """One reference's verdict, plus why."""

    ref: DocReference
    verdict: DriftVerdict
    detail: str = ""
    origin: str = ""
    """Set only on ``MISSING``; names the strategy that concluded it, which is
    what carries the confidence."""
    resolved_target: str = ""
    """Set only on ``RESOLVED``, and only when the reference names a concrete
    repository file: the path it resolved to. Not the same as ``ref.target``,
    which is what the document wrote --- a link joined relative to its own
    document resolves elsewhere. The reverse view needs the resolved path, and
    this is where it was already computed."""

    @property
    def confidence(self) -> float:
        return ORIGIN_CONFIDENCE.get(self.origin, 0.0)


@dataclass
class RepoIndex:
    """Everything the resolver needs to know about the tree, built once.

    Built from bytes the pipeline already decoded rather than from disk: this
    joins the index pipeline and runs on every ``init`` and every ``update``,
    so a second pass over the tree would be a real regression.
    """

    files: frozenset[str] = frozenset()
    dirs: frozenset[str] = frozenset()
    top_level_dirs: frozenset[str] = frozenset()
    indexed_suffixes: frozenset[str] = frozenset()
    """Every file extension the index actually holds.

    The index is not the repository. The traverser keeps only files it can
    identify, so assets and data files --- ``.png``, ``.css``, ``.txt``,
    ``.lock``, ``.svg`` --- never reach it, and ``--skip-tests`` removes more.
    Resolving a reference to one of those against this index would find nothing
    and call the document wrong, when the truth is that the index cannot speak
    to it. A repository with no file of a given kind cannot be evidence about
    files of that kind.
    """
    by_basename: dict[str, list[str]] = field(default_factory=dict)
    make_targets: frozenset[str] = frozenset()
    open_make_folders: frozenset[str] = frozenset()
    """Folders where make knows targets :attr:`make_targets` cannot see, so a
    target missing from it proves nothing there."""
    npm_scripts: frozenset[str] = frozenset()
    renderers: RendererMap = field(default_factory=lambda: RendererMap([]))
    on_disk: Callable[[str], bool] | None = field(default=None, repr=False)
    """Whether a repo-relative path exists in the working tree. Asked only on a
    would-be ``MISSING`` path, so a file the index left out is uncheckable
    and not drift. ``None`` when the caller has no checkout."""
    opaque_dirs: frozenset[str] = frozenset()
    """Directories whose contents the tree cannot list, such as submodules; a
    path under one is uncheckable, never drift."""
    _doc_anchors: dict[str, frozenset[str]] = field(default_factory=dict, repr=False)
    _runs_open_make: dict[str, bool] = field(default_factory=dict, repr=False)
    _doc_text: dict[str, str] = field(default_factory=dict, repr=False)

    @classmethod
    def build(
        cls,
        tracked_paths: frozenset[str] | set[str],
        doc_text: dict[str, str],
        manifest_text: dict[str, str] | None = None,
        *,
        on_disk: Callable[[str], bool] | None = None,
        opaque_dirs: frozenset[str] | None = None,
    ) -> RepoIndex:
        """Compose the lookup tables.

        Args:
            tracked_paths: every repo-relative path the index knows about.
            doc_text: decoded markdown, keyed by path. Anchor targets are read
                from here, so a link into a document outside this map is
                uncheckable rather than missing.
            manifest_text: decoded ``Makefile`` / ``package.json`` contents,
                keyed by path. Absent means the command class stands down.
            on_disk: working-tree probe; see :attr:`on_disk`.
            opaque_dirs: see :attr:`opaque_dirs`.
        """
        files = frozenset(tracked_paths)
        dirs: set[str] = set()
        by_basename: dict[str, list[str]] = {}
        for rel in files:
            by_basename.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)
            parts = rel.split("/")
            for i in range(1, len(parts)):
                dirs.add("/".join(parts[:i]))

        make_targets, npm_scripts = _scan_manifests(manifest_text or {})
        return cls(
            files=files,
            dirs=frozenset(dirs),
            top_level_dirs=frozenset(f.split("/")[0] for f in files if "/" in f),
            indexed_suffixes=frozenset(_suffix(f) for f in files) - {""},
            by_basename=by_basename,
            make_targets=make_targets,
            open_make_folders=_open_make_folders(by_basename, manifest_text or {}),
            npm_scripts=npm_scripts,
            renderers=RendererMap.detect(files, on_disk),
            on_disk=on_disk,
            opaque_dirs=frozenset(opaque_dirs or ()),
            _doc_text=doc_text,
        )

    def doc_anchors(self, rel: str) -> frozenset[str]:
        """Every anchor *rel* declares: heading slugs plus explicit ids.

        Slugged by the renderer that publishes *rel*; ``{#id}`` heading
        attributes and HTML ``id``/``name`` attributes count as declared ids.

        Read through :func:`~.extractor.prose_lines`, the same filter the
        extraction side uses. Scanning the raw text instead made the two halves
        disagree: a ``# Install dependencies`` comment inside a shell fence
        registered as a declared anchor, while a reference on the same line
        would have been skipped. That asymmetry only ever suppresses findings,
        but it suppresses them for a reason no reader could reconstruct.
        """
        cached = self._doc_anchors.get(rel)
        if cached is not None:
            return cached

        from .extractor import prose_lines

        found: set[str] = set()
        # GitHub suffixes repeated headings: the second ``## Usage`` is
        # ``#usage-1``, the third ``#usage-2``. Same bookkeeping as
        # github-slugger, so a suffixed slug that collides with a literal
        # heading (``## Usage 1`` already took ``usage-1``) skips to the next
        # free number rather than registering a slug GitHub never renders.
        sluggers = [(slug, dict[str, int]()) for slug in self.renderers.sluggers(rel)]

        def heading(text: str) -> None:
            attrs = _HEADING_ATTRS_RE.search(text)
            if attrs:
                found.add(attrs.group(1).lower())
            for slug, occurrences in sluggers:
                # GitHub slugs the braces in; an attribute-reading renderer drops them.
                shown = text[: attrs.start()] if attrs and slug is not github_slug else text
                found.add(_unique_slug(slug(shown), occurrences))

        previous = ""
        for _lineno, line in prose_lines(self._doc_text.get(rel, "")):
            m = _HEADING_RE.match(line)
            if m:
                heading(m.group(1))
            elif previous.strip() and _SETEXT_UNDERLINE_RE.match(line):
                heading(previous)
            for _level, text in _HTML_HEADING_RE.findall(line):
                heading(_HTML_TAG_RE.sub("", text).strip())
            for groups in _HTML_ANCHOR_RE.findall(line):
                value = next((g for g in groups if g), "")
                found.add(value.strip().lower())
            previous = line

        found.discard("")
        frozen = frozenset(found)
        self._doc_anchors[rel] = frozen
        return frozen


def _unique_slug(slug: str, occurrences: dict[str, int]) -> str:
    """The anchor GitHub gives a heading slugged *slug*, given the earlier ones.

    *occurrences* holds every slug already handed out in the document and is
    updated in place. Mirrors github-slugger: on a clash, bump the base slug's
    counter and try ``f"{slug}-{n}"`` until one is free.
    """
    result = slug
    while result in occurrences:
        occurrences[slug] += 1
        result = f"{slug}-{occurrences[slug]}"
    occurrences[result] = 0
    return result


def _suffix(path: str) -> str:
    """The lowercased extension of *path*, or ``""`` when it has none."""
    base = path.rsplit("/", 1)[-1]
    dot = base.rfind(".")
    return base[dot:].lower() if dot > 0 else ""


#: Files a build turns into the Makefile a document's ``make`` runs.
_MAKEFILE_SOURCES = ("CMakeLists.txt", "Makefile.am", "Makefile.in")
# ``include common.mk`` brings in another file's targets; a bare ``%:`` rule,
# as in the Makefile Sphinx writes, accepts every target. A ``.env`` has none.
_MAKE_OPEN_RE = re.compile(r"^(?:[-s]?include\s+(?!\S*\.env\S*\s*$)\S|%\s*:)", re.M)


def _open_make_folders(
    by_basename: dict[str, list[str]], manifest_text: dict[str, str]
) -> frozenset[str]:
    """Folders where ``make`` knows targets their Makefile does not list."""
    generated = [rel for name in _MAKEFILE_SOURCES for rel in by_basename.get(name, ())]
    written = [
        rel
        for rel, text in manifest_text.items()
        if not rel.endswith("package.json") and _MAKE_OPEN_RE.search(text)
    ]
    return frozenset(rel.rpartition("/")[0] for rel in (*generated, *written))


#: What a document writes before the folder a command runs in, and the rest of a longer path.
_ENTERS_RE = re.compile(r"(?:\bcd|-C)\s+(?:\./)?")
_LONGER_PATH_RE = re.compile(r"[\w/-]*\w")


def _may_run_open_make(idx: RepoIndex, doc: str) -> bool:
    """Whether a ``make`` in *doc* may run in one of :attr:`RepoIndex.open_make_folders`.

    That is the root, a folder *doc* sits in, or one *doc* says to ``cd`` into.
    """
    if doc not in idx._runs_open_make:
        folders = idx.open_make_folders
        text = idx._doc_text.get(doc, "") if folders else ""
        idx._runs_open_make[doc] = any(
            not folder or doc.startswith(f"{folder}/") for folder in folders
        ) or any(
            text.startswith(folder, at) and not _LONGER_PATH_RE.match(text, at + len(folder))
            for at in {m.end() for m in _ENTERS_RE.finditer(text)}
            for folder in folders
        )
    return idx._runs_open_make[doc]


def _scan_manifests(manifest_text: dict[str, str]) -> tuple[frozenset[str], frozenset[str]]:
    make_targets: set[str] = set()
    npm_scripts: set[str] = set()
    for rel, text in manifest_text.items():
        name = rel.rsplit("/", 1)[-1]
        if name in ("Makefile", "makefile", "GNUmakefile"):
            # The ingestion handler already owns this vocabulary, and its
            # character class admits ``/`` --- so a documented
            # ``make docs/build`` resolves instead of being reported as a
            # missing target at 0.85 confidence.
            make_targets.update(target for target, _ in iter_make_targets(text))
        elif name == "package.json":
            try:
                scripts = load_json(text, rel).get("scripts") or {}
            except (json.JSONDecodeError, AttributeError, TypeError):
                continue
            if isinstance(scripts, dict):
                npm_scripts.update(scripts)
    return frozenset(make_targets), frozenset(npm_scripts)


# ---------------------------------------------------------------------------
# Per-class resolution
# ---------------------------------------------------------------------------


def join_relative(doc: str, target: str) -> str:
    """Resolve *target* as written relative to the document that names it.

    Segments are normalized, not character-stripped: ``lstrip("./")`` removed
    the leading dot of ``.github/workflows/ci.yml`` (a real repository path)
    and rewrote ``../../other-repo/README.md`` into an internal path. A
    ``..`` that survives normalization escapes the repository root and is kept
    as written, so the caller reads the target as external rather than as a
    file this repository must hold.
    """
    doc_dir = doc.rsplit("/", 1)[0] if "/" in doc else ""
    if not doc_dir:
        return target
    parts: list[str] = []
    for segment in f"{doc_dir}/{target}".split("/"):
        if segment == ".":
            continue
        if segment == "..":
            if parts and parts[-1] != "..":
                parts.pop()
            else:
                parts.append("..")
            continue
        parts.append(segment)
    return "/".join(parts)


def _exists(idx: RepoIndex, target: str) -> bool:
    """Whether *target* names a file or directory the index holds.

    A trailing slash is how a document says "directory", and it is kept through
    normalization so the reference reads back as written --- but the directory
    set is built from path prefixes, which carry no slash. Comparing the two
    forms directly reported every correctly-written directory reference in this
    repository as drift.
    """
    if target in idx.files or target in idx.dirs:
        return True
    trimmed = target.rstrip("/")
    return bool(trimmed) and (trimmed in idx.files or trimmed in idx.dirs)


def _under_opaque(idx: RepoIndex, path: str) -> bool:
    path = path.rstrip("/")
    return any(path == d or path.startswith(f"{d}/") for d in idx.opaque_dirs)


def _foreign_project(ref: DocReference) -> str:
    """Which other project *ref*'s own sentence places the path in, or ``""`` for this one.

    ``"reader-project"`` for the reader's own, ``"other-repository"`` for
    another repository the sentence names or points at.

    The path is found by a substring search rather than ``ref.column``:
    ``context`` is the source line stripped of leading whitespace, while
    ``column`` indexes the unstripped one, so the two differ by the indentation
    a list item or a block quote adds.

    Scoped to the current sentence (see :func:`_sentence_start`) so
    "This mirrors your project's layout. See ``src/gone.ts`` for details."
    still reports the real miss in its own, unrelated sentence. Another
    repository may also be named right after the path ("``tools/x.py`` in that
    repository"), or on the line above when the sentence began there. The
    reader's phrases are not read from that line: "to your" and "your own" are
    common enough that a wrapped one would hide real misses.
    """
    idx = ref.context.find(ref.raw)
    preceding = ref.context[:idx] if idx != -1 else ref.context
    start = _sentence_start(preceding)
    sentence = preceding[start:]
    if _READER_PROJECT_RE.search(sentence):
        return "reader-project"
    if start == 0 and ref.previous_context:
        wrapped = ref.previous_context[_sentence_start(ref.previous_context) :]
        sentence = f"{wrapped} {sentence.lstrip('> ')}"
    following = ref.context[idx + len(ref.raw) :] if idx != -1 else ""
    if _OTHER_REPOSITORY_RE.search(sentence) or _OTHER_REPOSITORY_AFTER_RE.match(following):
        return "other-repository"
    return ""


def _sentence_start(text: str) -> int:
    """Where the last sentence of *text* begins, reading no end inside a code span."""
    prose = _CODE_SPAN_RE.sub(lambda m: " " * len(m.group()), text)
    return max((m.end() for m in _SENTENCE_END_RE.finditer(prose)), default=0)


def readings(doc: str, raw: str, target: str, *, is_link: bool) -> tuple[str, ...]:
    """The repo paths *target*, written as *raw* in *doc*, may name, in the order tried.

    A link has one reading: the file a renderer opens. A leading ``/`` is the
    repository root, and a bare ``#fragment`` already names its own document;
    anything else is relative to the document, with no fallback to the root
    --- GitHub serves a 404 there, not the root file. Prose names paths from
    the root (``packages/core/...``), with the document's own directory as the
    fallback; prose written ``./x`` or ``../x`` tries the document's directory
    first, then the root ("Run ``./scripts/setup.sh``" in ``docs/``).
    """
    if is_link:
        if raw.startswith("#"):
            return (target,)
        with suppress(UnicodeDecodeError):
            target = unquote(target, errors="strict")
        return (target if raw.startswith("/") else join_relative(doc, target),)
    relative = join_relative(doc, target)
    if relative == target:
        return (target,)
    return (relative, target) if raw.startswith(("./", "../")) else (target, relative)


def candidate_paths(idx: RepoIndex, ref: DocReference, target: str) -> tuple[str, ...]:
    """Every repo path *target* may name in *ref*: :func:`readings`, then the docs tool's own."""
    is_link = ref.kind is not DriftKind.PATH
    paths = readings(ref.doc_path, ref.raw, target, is_link=is_link)
    if not is_link or ref.raw.startswith("#"):
        return paths
    # Read from the root, a link is what was written, percent-decoded.
    written = readings("", ref.raw, target, is_link=True)[0]
    return paths + site_readings(idx.renderers, ref.doc_path, paths[0], written)


def _not_a_claim(ref: DocReference) -> str:
    """Why the document does not say this repository holds what *ref* names, or ``""``."""
    if ref.kind is DriftKind.LINK:
        return ""  # Whatever the sentence says, a link is there to be followed.
    if _LOCAL_COPY_RE.search(ref.target):
        return "local-copy"
    before, _, after = ref.context.partition(ref.raw)
    prose = _CODE_SPAN_RE.sub(" ", before)  # A dot in a file name ends no sentence.
    if _READER_CREATES_RE.search(before):
        return "reader-creates"
    if _INVENTED_NAME_RE.search(ref.target) or _EXAMPLE_BEFORE_RE.search(prose):
        return "example"
    if _ABSENT_BEFORE_RE.search(prose) or _IF_PRESENT_AFTER_RE.match(after):
        return "said-to-be-absent"
    return ""


def _image_elsewhere(idx: RepoIndex, target: str) -> str:
    """The image the whole of *target* names under some other folder, or ``""``.

    Whatever shows the document picks the folder an image is read from: an app
    its web root, a theme its assets, an extension store the repository root.
    """
    if _suffix(target) not in _IMAGE_SUFFIXES or "/" not in target or target.startswith("../"):
        return ""
    for path in idx.by_basename.get(target.rsplit("/", 1)[-1], ()):
        if f"/{path}".endswith(f"/{target}"):
            return path
    return ""


def _resolve_path(idx: RepoIndex, ref: DocReference, is_guide: bool) -> Resolution:
    candidates = candidate_paths(idx, ref, ref.target)
    for path in candidates:
        if _exists(idx, path):
            reason = "exact" if path == ref.target else "relative-to-doc"
            return Resolution(ref, DriftVerdict.RESOLVED, reason, resolved_target=path)

    if any(_under_opaque(idx, path) for path in candidates):
        return Resolution(ref, DriftVerdict.UNCHECKABLE, "inside-submodule")

    # A path the prose itself places in the reader's own project ("add this to
    # your project's `src/setupTests.ts`") is not a claim about this repository
    # at all, and must not even reach the anchoring rule below: `src`, `config`,
    # `app` and the like are exactly the top-level directories most repos have,
    # so such a path passes anchoring and falls through to a false MISSING.
    # The same holds for a path in another repository ("run that repository's
    # `tools/validate.py`").
    if foreign := _foreign_project(ref):
        return Resolution(ref, DriftVerdict.UNCHECKABLE, foreign)

    # A well-known agent/editor config path is a reader-project reference, not a
    # claim about this repository (see #3175). It is checked before anchoring
    # because repositories almost always have `.github/` (and sometimes
    # `.vscode/`), which would otherwise let the anchoring rule promote a
    # non-existent `.github/copilot-instructions.md` to a false MISSING.
    if _is_tool_config_path(ref.target):
        return Resolution(ref, DriftVerdict.UNCHECKABLE, "tool-config")

    if reason := _not_a_claim(ref):
        return Resolution(ref, DriftVerdict.UNCHECKABLE, reason)

    # Anchoring. A reference is evidence about THIS repository only when it
    # carries a separator and its first segment names a directory the
    # repository actually has. Everything else is a file Repowise writes into
    # the user's tree (CLAUDE.md, config.yaml, state.json), a file belonging to
    # a framework the docs merely describe (routes/web.php, composer.json), or
    # an invented example (login.py). Phase 1's first run flagged all three
    # families; they are 100% false positives, and no amount of resolution
    # effort fixes them, because the target was never supposed to exist here.
    # This single rule took the path class from a 49% flag rate to 1.3%.
    # A link is anchored where a renderer opens it; prose as written, since
    # joining `./site.css` to `docs/...` would anchor an illustration.
    target = candidates[0] if ref.kind is DriftKind.LINK else ref.target
    if "/" not in target or target.split("/")[0] not in idx.top_level_dirs:
        return Resolution(ref, DriftVerdict.UNCHECKABLE, "unanchored")

    # A basename match is not a resolution and is not drift either. Phase 1
    # found five of these; reporting them as missing would have been wrong.
    # A link is exempt: a renderer cannot follow it to that other file.
    if ref.kind is not DriftKind.LINK:
        same_name = idx.by_basename.get(target.rsplit("/", 1)[-1], [])
        if len(same_name) == 1:
            return Resolution(ref, DriftVerdict.AMBIGUOUS, f"basename-only:{same_name[0]}")
        if len(same_name) > 1:
            return Resolution(ref, DriftVerdict.AMBIGUOUS, f"basename-multi:{len(same_name)}")
    elif elsewhere := _image_elsewhere(idx, ref.target):
        return Resolution(ref, DriftVerdict.AMBIGUOUS, f"image-elsewhere:{elsewhere}")

    # The index is not the repository, so its silence is only evidence about
    # kinds of file it actually carries. The traverser drops every extension it
    # cannot identify --- assets, lockfiles, plain text --- and ``--skip-tests``
    # drops more, so a reference to one of those resolves against a tree that
    # structurally could not contain it. Reporting that as drift blames the
    # document for the indexer's scope.
    suffix = _suffix(target)
    if suffix and suffix not in idx.indexed_suffixes:
        return Resolution(ref, DriftVerdict.UNCHECKABLE, f"unindexed-kind:{suffix}")

    # Present in the working tree but not the index (a fixture, an ignored
    # file): the index cannot speak to it, and the document is not wrong.
    if idx.on_disk is not None and any(idx.on_disk(path) for path in candidates):
        return Resolution(ref, DriftVerdict.UNCHECKABLE, "outside-index")

    origin = "path_no_candidate_in_guide" if is_guide else "path_no_candidate"
    return Resolution(ref, DriftVerdict.MISSING, "no-candidate", origin)


def anchor_host(idx: RepoIndex, ref: DocReference) -> str:
    """The document an ``ANCHOR`` reference's fragment must be declared in."""
    target = ref.target.partition("#")[0]
    if not target:
        return target
    # The same reading as the LINK verdict: every renderer resolves
    # ``[g](guide.md#setup)`` in ``docs/a.md`` as ``docs/guide.md``. Preferring
    # a verbatim root-relative hit read the wrong file whenever two documents
    # shared a basename, and then reported the correct link as a renamed
    # heading at 0.95 --- the highest confidence this detector issues.
    paths = candidate_paths(idx, ref, target)
    return next((path for path in paths if path in idx.files), paths[0])


def _resolve_anchor(idx: RepoIndex, ref: DocReference) -> Resolution:
    # Percent-decoded, as a browser matches it: non-ASCII headings are often linked encoded.
    frag = unquote(ref.target.partition("#")[2])
    target = anchor_host(idx, ref)

    # Gated on the renderer of the document that DECLARES the anchors, because
    # that is what decides the slug. Never guess an unimplemented renderer's
    # algorithm: fastapi produced 93 findings that way, all false.
    if not idx.renderers.checkable(target or ref.doc_path):
        renderer = idx.renderers.for_document(target or ref.doc_path)
        return Resolution(ref, DriftVerdict.UNCHECKABLE, f"renderer:{renderer}")

    if target not in idx.files:
        # The document itself is missing. The LINK row already says so; saying
        # it twice would double-count one defect.
        return Resolution(ref, DriftVerdict.UNCHECKABLE, "host-doc-unresolved")
    if target not in idx._doc_text:
        return Resolution(ref, DriftVerdict.UNCHECKABLE, "host-doc-unread")
    anchors = idx.doc_anchors(target)
    if github_slug(frag) in anchors or frag.lower() in anchors:
        return Resolution(ref, DriftVerdict.RESOLVED, "heading", resolved_target=target)
    return Resolution(ref, DriftVerdict.MISSING, "no-heading", "anchor_no_heading")


def _resolve_command(idx: RepoIndex, ref: DocReference) -> Resolution:
    runner, _, name = ref.target.partition(":")
    if runner == "make":
        if not idx.make_targets:
            return Resolution(ref, DriftVerdict.UNCHECKABLE, "no-makefile")
        found = name in idx.make_targets
        if not found and _may_run_open_make(idx, ref.doc_path):
            return Resolution(ref, DriftVerdict.UNCHECKABLE, "make-target-elsewhere")
    else:
        if not idx.npm_scripts:
            return Resolution(ref, DriftVerdict.UNCHECKABLE, "no-package-json")
        found = name in idx.npm_scripts
    if found:
        return Resolution(ref, DriftVerdict.RESOLVED, f"{runner}-target")
    if reason := _not_a_claim(ref):
        return Resolution(ref, DriftVerdict.UNCHECKABLE, reason)
    # A Mintlify site documents a product for its users, so ``npm run dev``
    # there is a script in the project the reader is building.
    if runner == "npm" and idx.renderers.for_document(ref.doc_path) == MINTLIFY:
        return Resolution(ref, DriftVerdict.UNCHECKABLE, "reader-project")
    return Resolution(ref, DriftVerdict.MISSING, f"{runner}-target", "command_no_target")


def resolve(idx: RepoIndex, ref: DocReference, *, is_guide: bool = False) -> Resolution:
    """Answer one reference against the tree."""
    if ref.kind in (DriftKind.PATH, DriftKind.LINK):
        res = _resolve_path(idx, ref, is_guide)
    elif ref.kind is DriftKind.ANCHOR:
        res = _resolve_anchor(idx, ref)
    elif ref.kind is DriftKind.COMMAND:
        res = _resolve_command(idx, ref)
    else:
        return Resolution(ref, DriftVerdict.UNCHECKABLE, "unknown-kind")
    if res.verdict is DriftVerdict.MISSING and is_historical_record(ref.doc_path):
        return Resolution(ref, DriftVerdict.UNCHECKABLE, "historical-document")
    return res
