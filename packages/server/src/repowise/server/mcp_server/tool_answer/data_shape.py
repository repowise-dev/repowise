"""Ground data-shape questions ("what fields does each entry in X contain?").

Fuzzy retrieval scatters across every file that touches a blob, but the field
set usually lives verbatim in source: a documented ``{...}`` shape (high) or the
keys consumers read off the value (medium). Every field is a quoted token lifted
from source; ``None`` means nothing was grounded and retrieval runs as normal.
"""

from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path

from repowise.core.exclusion import build_exclude_spec, is_excluded
from repowise.server.mcp_server._meta import answer_hint as _answer_hint
from repowise.server.mcp_server._meta import build_meta as _build_meta
from repowise.server.mcp_server._page_paths import in_scope
from repowise.server.mcp_server.tool_answer.config import (
    _DATA_SHAPE_ACCESS_WINDOW,
    _DATA_SHAPE_DOC_WINDOW,
    _DATA_SHAPE_GREP_TIMEOUT_S,
    _DATA_SHAPE_MAX_FILES,
    _DATA_SHAPE_MIN_FIELDS,
    _DATA_SHAPE_MIN_IDENT_LEN,
)

# --- Question detection ---------------------------------------------------

# Nouns that, when present alongside a named identifier, mark a question as
# asking for a data shape rather than a mechanism ("how does X work").
_SHAPE_NOUNS = frozenset(
    {
        "field",
        "fields",
        "key",
        "keys",
        "column",
        "columns",
        "schema",
        "attribute",
        "attributes",
        "property",
        "properties",
        "shape",
        "structure",
    }
)
# Container nouns ("each entry in X", "what does each record hold") only count as
# a data-shape signal when paired with a containment verb, so "entry point" and
# "list items" don't over-fire.
_CONTAINER_NOUNS = frozenset(
    {"entry", "entries", "element", "elements", "record", "records", "item", "items"}
)
_CONTAINMENT_VERBS = ("contain", "consist", "comprise", "hold", "look like", "made of", "made up")

_WORD = re.compile(r"[a-z_]+")

# Longer than this with no `?` is a pasted report, not a question. Generous:
# genuine one-line shape questions are well under it.
_BARE_QUESTION_MAX_CHARS = 400

# Only `?` matters below; the other splits bound a question sentence so it
# cannot swallow the prose around it.
_SENTENCE_SPLIT = re.compile(r"(?<=[.?!])\s+|\n+")


def _interrogative_clauses(question: str) -> list[str]:
    """The parts of ``question`` that are actually asking something.

    A sentence ending in `?` is a question. A short input with no `?` is itself
    the question (people rarely punctuate); a longer one is a report and gets
    no clauses.
    """
    clauses = [s.strip() for s in _SENTENCE_SPLIT.split(question) if s.strip().endswith("?")]
    if clauses:
        return clauses
    if len(question) <= _BARE_QUESTION_MAX_CHARS:
        return [question]
    return []


def _is_data_shape_question(question: str, question_ids: set[str]) -> bool:
    """Whether ``question`` asks for the field set of a named data blob.

    Requires (a) a named identifier anywhere in the text, something to ground on,
    and (b) a lexical data-shape cue **inside an interrogative clause**: a shape
    noun (field/key/column/schema/...), or a container noun
    (entry/record/element/...) paired with a containment verb. Mechanism
    questions ("how does X work") carry neither and fall through.

    The clause restriction matters for pasted bodies: shape nouns like `field`
    appear incidentally in most bug reports, and without it the miner would
    answer a question nobody asked before retrieval runs.
    """
    if not question or not question_ids:
        return False
    return any(_clause_carries_shape_cue(c) for c in _interrogative_clauses(question))


# "What is the risk of changing how X stores its keys" asks about a change, not
# for the field set: the shape noun only names the thing being changed.
_CHANGE_CUE = re.compile(
    r"\b(?:risks? of|risky|impact of|blast radius|would break|breaks? if|changing|refactor\w*)\b",
    re.I,
)


def _clause_carries_shape_cue(clause: str) -> bool:
    if _CHANGE_CUE.search(clause):
        return False
    low = clause.lower()
    words = set(_WORD.findall(low))
    if words & _SHAPE_NOUNS:
        return True
    return bool(words & _CONTAINER_NOUNS) and any(v in low for v in _CONTAINMENT_VERBS)


# --- Source mining --------------------------------------------------------

# The closing quote must match the opening one: ``"doesn't" : "don't"`` holds no
# field.
_QUOTED_FIELD = re.compile(r"""(['"])([A-Za-z_][A-Za-z0-9_]*)\1""")
# A token right after ``:`` or ``|`` is a value (``{"fts": "ok"}``,
# ``{path: "vendored" | "generated"}``), not a key.
_VALUE_LEAD = re.compile(r"[:|]\s*$")
_QUOTED_TEXT = re.compile(r"(['\"]).*?\1")
# ``(?<!\$)``: a ``${...}`` template interpolation is code, not a shape.
_BRACE_GROUP = re.compile(r"(?<!\$)\{([^{}]*)\}")
# A block comment opens with ``/*`` (JSDoc ``/**``); ``*`` leads one of its lines
# only before a space, ``/`` or the end: Python's ``**{...}`` and ``*args`` are code.
_COMMENT_LINE = re.compile(r"^(?:#|//|--|/\*|\*(?:\s|/|$))")


def _neg_str(s: str) -> tuple[int, ...]:
    """Sort key that inverts string order (smaller string -> larger key).

    Lets a ``max()`` tie-break toward the alphabetically-first path.
    """
    return tuple(-ord(c) for c in s)


_MAX_SHAPE_IDENTIFIERS = 4


def _specific_identifiers(question_ids: set[str]) -> list[str]:
    """Keep only identifiers specific enough to ground a data shape on.

    A bare short/generic token ("id", "row") greps the whole tree and mines an
    incoherent field union. Require a real data-name shape: long enough, and
    either snake_case or CamelCase (a name a schema/blob actually carries).
    Longest first so the most specific blob name is tried before its prefixes.
    """
    kept = [
        q
        for q in question_ids
        if len(q) >= _DATA_SHAPE_MIN_IDENT_LEN and ("_" in q or any(c.isupper() for c in q))
    ]
    # Each one costs a whole-repo grep run one after another; a pasted issue
    # body names dozens. Name tie-break keeps the cut deterministic.
    return sorted(kept, key=lambda q: (-len(q), q))[:_MAX_SHAPE_IDENTIFIERS]


# Pathspecs limiting the grep to source and excluding heavy/vendored dirs. The
# exclusions matter for the --no-index fallback (a non-git tree has no ignore
# file); they're harmless on a tracked grep (those dirs are gitignored anyway).
_GREP_PATHSPECS = (
    "*.py",
    "*.ts",
    "*.tsx",
    ":!**/node_modules/**",
    ":!**/.venv/**",
    ":!**/dist/**",
    ":!**/build/**",
)
_TEST_PATH = re.compile(r"(^|/)tests?(/|$)|(^|/)test_[^/]*$|_test\.[^/]+$|\.spec\.[^/]+$")


def _order_candidates(files: list[str]) -> list[str]:
    """Order files so the one that *documents* the shape is scanned first.

    Test/fixture files build shapes but never document them, so they sort last
    (a fixture's incidental dict literal must not be the field set we mine when
    a real doc exists). Within each group, shallower paths first, then name -
    a declared schema usually lives nearer the package root than its consumers.
    """
    return sorted(
        files,
        key=lambda p: (bool(_TEST_PATH.search(p)), p.count("/"), p),
    )


def _run_grep(
    repo_root: Path, args: list[str], identifier: str
) -> subprocess.CompletedProcess | None:
    """Run a bounded, transport-safe ``git grep`` variant; ``None`` on failure."""
    from repowise.server.mcp_server import _state

    if not _state.git_available():
        return None
    try:
        return subprocess.run(
            # --no-pager + stdin=DEVNULL are load-bearing: this can run inside a
            # stdio MCP server whose stdin IS the JSON-RPC pipe, so a pager that
            # reads stdin would deadlock the transport.
            [
                "git",
                "--no-pager",
                # A path with a non-ASCII byte prints quoted, a name no file has.
                "-c",
                "core.quotepath=off",
                "grep",
                # --no-color: this output is parsed, so a user's
                # ``color.ui=always`` git config must not wrap paths in ANSI
                # escapes (which would corrupt exclusion filtering and reads).
                "--no-color",
                *args,
                "-l",
                "-I",
                "-F",
                "-w",
                "-e",
                identifier,
                "--",
                *_GREP_PATHSPECS,
            ],
            cwd=str(repo_root),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=_DATA_SHAPE_GREP_TIMEOUT_S,
        )
    except Exception:
        return None


def _grep_identifier_files(repo_root: Path, identifier: str, spec: object = None) -> list[str]:
    """Source files naming ``identifier`` (whole word), repo-relative.

    Tracked ``git grep`` first; on a non-git tree (returncode 128) retry with
    ``--no-index``, which ignores ``.gitignore``, so ``spec`` filters the hits
    like every other MCP read path. Returns the full match set; the caller
    orders then caps, so the documenting file is never dropped.
    """
    proc = _run_grep(repo_root, [], identifier)
    if proc is not None and proc.returncode == 128:
        # Not a git repository - grep the filesystem directly.
        proc = _run_grep(repo_root, ["--no-index"], identifier)
    if proc is None or proc.returncode not in (0, 1):
        return []
    paths = [ln.strip().replace("\\", "/") for ln in proc.stdout.splitlines() if ln.strip()]
    if spec is not None:
        paths = [p for p in paths if not is_excluded(p, spec)]
    return paths


def _read_lines(repo_root: Path, rel_path: str) -> list[str] | None:
    """Read a repo-relative file's lines, refusing any path outside the root."""
    from repowise.server.mcp_server._helpers import read_repo_file_text

    text = read_repo_file_text(repo_root, rel_path, allow_extracted=False)
    return text.splitlines() if text is not None else None


def _docstring_line_set(lines: list[str]) -> set[int]:
    """1-based line numbers that fall inside a triple-quoted docstring.

    Approximate (toggles on triple-quote parity, not a real parser) but enough
    to tell a documented ``{...}`` shape from an executable dict literal. A
    one-line docstring (two markers on one line) counts as inside.
    """
    in_doc = False
    doc: set[int] = set()
    for idx, line in enumerate(lines, 1):
        cnt = line.count('"""') + line.count("'''")
        if cnt % 2 == 1:
            doc.add(idx)  # the boundary line itself is part of the docstring
            in_doc = not in_doc
        elif in_doc:
            doc.add(idx)
        elif cnt >= 2:
            doc.add(idx)  # a self-contained one-line docstring
    return doc


def _fields_in_order(text: str) -> list[str]:
    """Quoted field-name tokens inside ``text``, in order, deduped, >=2 chars."""
    seen: list[str] = []
    for m in _QUOTED_FIELD.finditer(text):
        tok = m.group(2)
        before = text[: m.start()]
        unquoted = _QUOTED_TEXT.sub("", before)
        # After ``:``/``|``, or inside ``[...]`` (``{"status": ["queued"]}``): a value.
        if _VALUE_LEAD.search(before) or unquoted.count("[") > unquoted.count("]"):
            continue
        if len(tok) >= 2 and tok not in seen:
            seen.append(tok)
    return seen


def _mention_lines(lines: list[str], identifier: str) -> list[int]:
    """1-based line numbers where ``identifier`` appears as a whole word."""
    pat = re.compile(r"\b" + re.escape(identifier) + r"\b")
    return [idx for idx, line in enumerate(lines, 1) if pat.search(line)]


def _doc_shape_in_file(
    lines: list[str], identifier: str, mentions: list[int], backtick_doc: bool = True
) -> tuple[list[str], int] | None:
    """A documented ``{...}`` field shape near an identifier mention, if any.

    A brace group counts only when it is in documentation context (inside a
    docstring, on a comment line, or, in Python, wrapped in RST/markdown
    backticks; a backtick in TypeScript opens a template literal, which is
    code), carries >= _DATA_SHAPE_MIN_FIELDS quoted tokens, and sits within
    _DATA_SHAPE_DOC_WINDOW lines of a mention of the identifier on a line the
    documentation is about (:func:`_owned_span`). Returns ``(fields, line)`` for
    the first such brace, or ``None``.
    """
    text = "\n".join(lines)
    doc_lines = _docstring_line_set(lines)
    comment_lines = {i for i, ln in enumerate(lines, 1) if _COMMENT_LINE.match(ln.lstrip())}
    for m in _BRACE_GROUP.finditer(text):
        start_line = text.count("\n", 0, m.start()) + 1
        span = _owned_span(lines, start_line, doc_lines, comment_lines)
        # A backtick in Python prose (RST/markdown) counts, but not inside a
        # triple-quoted expression _owned_span already refused.
        loose = backtick_doc and start_line not in doc_lines
        if span is None and loose and "`" in lines[start_line - 1]:
            span = (start_line - _DATA_SHAPE_DOC_WINDOW, start_line + _DATA_SHAPE_DOC_WINDOW)
        if span is None:
            continue
        fields = _fields_in_order(m.group(1))
        if len(fields) < _DATA_SHAPE_MIN_FIELDS:
            continue
        lo = max(span[0], start_line - _DATA_SHAPE_DOC_WINDOW)
        hi = min(span[1], start_line + _DATA_SHAPE_DOC_WINDOW)
        if any(lo <= ml <= hi for ml in mentions):
            return fields, start_line
    return None


_DOCSTRING_OPEN = re.compile(r"^[rRuUbBfF]?(?:\"{3}|'{3})")
_DEF_LINE = re.compile(r"^\s*(?:async\s+def|def|class)\s")


def _block(line: int, members: set[int]) -> tuple[int, int]:
    """First and last line of the run of *members* holding *line*."""
    lo, hi = line, line
    while lo - 1 in members:
        lo -= 1
    while hi + 1 in members:
        hi += 1
    return lo, hi


def _owned_span(
    lines: list[str], brace: int, doc_lines: set[int], comment_lines: set[int]
) -> tuple[int, int] | None:
    """The lines whose names the doc holding the brace at *brace* is about.

    A docstring documents itself and the ``def``/``class`` it opens under (back
    to that line, or the one line above for an attribute docstring); a name the
    body uses after it, or a def above that one, is another name. A comment
    documents its own block, the line just above it and the code line after it;
    a name further away belongs to another line. ``None`` when the brace is in
    neither, including a triple-quoted string that is an expression, not a
    docstring.
    """
    if brace in doc_lines:
        lo, hi = _block(brace, doc_lines)
        if not _DOCSTRING_OPEN.match(lines[lo - 1].lstrip()):
            return None
        owner = lo - 1
        for i in range(lo - 1, max(lo - 1 - _DATA_SHAPE_DOC_WINDOW, 0), -1):
            if _DEF_LINE.match(lines[i - 1]):
                owner = i
                break
        return owner, hi
    if brace in comment_lines:
        lo, hi = _block(brace, comment_lines)
        after = next((i for i in range(hi + 1, len(lines) + 1) if lines[i - 1].strip()), hi)
        return lo - 1, after
    return None


# A ``<receiver>.get("<key>")`` access - group(1) receiver, group(2) key.
_GET_ACCESS = re.compile(r"([A-Za-z_]\w*)\s*\.\s*get\(\s*['\"]([A-Za-z_]\w*)['\"]")


def _alias_keys_on_documented_lines(
    lines: list[str], doc_fields: set[str]
) -> list[tuple[str, int]]:
    """Alias keys a documented field is read as a fallback for.

    Targets one idiom: ``<recv>.get("<A>") or <recv>.get("<B>")`` where one key
    is documented, so the other is its alias. The ``or`` and the shared receiver
    keep incidental co-mentions out. Returns ``(alias, line)`` for keys not in
    ``doc_fields``.
    """
    out: list[tuple[str, int]] = []
    for idx, line in enumerate(lines, 1):
        if " or " not in line:
            continue
        by_recv: dict[str, list[str]] = {}
        for m in _GET_ACCESS.finditer(line):
            by_recv.setdefault(m.group(1), []).append(m.group(2))
        for keys in by_recv.values():
            if len(keys) < 2 or not any(k in doc_fields for k in keys):
                continue
            for k in keys:
                if k not in doc_fields:
                    out.append((k, idx))
    return out


def _accessed_fields_in_file(
    lines: list[str], identifier: str, mentions: list[int]
) -> list[tuple[str, int]]:
    """Field keys pulled off the value bound from the identifier in this file.

    Finds a variable bound to the identifier on a mention line (``for VAR in
    ...ident...`` or ``VAR = ...ident...``), then mines ``VAR.get("f")`` /
    ``VAR["f"]`` within the next _DATA_SHAPE_ACCESS_WINDOW lines. Also mines
    direct ``ident.get("f")`` / ``ident["f"]`` accesses (when the identifier is
    itself the dict). Returns ``(field, line)`` pairs in first-seen order.
    """
    bind_re = re.compile(
        r"\bfor\s+([A-Za-z_]\w*)\s+in\b.*\b"
        + re.escape(identifier)
        + r"\b|\b([A-Za-z_]\w*)\s*=\s*.*\b"
        + re.escape(identifier)
        + r"\b"
    )
    # Variables to mine accesses on, each scoped to the line it was bound at.
    scoped: list[tuple[str, int]] = []
    mention_set = set(mentions)
    for idx, line in enumerate(lines, 1):
        if idx not in mention_set:
            continue
        m = bind_re.search(line)
        if m:
            var = m.group(1) or m.group(2)
            if var and var != identifier:
                scoped.append((var, idx))
    # The identifier itself, mined across every one of its mention lines.
    scoped.extend((identifier, ml) for ml in mentions)

    found: list[tuple[str, int]] = []
    seen: set[str] = set()
    for var, start in scoped:
        get_re = re.compile(r"\b" + re.escape(var) + r"\s*\.\s*get\(\s*['\"]([A-Za-z_]\w*)['\"]")
        sub_re = re.compile(r"\b" + re.escape(var) + r"\s*\[\s*['\"]([A-Za-z_]\w*)['\"]\s*\]")
        hi = min(start + _DATA_SHAPE_ACCESS_WINDOW, len(lines))
        for i in range(start - 1, hi):
            for rx in (get_re, sub_re):
                for m in rx.finditer(lines[i]):
                    tok = m.group(1)
                    if len(tok) >= 2 and tok not in seen:
                        seen.add(tok)
                        found.append((tok, i + 1))
    return found


def mine_data_shape(
    repo_root: Path | None, question_ids: set[str], scope: str | None = None
) -> dict | None:
    """Ground the field set of a named data blob directly from source.

    Blocking (subprocess grep + file reads) - call via ``asyncio.to_thread``.
    Tries each specific identifier the question named; the first that grounds
    wins. Returns ``None`` when nothing is grounded so the caller falls through
    to normal retrieval. Under a *scope* only files inside it ground: a shape
    from elsewhere answers a question the caller did not ask.

    Return shape::

        {
          "identifier": str,
          "fields": [str, ...],           # ordered, deduped, all from source
          "grounding": "docstring" | "access",
          "confidence": "high" | "medium",
          "sources": [{"file", "line", "kind"}],   # kind in {docstring, access}
          # docstring grounding only, and only when present: keys consumers read
          # beside a documented field that the doc omits (aliases / optional keys)
          "also_accessed": [{"field", "file", "line"}],
        }
    """
    if repo_root is None:
        return None
    try:
        root = Path(str(repo_root))
    except Exception:
        return None

    # ``--no-index`` ignores .gitignore, so grep hits are filtered through this.
    exclude_spec = build_exclude_spec(root)

    for identifier in _specific_identifiers(question_ids):
        files = [
            p for p in _grep_identifier_files(root, identifier, exclude_spec) if in_scope(p, scope)
        ]
        if not files:
            continue
        # Scan documenting files first, then cap: the file that documents the
        # shape need not sort first among dozens of consumers.
        files = _order_candidates(files)[:_DATA_SHAPE_MAX_FILES]

        doc_hits: list[tuple[frozenset, list[str], str, int]] = []
        access_fields: list[str] = []
        access_sources: list[dict] = []
        access_seen: set[str] = set()
        file_lines: dict[str, list[str]] = {}  # cached for the divergence pass

        for rel in files:
            lines = _read_lines(root, rel)
            if not lines:
                continue
            mentions = _mention_lines(lines, identifier)
            if not mentions:
                continue
            file_lines[rel] = lines
            doc = _doc_shape_in_file(lines, identifier, mentions, rel.endswith(".py"))
            if doc is not None:
                fields, line = doc
                doc_hits.append((frozenset(fields), fields, rel, line))
            for field, line in _accessed_fields_in_file(lines, identifier, mentions):
                if field not in access_seen:
                    access_seen.add(field)
                    access_fields.append(field)
                    access_sources.append({"file": rel, "line": line, "kind": "access"})

        # A documented shape is authoritative. When several files document a
        # shape, take the most common set (mode), tie-broken by size then path,
        # so one file's incidental brace can't override a repeated schema doc.
        if doc_hits:
            by_set: dict[frozenset, list[tuple[list[str], str, int]]] = {}
            for fset, fields, rel, line in doc_hits:
                by_set.setdefault(fset, []).append((fields, rel, line))

            def _rank(item: tuple[frozenset, list[tuple[list[str], str, int]]]):
                fset, group = item
                # Most files agreeing wins; then more fields; then the
                # alphabetically-first documenting path (deterministic).
                first_path = min(t[1] for t in group)
                return (len(group), len(fset), _neg_str(first_path))

            best_set, _ = max(by_set.items(), key=_rank)
            group = sorted(by_set[best_set], key=lambda t: t[1])
            fields = group[0][0]
            sources = [{"file": rel, "line": line, "kind": "docstring"} for _f, rel, line in group]
            # Corroborating access sites (same-named fields) strengthen the cite
            # trail without changing the authoritative doc field set.
            for src in access_sources:
                if any(src["file"] == s["file"] for s in sources):
                    continue
                sources.append(src)
            # Keys consumers read beside a documented field that the doc omits
            # (an alias): "no Read needed" must not hide a key the code handles.
            doc_field_set = set(fields)
            also_accessed: list[dict] = []
            also_seen: set[str] = set()
            for rel, lines in file_lines.items():
                for key, line in _alias_keys_on_documented_lines(lines, doc_field_set):
                    if key not in also_seen:
                        also_seen.add(key)
                        also_accessed.append({"field": key, "file": rel, "line": line})
            result: dict = {
                "identifier": identifier,
                "fields": fields,
                "grounding": "docstring",
                "confidence": "high",
                "sources": sources,
            }
            if also_accessed:
                result["also_accessed"] = also_accessed
            return result

        # No documented shape - fall back to consistent key accesses.
        if len(access_fields) >= _DATA_SHAPE_MIN_FIELDS:
            return {
                "identifier": identifier,
                "fields": access_fields,
                "grounding": "access",
                "confidence": "medium",
                "sources": access_sources,
            }

    return None


def _data_shape_prose(grounded: dict, citations: list[str]) -> tuple[str, str]:
    """The ``answer`` and ``note`` for a mined data shape, by how it was grounded.

    A documented shape is authoritative and says so (cite it, no verification
    Read). A usage-mined shape is the keys consumers actually pull off the value,
    which may be a subset of what is stored, so it asks to be verified.
    """
    ident = grounded["identifier"]
    fields = grounded["fields"]
    sources = grounded["sources"]
    also_accessed = grounded.get("also_accessed") or []
    field_list = ", ".join(f"`{f}`" for f in fields)

    if grounded["grounding"] != "docstring":
        first = sources[0]
        return (
            f"Each entry in `{ident}` is accessed with {len(fields)} key(s): "
            f"{field_list}. These are the keys consumers actually pull off the "
            f"parsed value (e.g. {first['file']}:{first['line']}); this is mined "
            "from usage, not a declared schema, so verify if you need the full set.",
            "Grounded in the key accesses mined from consumer source (no "
            "documented shape was found). Medium confidence: these are the keys "
            "the code reads, which may be a subset of the stored fields.",
        )

    doc_src = next((s for s in sources if s["kind"] == "docstring"), None)
    where = f"{doc_src['file']}:{doc_src['line']}" if doc_src else citations[0]
    if not also_accessed:
        return (
            f"Each entry in `{ident}` has {len(fields)} field(s): {field_list}. "
            f"This is the documented shape at {where}; cite it directly, no "
            "verification Read needed.",
            "Grounded in the documented field shape mined from source (the "
            "quoted keys in the docstring/comment at the cited line). "
            "data_shape.sources lists every field's origin line.",
        )

    alias_list = ", ".join(f"`{a['field']}`" for a in also_accessed)
    first_alias = also_accessed[0]
    return (
        f"Each entry in `{ident}` has {len(fields)} documented field(s): "
        f"{field_list} (documented shape at {where}). Consumers also read "
        f"{alias_list} as a fallback (e.g. {first_alias['file']}:"
        f"{first_alias['line']}) - an alias the docstring omits, so handle "
        f"{alias_list} too if you touch this.",
        "Grounded in the documented field shape, plus alias key(s) "
        "consumers read beside a documented field that the docstring "
        "omits (see data_shape.also_accessed). The documented fields are "
        "authoritative; the aliases are real keys the code defends against.",
    )


def build_data_shape_payload(grounded: dict, t0: float, repository) -> dict:
    """Shape a grounded data-shape result into a get_answer response.

    ``grounded`` is :func:`mine_data_shape`'s return. Cite the exact source
    lines the fields were lifted from; a docstring shape is authoritative
    (confidence high, no verification Read), a usage-mined shape is medium.
    """
    ident = grounded["identifier"]
    fields = grounded["fields"]
    sources = grounded["sources"]
    also_accessed = grounded.get("also_accessed") or []
    citations = sorted({s["file"] for s in sources})
    answer, note = _data_shape_prose(grounded, citations)
    payload: dict = {
        "answer": answer,
        "citations": citations,
        "confidence": grounded["confidence"],
        "grounding": "data_shape",
        "data_shape": {
            "identifier": ident,
            "fields": fields,
            "sources": sources,
            **({"also_accessed": also_accessed} if also_accessed else {}),
        },
        "fallback_targets": citations,
        "retrieval": [],
        "note": note,
        "_meta": _build_meta(
            timing_ms=(time.perf_counter() - t0) * 1000,
            hint=_answer_hint(grounded["confidence"]),
            repository=repository,
            targets=citations,
        ),
    }
    return payload
