"""The repository's own documentation, cut into cited sections.

The front page and the onboarding pages are written for someone who has never
opened the repository, and the repository's own README and user guides are
where it already explains itself to that person. They reach the model as
sections, one per heading, so a sentence can cite the lines that support it rather than the whole
README.

Two rankings pick sections for a page: :func:`rank_sections` by phrases a
section uses (install, quickstart, a program's name), and
:func:`rank_by_overlap` by how much vocabulary a section shares with a set of
walkthroughs. Both read only documentation paths (:func:`is_doc_path`) and stop
at a character cap, so the material stays near the size the pages were tuned on.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from pathlib import Path

from ...code_origin import UNMAINTAINED_ORIGINS, path_origin
from ..flow_entries import DocSection, doc_files, split_sections
from ..languages import SUPPORTED_LANGUAGES
from ..prose import rest_document

#: A file larger than this is not a page of prose (a generated reference dump).
_MAX_DOC_BYTES = 200_000

#: Directories whose documents are written for people using the project, with
#: ``_`` read as ``-``.
USER_DOC_DIRS = frozenset(
    {"start", "getting-started", "get-started", "quickstart", "quick-start", "intro",
     "introduction", "install", "installation", "guide", "guides", "user-guide", "user-guides",
     "users-guide", "userguide", "user", "users", "user-docs", "manual", "usage", "using",
     "tutorial", "tutorials", "how-to", "how-tos", "howto"}
)
#: What the name of such a document starts with.
_USER_DOC_NAMES = (
    "quickstart", "quick-start", "getting", "get-started", "install", "setup.", "setup-", "tutorial",
    "usage", "using-", "user-guide", "users-guide", "userguide", "manual", "first-steps",
    "intro.", "intro-", "introduction",
)
_MORE_LANGUAGES = ["bn", "ca", "cs", "da", "el", "fa", "fi", "he", "hu", "id", "nb", "no", "ro", "sk", "sr", "sv", "th", "uk", "ur", "vi"]
_DEV_DOC_DIRS = frozenset({"dev", "contributor", "contributors", "internals"})
#: A language tag, ``de``, ``zh-CN`` or ``pt_BR``, of a language documentation is
#: often translated to. Not any two letters: ``ci``, ``ts`` and ``db`` name topics.
_LOCALE = re.compile(
    rf"(?:{'|'.join(sorted({*SUPPORTED_LANGUAGES, *_MORE_LANGUAGES} - {'en'}))})(?:[-_][a-z]{{2,4}})?",
    re.IGNORECASE,
)
_DOC_ROOTS = frozenset({"docs", "doc", "documentation"})
_SKIP_SEGMENTS = frozenset({"tests", "test", "fixtures"})
_README_NAMES = frozenset({"readme.md", "readme.rst"})
#: Lines that open most READMEs and say nothing: badges, images, raw HTML,
#: link definitions.
_DECORATION = re.compile(
    r"\s*(\[[^\]]+\]:\s*\S+|\[!\[|!\[|<img|<a\s|<p\s|</?p>|</?div|<picture|</?source|</?h\d)",
    re.IGNORECASE,
)
_WORD = re.compile(r"[a-z_][a-z0-9_]{3,}")
_STOP = frozenset(
    ["the", "and", "for", "with", "that", "this", "from", "into", "when", "then", "than", "each", "which", "what", "where", "while", "are", "was", "were", "will", "can", "has", "have", "its", "not", "but", "all", "any", "one", "two", "use", "uses", "used", "using", "also", "only", "more", "most", "their", "there", "these", "those", "they", "them", "does", "done", "page", "pages", "walkthrough", "stage", "stages", "step", "steps", "user", "users"]
)


#: After a hyphen two letters are often a word (`add-on`), so a region or a language no word is.
_LOCALE_SUFFIX = re.compile(r"(.+)[-_](zh|ja|ko|de|fr|es|pt|ru|pl|tr|vi|[a-z]{2}[-_][A-Z]{2})")


def is_readme(path: str) -> bool:
    return path.lower() in _README_NAMES


def is_doc_path(path: str) -> bool:
    """Project documentation: the root README, a top-level docs dir, CONTRIBUTING."""
    low = path.lower()
    top = low.split("/", 1)[0]
    return (
        is_readme(path)
        or top in _DOC_ROOTS
        or (low.endswith(("contributing.md", "contributing.rst")) and low.count("/") <= 1)
    )


def is_user_doc(path: str) -> bool:
    """A document written for someone using the project, not developing it."""
    *folders, name = path.lower().replace("_", "-").split("/")
    return (
        is_readme(path)
        or not USER_DOC_DIRS.isdisjoint(folders)
        or name.startswith(_USER_DOC_NAMES)
    )


def is_dev_doc(path: str) -> bool:
    """A document about working on the repository itself."""
    low = path.lower()
    return any(k in low for k in ("contributing", "develop", "hacking", "local_dev")) or (
        not _DEV_DOC_DIRS.isdisjoint(low.split("/")[:-1])
    )


def _translations(paths: Iterable[str]) -> set[str]:
    """The *paths* that repeat an English document in another language.

    ``guide.de.md`` beside ``guide.md``, and ``docs/zh/guide.md`` beside
    ``docs/en/guide.md`` or ``docs/guide.md``. Repeating one install section in four languages would fill a page's
    material with one section's worth of facts.
    """
    every = set(paths)
    out = set()
    for path in every:
        folder, _, name = path.rpartition("/")
        at = f"{folder}/" if folder else ""
        stem, _, ext = name.rpartition(".")
        base, _, tag = stem.rpartition(".")
        if marked := _LOCALE_SUFFIX.fullmatch(stem):
            base, tag = marked.groups()
        if base and _LOCALE.fullmatch(tag) and (
            f"{at}{base}.{ext}" in every or f"{at}{base}.en.{ext}" in every
        ):
            out.add(path)
            continue
        parts = path.split("/")
        for i, part in enumerate(parts[:-1]):
            if _LOCALE.fullmatch(part) and any(
                "/".join([*parts[:i], *english, *parts[i + 1 :]]) in every
                for english in ((), ("en",), ("en-US",), ("en_US",))
            ):
                out.add(path)
    return out


def is_source_doc(path: str) -> bool:
    """Whether :func:`doc_sources` reads the file at *path*."""
    low = path.lower()
    if not low.endswith((".md", ".rst")) or not is_doc_path(path):
        return False
    name = low.rsplit("/", 1)[-1]
    if "changelog" in name or name.startswith(("changes", "history", "release")):
        return False
    if any(seg in _SKIP_SEGMENTS for seg in low.split("/")):
        return False
    normalized = path.replace("\\", "/")
    if normalized.startswith(("external/", "externals/")):
        # Root external/ can hold first-party docs; only skip nested vendored folders inside it.
        normalized = f"_root_/{normalized}"
    return path_origin(normalized) not in UNMAINTAINED_ORIGINS


def doc_sources(repo_path: Path | None, source_map: Mapping[str, bytes]) -> dict[str, bytes]:
    """The documentation files: parsed ones from *source_map*, plus the rest read from disk.

    Ingestion parses Markdown but not reStructuredText, and a project documented
    in ``.rst`` (a Sphinx site) would otherwise reach the pages with its README
    alone. The files on disk are the ones :func:`flow_entries.doc_files` finds,
    the same set the walkthrough pages quote.
    """
    docs = {p: b for p, b in source_map.items() if is_source_doc(p)}
    if repo_path is None or not repo_path.is_dir():
        return docs
    for rel in doc_files(repo_path):
        if rel not in docs and is_source_doc(rel):
            data = _read_small(repo_path / rel)
            if data is not None:
                docs[rel] = data
    return docs


def _read_small(file: Path) -> bytes | None:
    try:
        return file.read_bytes() if file.stat().st_size <= _MAX_DOC_BYTES else None
    except OSError:
        return None


def doc_sections(source_map: Mapping[str, bytes]) -> list[DocSection]:
    """Every documentation section in *source_map*, in path order."""
    out: list[DocSection] = []
    wanted = {path for path in source_map if is_source_doc(path)}
    for path in sorted(wanted - _translations(wanted)):
        if source_map[path]:
            text = source_map[path].decode("utf-8", errors="replace")
            sections = split_sections(path, text.splitlines())
            out.extend(map(_shown, sections) if path.lower().endswith(".rst") else sections)
    return out


def _shown(section: DocSection) -> DocSection:
    """A ``.rst`` *section* as a page quotes it."""
    return replace(
        section, heading=rest_document(section.heading), text=rest_document(section.text)
    )


def clip(section: DocSection, max_chars: int) -> DocSection:
    """*section* cut to *max_chars*, its span ending at the last line kept."""
    if len(section.text) <= max_chars:
        return section
    text = section.text[:max_chars].rsplit("\n", 1)[0]
    return replace(section, text=text + "\n[...]", end=section.start + text.count("\n"))


def _fill(scored: Iterable[DocSection], char_cap: int, per_section: int) -> list[DocSection]:
    picked, used = [], 0
    for section in scored:
        cut = clip(section, per_section)
        if used + len(cut.text) > char_cap:
            continue
        picked.append(cut)
        used += len(cut.text)
    return picked


def rank_sections(
    sections: Iterable[DocSection],
    phrases: Iterable[str],
    *,
    heading_words: Iterable[str] = (),
    path_filter: Callable[[str], bool] = is_doc_path,
    char_cap: int = 12000,
    per_section: int = 3600,
) -> list[DocSection]:
    """Sections that use *phrases* most, user-facing documents first, under a cap."""
    phrases = [p.lower() for p in phrases]
    heading_words = [w.lower() for w in heading_words]
    scored: list[tuple[float, DocSection]] = []
    for s in sections:
        # A heading with nothing under it says nothing a page can use.
        if not path_filter(s.path) or "\n" not in s.text.strip():
            continue
        low, head = s.text.lower(), s.heading.lower()
        score = sum(low.count(p) for p in phrases) + 3 * sum(p in head for p in phrases)
        score += 4 * sum(w in head for w in heading_words)
        if not score:
            continue
        if is_user_doc(s.path):
            score *= 1.5
        scored.append((score / math.sqrt(len(s.text) / 800 + 1), s))
    scored.sort(key=lambda x: (-x[0], x[1].path, x[1].start))
    return _fill((s for _, s in scored), char_cap, per_section)


def terms(text: str) -> set[str]:
    """Content words of *text*, for overlap ranking."""
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def rank_by_overlap(
    sections: Iterable[DocSection],
    query: str,
    *,
    strong: set[str] = frozenset(),
    boost_words: tuple[str, ...] = (),
    char_cap: int = 12000,
    per_section: int = 2400,
    floor: float = 0.5,
) -> list[DocSection]:
    """Sections ranked by idf-weighted overlap with *query*'s vocabulary.

    *strong* holds the identifiers of the walkthroughs (traced function names,
    command words): a section must name one to qualify, and each counts three
    times. Normalised by the section's distinct-term count, and cut below
    *floor* of the best score so a weak tail does not fill the cap.
    """
    docs = [(s, terms(s.text)) for s in sections if is_doc_path(s.path)]
    df = Counter(t for _, ts in docs for t in ts)
    idf = {t: math.log(len(docs) / k) for t, k in df.items()}
    wanted = terms(query) | set(strong)
    scored: list[tuple[float, DocSection]] = []
    for s, ts in docs:
        hit, strong_hit = wanted & ts, strong & ts
        if not hit or (strong and not strong_hit):
            continue
        weight = sum(idf[t] for t in hit) + 2 * sum(idf[t] for t in strong_hit)
        boost = 1.5 if any(w in f"{s.path} {s.heading}".lower() for w in boost_words) else 1.0
        scored.append((boost * weight / math.sqrt(len(ts) + 20), s))
    if not scored:
        return []
    scored.sort(key=lambda x: (-x[0], x[1].path, x[1].start))
    top = scored[0][0]
    return _fill((s for score, s in scored if score >= floor * top), char_cap, per_section)


def readme_intro(sections: Iterable[DocSection], char_cap: int = 6000) -> list[DocSection]:
    """The root README from the top, one section per heading, decoration removed.

    Each section keeps its own span, so a sentence about the quickstart cites
    the quickstart's lines rather than the README as a whole.
    """
    readme = [s for s in sections if is_readme(s.path)]
    out, used = [], 0
    for s in readme:
        # Cut first, then drop decoration, so the span still counts real lines.
        cut = clip(s, char_cap - used)
        kept = [ln for ln in cut.text.splitlines() if not _DECORATION.match(ln)]
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
        if text and text != "[...]":
            out.append(replace(cut, text=text))
            used += len(text)
        if cut.text != s.text or used >= char_cap:
            break  # cut mid-document: what follows was not read
    return out
