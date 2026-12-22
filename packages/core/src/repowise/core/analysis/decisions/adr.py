"""Architecture Decision Record discovery and Nygard/MADR section parsing."""

from __future__ import annotations

import re
from collections.abc import Collection
from pathlib import Path

from repowise.core.fs_walk import walk_repo
from repowise.core.ingestion.traverser import is_output_dir, load_gitignore_spec

from .source_files import _SKIP_DIRS

# Conventional ADR homes at the repo root. Every ``.md`` directly inside one
# is a candidate regardless of filename.
_CONVENTIONAL_ROOT_DIRS = frozenset(
    {
        "adr",
        "adrs",
        "docs/adr",
        "docs/adrs",
        "docs/decisions",
        "decisions",
        "architecture",
        "doc/adr",
        "decision-records",
        "docs/decision-records",
    }
)
# Nested ADR homes recognized at arbitrary directory depths. Deliberately
# excludes "architecture" (#3057) to avoid sweeping up general design notes
# in package subdirectories.
_ADR_DIR_NAMES = frozenset({"adr", "adrs", "decisions"})
_ADR_SUFFIXES = frozenset(
    {
        "doc/adr",
        "docs/adr",
        "doc/adrs",
        "docs/adrs",
        "doc/decisions",
        "docs/decisions",
        "doc/decision-records",
        "docs/decision-records",
    }
)
_MAX_ADR_FILES = 60
# adr-tools records the ADR folder's path in this file (``adr init <dir>``).
_ADR_DIR_FILE = ".adr-dir"
# Pages that sit in an ADR folder but list or describe ADRs instead of being
# one: what is left of the file stem once numbers, separators and "adr" go.
_ADR_PAGE_STEMS = frozenset(
    {"readme", "index", "template", "overview", "toc", "summary", "contents"}
)
_STEM_TOKEN_RE = re.compile(r"[^\W\d_]+")
# A numbered or dated ADR name: 0007-x, ADR-012-x, adr_3, D14, 2022-03-25-x.
_ADR_SHAPED_NAME_RE = re.compile(r"^(?:adr|dr|d)?[-_ ]?\d+(?:[-_ .]|$)", re.IGNORECASE)
_FIRST_NUMBER_RE = re.compile(r"\d+")


def _adr_dir_kind(rel_dir: str, named_dirs: Collection[str] = ()) -> str | None:
    """``"dir"`` for an ADR directory, ``"sub"`` for a folder directly under one.

    *named_dirs* are the folders ``.adr-dir`` files name. A subfolder
    (``adr/v4/``, ``decisions/archive/``) is one level only, and only its
    numbered or dated files count, so notes kept beside the ADRs stay out.
    The root ``architecture`` folder has no subfolders counted (#3057).
    """
    if not rel_dir:
        return None
    if _is_named_adr_dir(rel_dir) or rel_dir in named_dirs:
        return "dir"
    parent, _, _ = rel_dir.rpartition("/")
    if parent in named_dirs or (parent != "architecture" and parent and _is_named_adr_dir(parent)):
        return "sub"
    return None


def _is_named_adr_dir(rel_dir: str) -> bool:
    """True when rel_dir's own name or root path marks it as an ADR folder."""
    if rel_dir in _CONVENTIONAL_ROOT_DIRS:
        return True
    parts = rel_dir.lower().split("/")
    return parts[-1] in _ADR_DIR_NAMES or (
        len(parts) >= 2 and f"{parts[-2]}/{parts[-1]}" in _ADR_SUFFIXES
    )


def is_adr_page(fname: str) -> bool:
    """True for a README, index, overview or template page, which is no ADR."""
    stem = fname.rsplit(".", 1)[0].lower()
    words = [w for w in _STEM_TOKEN_RE.findall(stem) if w not in ("adr", "adrs")]
    # "0001-index.md" is an ADR about indexes; "0000-overview.md" is a page.
    numbered = any(int(n) for n in _FIRST_NUMBER_RE.findall(stem))
    if not words:  # "adr.md" describes ADRs; "0007.md" is one
        return not _FIRST_NUMBER_RE.search(stem)
    if numbered:
        return False
    return "template" in words or (len(words) == 1 and words[0] in _ADR_PAGE_STEMS)


def is_adr_shaped_name(fname: str) -> bool:
    """True for a numbered or dated ADR filename."""
    return bool(_ADR_SHAPED_NAME_RE.match(fname))


def is_numbered_adr(rel_path: str) -> bool:
    """True for a numbered or dated file in an ADR folder, or an ``ADR-NNN`` file.

    A loose file elsewhere only counts when its name starts with ``adr`` and a
    number: a dated note that mentions an ADR is not one. Folders named by
    ``.adr-dir`` are not known here; their ADRs need a status to qualify.
    """
    folder, _, fname = rel_path.rpartition("/")
    if not is_adr_shaped_name(fname):
        return False
    return fname.lower().startswith("adr") or _adr_dir_kind(folder) is not None


def _newest_first(paths: list[Path]) -> list[Path]:
    """ADRs of one folder, highest number (or latest date) first."""

    def key(p: Path) -> tuple[int, str]:
        m = _FIRST_NUMBER_RE.search(p.stem)
        return (int(m.group()) if m else -1, p.name.lower())

    return sorted(paths, key=key, reverse=True)


def _read_adr_dir_file(repo_path: Path, dirpath: Path) -> str | None:
    """The repo-relative folder a ``.adr-dir`` file in *dirpath* names."""
    try:
        line = (dirpath / _ADR_DIR_FILE).read_text(encoding="utf-8-sig").strip().splitlines()
        target = (dirpath / line[0].strip()).resolve().relative_to(repo_path.resolve())
    except (OSError, UnicodeDecodeError, IndexError, ValueError):
        return None
    rel = target.as_posix()
    return None if rel == "." else rel


# Nygard/MADR section headings. Mapped to the ExtractedDecision fields they
# populate during the deterministic (LLM-free) parse.
_ADR_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_ADR_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
# Section names that never nest: "### Consequences" under "## Decision Outcome"
# (MADR) is its own section, not part of the decision.
_SECTION_KEYS = frozenset(
    {
        "status",
        "context",
        "context and problem statement",
        "decision",
        "decision outcome",
        "decision drivers",
        "rationale",
        "consequences",
        "positive consequences",
        "negative consequences",
        "considered options",
        "alternatives",
        "alternatives considered",
        "pros and cons of the options",
        "confirmation",
        "more information",
    }
)
# "背景（Context）": the bracketed English word names a translated heading.
_BRACKETED_RE = re.compile(r"[(（]\s*([a-z][a-z /&-]*?)\s*[)）]")
_LATIN_RE = re.compile(r"[a-z]")
# Numbering, emoji and markup around a heading: "1. Context", "📌 Status", "Decision 1:".
_HEADING_LEAD_RE = re.compile(r"^[\W\d_]+")
_HEADING_TAIL_RE = re.compile(r"[\W\d_]+$")
# Headings that name a Nygard section in another language or form. Only
# names seen in real ADRs: Chinese templates and a plural "Decisions".
_HEADING_SYNONYMS = {
    "背景": "context",
    "决策": "decision",
    "決策": "decision",
    "决定": "decision",
    "決定": "decision",
    "decisions": "decision",
    "状态": "status",
    "狀態": "status",
    "理由": "rationale",
    "原因": "rationale",
    "后果": "consequences",
    "後果": "consequences",
    "影响": "consequences",
    "影響": "consequences",
}
# "- **Status:** Accepted", "* Decision: ...", "**决定**：..." under the title.
_FIELD_RE = re.compile(r"^\s*(?:[-*+]\s+)?\**([^:：*\n]{1,40}?)\**\s*[:：](?!//)\s*\**\s*(.*)$")
_FIELD_KEYS = frozenset({"status", "context", "decision", "rationale", "consequences"})
# Other "Label: value" lines under the title are metadata (Date, Deciders,
# Tracking, Relates to), unless the label is long or the line runs on as prose.
_LABEL_MAX_WORDS = 4
_LABEL_MAX_CHARS = 120
_LINK_RE = re.compile(r"!?\[[^\]]*\]\([^)]*\)")
_MIN_PROSE_CHARS = 40
_ADR_STATUS_MAP = {
    "accepted": "active",
    "approved": "active",
    "active": "active",
    "proposed": "proposed",
    "draft": "proposed",
    "rejected": "deprecated",
    "deprecated": "deprecated",
    "superseded": "superseded",
    # Chinese ADR templates: adopted/accepted, proposed, deprecated, superseded.
    "已采用": "active",
    "已采纳": "active",
    "已接受": "active",
    "采用": "active",
    "采纳": "active",
    "接受": "active",
    "提议": "proposed",
    "草案": "proposed",
    "已废弃": "deprecated",
    "废弃": "deprecated",
    "已取代": "superseded",
    "已被取代": "superseded",
}


def find_adr_files(repo_path: Path, restrict_to_files: Collection[str] | None = None) -> list[Path]:
    """Collect candidate ADR files from the conventional dirs + name match.

    One :func:`walk_repo` pass answers both halves: files directly under an
    ADR directory (root-anchored, nested, named by ``.adr-dir``, or one level
    under one of those) rank ahead of loose ``*adr*.md`` name matches, and the
    cap is applied to the two buckets in that order. Inside each ADR directory
    the highest-numbered (newest) ADRs come first, so a folder over the cap
    keeps its current decisions. README, index and template pages are skipped.
    When restricted, only the named repo-relative files count toward the cap.

    Ignored paths are excluded. :mod:`repowise.core.fs_walk` prunes junk
    dirs and nested repos but deliberately reads no ignore files, so
    gitignore/``info/exclude`` handling is this function's job: without it
    a scratch dir that ``git status`` cannot see contributes ``active``
    decision records citing files no clone of the repo contains.
    """
    ignore = load_gitignore_spec(repo_path)
    wanted = set(restrict_to_files) if restrict_to_files is not None else None
    named_dirs: set[str] = set()
    conventional: list[Path] = []
    loose: list[Path] = []
    for dirpath, dirnames, filenames in walk_repo(
        repo_path, prune_dirs=_SKIP_DIRS, prune=is_output_dir
    ):
        rel_dir = dirpath.relative_to(repo_path).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        # Prune ignored and packaging-metadata subtrees in place. Ignored
        # DIRECTORIES match with a trailing slash, as git matches them.
        dirnames[:] = [
            d
            for d in dirnames
            if not d.endswith((".egg-info", ".dist-info"))
            and not ignore.match_file(f"{rel_dir}/{d}/" if rel_dir else f"{d}/")
        ]
        if _ADR_DIR_FILE in filenames and not ignore.match_file(
            f"{rel_dir}/{_ADR_DIR_FILE}" if rel_dir else _ADR_DIR_FILE
        ):
            named = _read_adr_dir_file(repo_path, dirpath)
            if named:
                named_dirs.add(named)

        dir_kind = _adr_dir_kind(rel_dir, named_dirs)
        found_here: list[Path] = []
        for fname in filenames:
            relative = f"{rel_dir}/{fname}" if rel_dir else fname
            if wanted is not None and relative not in wanted:
                continue
            bucket = _adr_bucket(fname, dir_kind, conventional, loose)
            if bucket is None:
                continue
            # A full loose bucket can never reach the output, so skip it.
            if bucket is loose and len(loose) >= _MAX_ADR_FILES:
                continue
            if ignore.match_file(relative):
                continue
            (found_here if bucket is conventional else loose).append(dirpath / fname)
        conventional.extend(_newest_first(found_here))

    # No dedup pass: walk_repo yields each directory once, and each file
    # lands in exactly one bucket.
    return [*conventional, *loose][:_MAX_ADR_FILES]


def _adr_bucket(
    fname: str, dir_kind: str | None, conventional: list[Path], loose: list[Path]
) -> list[Path] | None:
    """Which candidate list *fname* belongs in, or None if it is no ADR."""
    low = fname.lower()
    if not low.endswith(".md") or is_adr_page(low):
        return None
    if dir_kind == "dir" or (dir_kind == "sub" and is_adr_shaped_name(low)):
        return conventional
    if "adr" in low and "template" not in low:
        return loose
    return None


def read_front_matter(content: str) -> tuple[str, str, str]:
    """``(status, title, body)`` from an ADR's optional YAML front matter.

    Status and title are empty when the front matter does not set them, and
    the body is the document after the front matter (all of it when absent).
    """
    status = ""
    title = ""
    fm = _ADR_FRONTMATTER_RE.match(content)
    if not fm:
        return status, title, content
    for line in fm.group(1).splitlines():
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        key = k.strip().lower()
        val = v.strip().strip("\"'")
        if key == "status":
            status = val
        elif key == "title":
            title = val
    return status, title, content[fm.end() :]


def heading_key(raw: str) -> str:
    """The section name a heading stands for, lowercased and undecorated.

    Strips numbering and decoration ("2) Decision:", "📌 Status"), reads a
    translated heading by its bracketed English word ("背景（Context）"), and
    maps the few non-English section names real ADRs use.
    """
    text = raw.strip().lower()
    m = _BRACKETED_RE.search(text)
    if m:
        outside = text[: m.start()] + text[m.end() :]
        # "背景（Context）" reads as the bracket; "Status (Accepted)" as "status".
        text = outside if _LATIN_RE.search(outside) else m.group(1)
    text = _HEADING_TAIL_RE.sub("", _HEADING_LEAD_RE.sub("", text)) or text
    return _HEADING_SYNONYMS.get(text, text)


def _fence(line: str, fence: str | None) -> str | None:
    """The code fence open after *line*.

    A fence closes only on a run of its own character at least as long, so
    a ```` example holding a ``` block stays one fence.
    """
    m = _FENCE_RE.match(line)
    if not m:
        return fence
    if fence is None:
        return m.group(1)
    run = m.group(1)
    return None if run[0] == fence[0] and len(run) >= len(fence) else fence


def split_headings(text: str) -> dict[str, str]:
    """Map normalised markdown headings (:func:`heading_key`) to their bodies.

    A section runs to the next heading of the same or a higher level, so a
    ``## Decision`` keeps the ``###`` subsections it is written as. The H1
    title and the named ADR sections (:data:`_SECTION_KEYS`) never hold other
    sections. Lines in fenced code blocks are never headings, and the first
    non-empty body of a repeated heading wins.
    """
    sections: dict[str, str] = {}
    open_: list[tuple[str, int, list[str]]] = []
    fence: str | None = None
    for line in text.splitlines():
        fence = _fence(line, fence)
        m = None if fence else _ADR_HEADING_RE.match(line)
        if m:
            level = len(line) - len(line.lstrip("#"))
            key = heading_key(m.group(1))
            while open_ and _ends_section(open_[-1][1], level, key):
                _close_section(sections, open_.pop())
            for _, _, buf in open_:
                buf.append(line)
            open_.append((key, level, []))
            continue
        for _, _, buf in open_:
            buf.append(line)
    while open_:
        _close_section(sections, open_.pop())
    return sections


def _ends_section(open_level: int, level: int, key: str) -> bool:
    """Whether a heading of *level* named *key* ends a section open at *open_level*."""
    return open_level >= level or open_level == 1 or key in _SECTION_KEYS


def _close_section(sections: dict[str, str], section: tuple[str, int, list[str]]) -> None:
    """Record a finished section unless an earlier one of that name had a body."""
    key, _, buf = section
    if not sections.get(key):
        sections[key] = "\n".join(buf).strip()


def _lead_lines(text: str) -> list[str]:
    """The lines under an ADR's title, up to its first section heading.

    When the first heading is an H1 (the title), the lines between it and the
    next heading; otherwise (front matter carried the title) the lines before
    the first heading.
    """
    lines = text.splitlines()
    start: int | None = None
    fence: str | None = None
    for i, line in enumerate(lines):
        fence = _fence(line, fence)
        if fence or not _ADR_HEADING_RE.match(line):
            continue
        if start is None and line.startswith("# "):
            start = i + 1
            continue
        return lines[start or 0 : i]
    return lines[start or 0 :]


def lead_block(text: str) -> tuple[dict[str, str], str]:
    """``(fields, prose)`` from the lines under an ADR's title.

    *fields* holds ``Status:``/``Decision:``-style lines (bulleted or bold,
    any colon) keyed by :func:`heading_key`; a field runs on over following
    lines until a blank line, a bullet or the next field. *prose* is every
    other line, less the metadata label lines (``Date:``, ``**Relates to:**``)
    and their indented continuations that head the block before any prose.
    """
    fields: dict[str, str] = {}
    prose: list[str] = []
    # The field a line continues; "" while skipping a metadata label's lines.
    current: str | None = None
    for line in _lead_lines(text):
        current = _take_lead_line(line, current, fields, prose)
    return fields, "\n".join(prose).strip()


def _take_lead_line(
    line: str, current: str | None, fields: dict[str, str], prose: list[str]
) -> str | None:
    """File one lead line into *fields* or *prose*; return what the next line continues."""
    m = _FIELD_RE.match(line)
    key = heading_key(m.group(1)) if m else ""
    if m and key in _FIELD_KEYS:
        fields.setdefault(key, m.group(2).strip())
        return key
    if m and not any(p.strip() for p in prose) and _is_label_line(line, m.group(1)):
        return ""
    if _continues(line, current):
        if current:
            fields[current] = f"{fields[current]}\n{line.strip()}"
        return current
    prose.append(line)
    return None


def _continues(line: str, current: str | None) -> bool:
    """Whether *line* runs on from the field (or skipped label) *current*.

    A field runs on over any non-bullet line; a status or a label only over
    indented ones, so a decision written straight after ``Status:`` stays prose.
    """
    if current is None or not line.strip():
        return False
    if current and current != "status":
        return not line.lstrip().startswith(("-", "*", "+"))
    return line[:1].isspace()


def adr_sections(body: str) -> tuple[dict[str, str], str]:
    """``(sections, lead)``: :func:`split_headings` filled in from field lines.

    A ``Status:``/``Decision:`` line under the title stands in for a missing
    or empty section of that name; *lead* is the prose under the title.
    """
    sections = split_headings(body)
    fields, lead = lead_block(body)
    for key, value in fields.items():
        if not sections.get(key):
            sections[key] = value
    return sections, lead


def _is_label_line(line: str, label: str) -> bool:
    """True for a metadata ``Label: value`` line: a short label, bold or on a short line."""
    if len(label.split()) > _LABEL_MAX_WORDS:
        return False
    bold = line.lstrip("-*+ ").startswith("**") or line.lstrip().startswith("**")
    return bold or len(line.strip()) < _LABEL_MAX_CHARS


def is_decision_prose(text: str) -> bool:
    """True when *text* reads as a decision, not a list of links or a table.

    An index page is mostly link lines and table rows; a decision has at
    least a sentence of words outside its links.
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    listing = sum(1 for ln in lines if _is_listing_line(ln))
    words = _LINK_RE.sub("", "\n".join(ln for ln in lines if not ln.startswith("|")))
    return listing * 2 < len(lines) and len(words.strip()) >= _MIN_PROSE_CHARS


def _is_listing_line(line: str) -> bool:
    """A table row, a bare link, or a list item that leads with a link."""
    item = line.lstrip(" -*+.0123456789")
    return (
        line.startswith("|")
        or not _LINK_RE.sub("", line).strip(" -*+.0123456789")
        or (item != line and bool(_LINK_RE.match(item)))
    )


def bullets(text: str) -> list[str]:
    """Extract markdown bullet items from a section body."""
    out: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(("-", "*", "+")):
            item = s[1:].strip()
            if item:
                out.append(item)
    return out
