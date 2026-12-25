"""Question identifier extraction + symbol anchoring for retrieval hits.

Pull the identifiers a question names, anchor the files that define them, and
inline the union of a homonym's bodies. Hydration, live source reads, masking
and the withheld-definition scan live in sibling modules and are re-exported
here, since callers and tests import them from this module.
"""

from __future__ import annotations

import asyncio
import os.path
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from repowise.core.code_origin import path_origin
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import WikiSymbol
from repowise.core.support_paths import is_doc_or_config_path
from repowise.core.symbol_spans import symbol_at
from repowise.server._test_flags import FileTestFlags
from repowise.server.mcp_server._helpers import read_repo_file_text
from repowise.server.mcp_server._line_hits import (
    _GIT_GREP_SECONDS,
    _git_paths,
    _listed_files,
    prefetch_word_scans,
    production_only,
    scan_flags,
    word_scan,
)
from repowise.server.mcp_server._page_paths import in_scope
from repowise.server.mcp_server._query_shape import (
    _WORD_CHAIN_RE,
    _folds_case,
    _has_code_extension,
    _identifier_shaped,
    _looks_like_code_name,
    _unmistakably_code,
)
from repowise.server.mcp_server._query_terms import paths_the_question_names, split_humps
from repowise.server.mcp_server._verify import verify_and_heal
from repowise.server.mcp_server.tool_answer.config import (
    _ANCHOR_KINDS,
    _ANCHOR_TOPICAL_FILES,
    _ENRICH_TOP_N_HITS,
    _HIGH_CONFIDENCE_SCORE_FLOOR,
    _HOMONYM_UNION_BODY_MAX_LINES,
    _HOMONYM_UNION_CHAR_BUDGET,
    _HOMONYM_UNION_PROSE_DEF_CEILING,
    _INLINE_BODY_MAX_LINES,
    _INLINE_BODY_MAX_SYMBOLS,
    _LITERAL_SCAN_MAX_TOKENS,
    _SPECIFIC_TOKEN_MAX_FILES,
    _STOPWORDS,
    _UNINDEXED_LINES_MAX,
)
from repowise.server.mcp_server.tool_answer.hydration import (  # noqa: F401  re-exported
    _DEFINE_KIND_RANK,
    _STEM_SUFFIXES,
    _hydrate_candidate_defines,
    _hydrate_symbols_for_hits,
    _question_names_symbol,
    _stem,
    _stem_hit,
    _symbol_relevance,
    _text_stems,
)
from repowise.server.mcp_server.tool_answer.source import (  # noqa: F401  re-exported
    _SIG_TERMINATOR_RE,
    _read_repo_text,
    _read_signature_from_source,
    _read_symbol_source,
)
from repowise.server.mcp_server.tool_answer.string_mask import (  # noqa: F401  re-exported
    _BACKTICK_STRING_SUFFIXES,
    _QUOTEISH_RE,
    _REGEX_CAN_START_AFTER,
    _REGEX_CAN_START_AFTER_WORD,
    _has_backtick_strings,
    _Masked,
    _regex_position,
    _skip_quoted,
    _skip_regex,
    _string_masked_lines,
    _walk_string_state,
)
from repowise.server.mcp_server.tool_answer.withheld import (  # noqa: F401  re-exported
    _BRACE_MEMBER,
    _DECL_MODIFIERS,
    _FIRST_WORD_RE,
    _NOT_A_DEFINITION,
    _RESERVED_NAMES,
    _UNBOUNDED_INDENT,
    _WITHHELD_DEF_PATTERNS,
    _WITHHELD_MAX_SYMBOLS,
    _indent_width,
    _match_definition,
    withheld_definitions,
)
from repowise.server.mcp_server.tool_search import _is_test_query, _prose_dominates


def _extract_question_identifiers(question: str) -> set[str]:
    """Pull out Python-looking identifiers the question names explicitly.

    snake_case, CamelCase and dotted paths, at least 3 chars and not
    stopwords. Drives question-aware promotion in ``_hydrate_symbols_for_hits``.
    """
    ids: set[str] = set()
    for tok in _WORD_CHAIN_RE.findall(question):
        # A file name (``call_resolver.py``) yields its stem: the stem may name
        # a class (``UserService.java``), the extension never names code.
        # A dotted name yields both the full thing and each part.
        if _has_code_extension(tok):
            tok = os.path.splitext(tok)[0]
        for c in (tok, *tok.split(".")):
            if c.lower() not in _STOPWORDS and _identifier_shaped(c):
                ids.add(c)
    return ids


def _named_file_stems(question: str) -> set[str]:
    """Stems of the file names *question* writes (``call_resolver.py`` -> ``call_resolver``)."""
    stems = [os.path.splitext(t)[0] for t in _WORD_CHAIN_RE.findall(question) if _has_code_extension(t)]
    return {part for stem in stems for part in (stem, *stem.split("."))}


# A plain word the noun beside it types as code: "the main function", "the run
# method", "function main". The word alone is not identifier-shaped, so
# :func:`_extract_question_identifiers` never sees it.
_ROLE_NOUNS = r"(?:function|func|fn|method|procedure|routine|class|struct|interface|trait|enum)"
# Only a word between a determiner (or the question's start) and the noun: in
# "which class handles retries" or "the function validates input" the word
# after the noun is a verb, so that order is never read as a name.
_ROLE_NAMED_RE = re.compile(
    rf"(?:^|\b(?:the|a|an|its|this|that)\s+)([A-Za-z_][A-Za-z0-9_]*)\s+{_ROLE_NOUNS}\b",
    re.IGNORECASE,
)


async def role_named_symbols(session, repo_id: str, question: str, known: set[str]) -> set[str]:
    """Plain words the question types as code that resolve to exactly one file.

    "Where is the main function of the agentd daemon" names ``main``, which
    is defined in ninety files; the question's other words (``agentd``)
    name one of them. A word only joins when its definitions are in one file,
    or its path words narrow them to one, so a role noun never turns an
    adjective ("the same function") or a common name into a union of bodies.
    """
    words = {
        w.lower()
        for m in _ROLE_NAMED_RE.finditer(question)
        for w in m.groups()
        if w
        and len(w) >= 3
        and w.lower() not in _STOPWORDS
        and not re.fullmatch(_ROLE_NOUNS, w, re.IGNORECASE)
    }
    if not words:
        return set()
    # Case-folded: "Main function ..." opens a sentence and still names ``main``.
    res = await session.execute(
        select(WikiSymbol.name, WikiSymbol.file_path).where(
            WikiSymbol.repository_id == repo_id,
            func.lower(WikiSymbol.name).in_(sorted(words)),
            WikiSymbol.kind.in_(list(_ANCHOR_KINDS)),
        )
    )
    # One group per folded word, so ``main`` and a class ``Main`` elsewhere are
    # one name with two files, which the question's words must narrow to one.
    files: dict[str, dict[str, set[str]]] = {}
    for name, path in res.all():
        if path:
            files.setdefault(name.lower(), {}).setdefault(path, set()).add(name)
    named: set[str] = set()
    for word, by_path in files.items():
        ordered = sorted(by_path)
        pinned = (
            ordered
            if len(ordered) == 1
            else paths_the_question_names(word, ordered, question, best_only=True)
        )
        if len(pinned) == 1:
            named |= by_path[pinned[0]] - known
    return named


def union_defers_to_synthesis(
    question: str, question_ids: set[str], union_groups: dict
) -> bool:
    """True when an answer-by-union should fall through to synthesis.

    A union answers a small set of parallel implementations, not a prose
    question that merely mentions a generic many-def method. Both must hold:

    * ``_prose_dominates``: a bare symbol lookup still unions.
    * The def count exceeds ``_HOMONYM_UNION_PROSE_DEF_CEILING``.
    """
    if not union_groups:
        return False
    total_defs = sum(len(defs) for defs in union_groups.values())
    if total_defs <= _HOMONYM_UNION_PROSE_DEF_CEILING:
        return False
    return _prose_dominates(question, list(question_ids))


def is_symbol_lookup_question(question: str, question_ids: set[str]) -> bool:
    """True when the question IS the symbol names, not prose that mentions them.

    For a lookup the served body is the answer, so truncating it is a loss on
    its own; for prose the body is evidence for a claim.

    Stricter than ``_prose_dominates``, which counts ASCII tokens and so reads
    non-Latin-script questions and identifier-dense English as bare lookups.
    Removing the identifiers and checking for any surviving word character is
    script-independent.
    """
    if not question_ids:
        return False
    residual = question
    for ident in sorted(question_ids, key=len, reverse=True):
        residual = residual.replace(ident, " ")
    if re.search(r"\w", residual, re.UNICODE):
        return False
    return not _prose_dominates(question, list(question_ids))


def _value_entry(s: dict, path: str) -> dict | None:
    """The extractable assignment for one hydrated symbol, or None."""
    if not s.get("_matched") or s.get("kind") not in ("constant", "variable"):
        return None
    sig = s.get("signature") or ""
    if "=" not in sig:
        return None
    entry = {
        "name": s.get("name"),
        "signature": sig,
        "file": path,
        "line": s.get("start_line"),
        "answer": f"{sig}  ({path}:{s.get('start_line')})",
    }
    # Multi-line values: include the live body the hydrator attached.
    excerpt = s.get("source_excerpt")
    if excerpt and excerpt.strip() != sig.strip():
        entry["value_source"] = excerpt
    return entry


def _extract_value_answer(
    hits: list[dict], question_ids: set[str], question: str
) -> dict | None:
    """Verbatim-assignment answer for value-shaped questions (the C1 fast path).

    A matched constant/variable's signature is the verbatim assignment from
    live source, so it is the answer, with no LLM call. An exact name match
    wins. A name that only contains a question identifier (``Symbol`` inside
    ``SymbolKind``) is a coincidence unless the question's words spell every
    part of it; otherwise None, so synthesis and its gates answer instead.
    """
    qids_lower = {q.lower() for q in question_ids}
    question_stems = _text_stems(question)
    question_parts = _name_parts(question)
    spelled: dict | None = None
    for h in hits[:_ENRICH_TOP_N_HITS]:
        path = h.get("target_path")
        for s in (h.get("symbols") or []) if path else []:
            entry = _value_entry(s, path)
            if entry is None:
                continue
            name = entry["name"] or ""
            if name.lower() in qids_lower:
                entry["exact_name"] = True
                return entry
            if spelled is None and _question_spells(name, question_stems, question_parts):
                spelled = entry
    return spelled


def _name_parts(text: str) -> set[str]:
    """Lowercased hump- and separator-split parts of *text*, short ones included."""
    return {p.lower() for p in re.split(r"[^A-Za-z0-9]+", split_humps(text)) if p}


def _question_spells(name: str, question_stems: set[str], question_parts: set[str]) -> bool:
    """Whether the question's words cover every part of *name*."""
    name_stems = _text_stems(name)
    if not name_stems or not all(_stem_hit(t, question_stems) for t in name_stems):
        return False
    # _text_stems drops parts under 3 chars, so `V2` in `MAX_V2` must appear as is.
    return all(p in question_parts for p in _name_parts(name) if len(p) < 3)


def def_verifier(session_factory: Any, repo_root: Path | None) -> Callable[[Any], Awaitable[dict]]:
    """A def's dict with bounds checked against the live file, ``_approx`` when not.

    Anchored and union bodies are served at high trust, so a drifted row would
    ground them in the wrong lines. One live read per file, cached.
    """
    text_cache: dict[str, str | None] = {}

    async def verified(row) -> dict:
        d = _symbol_def_dict(row)
        if row.file_path not in text_cache:
            text_cache[row.file_path] = _read_repo_text(repo_root, row.file_path)
        text = text_cache[row.file_path]
        if text is None:
            d["_approx"] = True
            return d
        check = await verify_and_heal(session_factory, row, text)
        d["start_line"], d["end_line"] = check.start_line, check.end_line
        if not check.verified:
            d["_approx"] = True
        return d

    return verified


def _symbol_def_dict(sym) -> dict:
    """Plain-dict view of a WikiSymbol def (decouples answer.py from the ORM)."""
    return {
        "name": sym.name,
        "kind": sym.kind,
        "file_path": sym.file_path,
        "start_line": sym.start_line,
        "end_line": sym.end_line,
        "qualified_name": sym.qualified_name,
        "parent_name": sym.parent_name,
    }


async def _anchor_symbol_hits(
    session,
    repo_id: str,
    question_ids: set[str],
    hits: list[dict],
    repo_root: Path | None = None,
    session_factory: Any = None,
    question: str = "",
    scope: str | None = None,
    flags: FileTestFlags | None = None,
) -> tuple[list[dict], dict[str, Any]]:
    """Inject the defining file of a question-named indexed symbol into hits.

    Fuzzy retrieval can miss a deep-path file even when the named symbol is
    indexed. A question identifier resolving to one indexed def makes its file
    the dominant hit, so the answer grounds in the definition.

    Homonyms (several defs of one name) split three ways:

    * The question narrows it to exactly one def: anchor that def.
    * The question does not qualify the name: the defs go to
      ``homonyms["union"]`` so the caller inlines the union of bodies, which
      fuzzy retrieval would never surface.
    * The question qualifies the name (``Parent.leaf``) but no def matches:
      ``homonyms["qualified_miss"]``, so the caller answers not-found rather
      than from a same-named symbol elsewhere.

    Returns ``(hits, homonyms)``; ``hits`` is re-sorted by score (mutated in
    place). ``homonyms = {"union": {name: [def_dict, ...]}, "qualified_miss":
    [name, ...], "unindexed": [name, ...], "absent": [name, ...], "split":
    {name: [path, ...]}}``: the question names no symbol carries, those of them
    no code writes either, and the names production code defines in more than
    one file.
    """
    homonyms: dict[str, Any] = {"union": {}, "qualified_miss": []}
    if not question_ids:
        return hits, homonyms
    qids_lower = {q.lower() for q in question_ids}
    res = await session.execute(
        select(WikiSymbol).where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.name.in_(list(question_ids)),
        )
    )
    by_name: dict[str, list] = {}
    indexed_names: set[str] = set()
    rows = list(res.scalars().all())
    flags = flags or FileTestFlags()
    homonyms["split"] = _split_definitions(rows, flags)
    homonyms["split_at"] = _split_lines(rows, homonyms["split"])
    for row in rows:
        indexed_names.add(row.name)
        # A pathless row names nothing the reply can point at: drop it from
        # every route below.
        if not row.file_path or row.kind not in _ANCHOR_KINDS:
            continue
        by_name.setdefault(row.name, []).append(row)
    by_name = {name: _without_constructors(cands) for name, cands in by_name.items()}

    _verified_dict = def_verifier(session_factory, repo_root)

    literal: dict[str, list] = {}
    prose = bool(question) and not is_symbol_lookup_question(question, question_ids)
    homonyms["unindexed"] = sorted(question_ids - indexed_names)
    # The stem of a file the question names is that file, not a name written in
    # code: no line need write it, and the lines that do are its importers.
    unwritten = sorted(question_ids - indexed_names - _named_file_stems(question))
    guard: _TopicGuard | None = None
    if repo_root is not None:
        origins = await _stored_origins(session_factory, repo_id, by_name, flags)
        guard = _TopicGuard(repo_root, hits, question, qids_lower, origins, flags)
        # The scans below run one after another; their git greps need not.
        await prefetch_word_scans(repo_root, _scanned_tokens(by_name, unwritten, prose=prose))
        if prose:
            by_name = await _trusted_over_topic(by_name, question_ids, guard)
            literal, homonyms["unindexed_lines"] = await _literal_holders(
                session, repo_id, set(unwritten), guard
            )
        homonyms["absent"] = await _absent_names(unwritten, guard, scope)
        homonyms["not_searched"] = guard.unread()

    chosen = await _choose_anchor_symbols(
        by_name, question_ids, _verified_dict, homonyms, question=question
    )
    if guard is not None and guard.test_named:
        chosen = _production_first(chosen, homonyms["union"], guard)
    if not chosen and not literal:
        return hits, homonyms
    await _anchor_chosen_symbols(hits, chosen, _verified_dict, prose=prose)
    for token, rows in literal.items():
        await _anchor_chosen_symbols(hits, rows, _verified_dict, named_by=token)
    hits.sort(key=lambda h: h.get("score", 0.0), reverse=True)
    return hits, homonyms


def _scanned_tokens(by_name: dict[str, list], unindexed: list[str], *, prose: bool) -> list[str]:
    """The tokens the guard may scan for: a prose question's named defs
    (:func:`_trusted_over_topic`), its code-shaped names no symbol carries
    (:func:`_literal_holders`), and those :func:`_absent_names` checks."""
    plain = [t for t in unindexed if "." not in t]
    literal = sorted((t for t in plain if _looks_like_code_name(t)), key=lambda t: (-len(t), t))
    absent = [t for t in plain if _unmistakably_code(t)]
    named = [*by_name, *literal[:_LITERAL_SCAN_MAX_TOKENS]] if prose else []
    return [*named, *absent[:_LITERAL_SCAN_MAX_TOKENS]]


async def _stored_origins(
    session_factory: Any, repo_id: str, by_name: dict[str, list], flags: FileTestFlags
) -> dict:
    """Stored ``code_origin`` of the candidate defs' files; ``{}`` without an index.

    The guard falls back to :func:`path_origin` for a file this leaves out.
    """
    if session_factory is None:
        return {}
    from repowise.core.evidence.ingest import load_origins

    paths = {row.file_path for cands in by_name.values() for row in cands}
    try:
        async with get_session(session_factory) as session:
            return await load_origins(session, repo_id, paths, test_flags=flags)
    except Exception:  # an origin lookup must never cost the anchoring
        return {}


def _production_first(chosen: list, union: dict[str, list[dict]], guard: _TopicGuard) -> list:
    """*chosen* without the test defs trusted on their own name when the
    question also names a production def, anchored or in a union: beside one,
    the test is an example of it, not the subject."""
    paths = [row.file_path for row in chosen if _def_key(row) not in guard.test_named]
    paths += [d["file_path"] for defs in union.values() for d in defs]
    if not any(guard.origin(p) == "production" for p in paths):
        return chosen
    return [row for row in chosen if _def_key(row) not in guard.test_named]


def _def_key(row) -> tuple[str, str, int]:
    return (row.file_path, row.name, row.start_line)


# A name defined in more files than this is generic (``get``, ``run``): no answer
# could name every definition, so the split check leaves it alone.
_SPLIT_MAX_FILES = 4


def _split_definitions(rows: list, flags: FileTestFlags | None = None) -> dict[str, list[str]]:
    """Names defined in two to ``_SPLIT_MAX_FILES`` production files, with those files.

    Any kind counts: a constant defined twice is as ambiguous as a function.
    Test and doc copies do not, and overloads in one file are one place.
    """
    flags = flags or FileTestFlags()
    files: dict[str, set[str]] = {}
    for row in rows:
        path = row.file_path
        if path and not flags.is_test_material(path, getattr(row, "language", None)):
            files.setdefault(row.name, set()).add(path)
    return {
        name: sorted(paths) for name, paths in files.items() if 1 < len(paths) <= _SPLIT_MAX_FILES
    }


def _split_lines(rows: list, split: dict[str, list[str]]) -> dict[str, dict[str, int]]:
    """Each split name's first indexed line in each of its defining files."""
    at: dict[str, dict[str, int]] = {}
    for row in rows:
        if row.file_path in split.get(row.name, ()) and row.start_line:
            lines = at.setdefault(row.name, {})
            lines[row.file_path] = min(lines.get(row.file_path, row.start_line), row.start_line)
    return at


class _TopicGuard:
    """Whether an identifier the question writes may anchor a def over the topic.

    An exact name alone is not enough on a prose question: ``module_path`` can
    name one def in a provider spec and a field in fifty files, and a test
    fixture shares its name with the local it stands in for. A def is trusted
    when its file is among the top retrieved files, when few production files
    write the identifier (it names one thing), or when its file name or owner
    shares a word with the rest of the question. Off the top files, a def in a
    test file (by ``code_origin``) is trusted only by a question about tests,
    or by its own name (:meth:`_names_a_test_type`).
    """

    def __init__(
        self,
        root: Path,
        hits: list[dict],
        question: str,
        qids_lower: set[str],
        origins: dict[str, str] | None = None,
        flags: FileTestFlags | None = None,
    ):
        self.root = root
        self._origins = origins or {}
        self.flags = flags or FileTestFlags()
        self.topical = {
            h["target_path"] for h in hits[:_ANCHOR_TOPICAL_FILES] if h.get("target_path")
        }
        named = set().union(*(_text_stems(q) for q in qids_lower))
        self.topic_stems = _text_stems(question) - named
        self.about_tests = _is_test_query(question)
        self._scans: dict[str, tuple[list[dict], bool, list[str]]] = {}
        #: ``(file_path, name, start_line)`` of test defs trusted on their own
        #: name alone (:meth:`_names_a_test_type`).
        self.test_named: set[tuple[str, str, int]] = set()

    def origin(self, path: str) -> str:
        """The stored ``code_origin`` of *path*, else :func:`path_origin`."""
        return self._origins.get(path) or path_origin(path, is_test=self.flags.get(path))

    async def _scan(self, token: str) -> tuple[list[dict], bool, list[str]]:
        """Every line writing *token*, scanned at most once per question."""
        if token not in self._scans:
            with scan_flags(self.flags):
                self._scans[token] = await asyncio.to_thread(word_scan, self.root, token)
        return self._scans[token]

    async def lines(self, token: str) -> list[dict]:
        """Production lines writing *token*."""
        rows, _complete, _unread = await self._scan(token)
        with scan_flags(self.flags):
            return production_only(rows)

    def unread(self) -> list[str]:
        """Why files went unread by any scan run so far, each reason once."""
        reasons = (r for _rows, _complete, unread in self._scans.values() for r in unread)
        return list(dict.fromkeys(reasons))

    async def written(self, token: str, scope: str | None = None) -> bool | None:
        """Whether any file (under *scope*, if given) writes *token* as code;
        None when the scan stopped short. See :func:`_writes_as_code`."""
        rows, complete, _unread = await self._scan(token)
        if scope:
            rows = [r for r in rows if in_scope(r["path"], scope)]
        if rows and await asyncio.to_thread(
            _writes_as_code, self.root, rows, token, self.flags
        ):
            return True
        return False if complete else None

    async def trusts(self, token: str, row) -> bool:
        # A plain capitalised word (``Gson``, ``Client``) is also prose, often the
        # project's own name, so its file ranking high proves nothing.
        if row.file_path in self.topical and _folds_case(token):
            return True
        # Before the count: a name only tests write counts zero production files.
        if self.origin(row.file_path) == "test" and not self.about_tests:
            if not await self._names_a_test_type(token):
                return False
            self.test_named.add(_def_key(row))
            return True
        files = len({r["path"] for r in await self.lines(token)})
        if (files or self.about_tests) and files <= _SPECIFIC_TOKEN_MAX_FILES:
            return True
        stem = row.file_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        owner = f"{stem} {row.parent_name or ''} {row.name or ''}"
        return bool(self.topic_stems & _text_stems(owner))

    async def _names_a_test_type(self, token: str) -> bool:
        """A test's own name the question writes, so it means that test's def.

        A test-shaped name (``test_named``, ``DetailViewTest``), or a class name
        of three or more humps (``IncompleteCategoryFormWithFields``) no
        production line writes. A snake or one-hump name stays out: a fixture
        shares those with the production local it stands in for.
        """
        if _TEST_NAME_RE.search(token):
            return True
        if not (token[:1].isupper() and "_" not in token and _looks_like_code_name(token)):
            return False
        # Only a scan that read every file proves production never writes it.
        rows, complete, _unread = await self._scan(token)
        with scan_flags(self.flags):
            return complete and not production_only(rows)


# A name written the way test runners collect tests.
_TEST_NAME_RE = re.compile(r"^(?:test_|Test[A-Z])|[a-z0-9](?:Test|Tests|TestCase)$")


# A source line that is all comment, or opens a docstring. A bare ``*`` is left
# out (``*ptr = x``; block comment bodies are masked), and ``#`` counts only
# where it starts a comment: it is code in ``#define``, ``#[derive]``, ``#field``.
_COMMENT_OR_DOC_START_RE = re.compile(r"""(?://|/\*|[rRbBuUfF]{0,2}(?:\"\"\"|'''))""")
_HASH_COMMENT_SUFFIXES = frozenset({".py", ".pyi", ".rb", ".sh", ".bash", ".pl", ".r", ".ex", ".exs"})
# A quoted string on one line, for test lines (see _writes_as_code). Single
# quotes only where they delimit strings: elsewhere they are chars or lifetimes.
_DOUBLE_QUOTED_RE = re.compile(r""""(?:\\.|[^"\\])*"|`[^`]*`""")
_SINGLE_QUOTED_RE = re.compile(r"""'(?:\\.|[^'\\])*'""")
_SINGLE_QUOTE_STRING_SUFFIXES = _HASH_COMMENT_SUFFIXES | {
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".php"
}


def _writes_as_code(
    root: Path | None, rows: list[dict], token: str, flags: FileTestFlags | None = None
) -> bool:
    """Does any scanned row's file write *token* as code, not in a comment or docstring?

    A test line counts only when the name sits outside its strings: a question
    or fixture text naming the name is not code that has it. Doc and config
    files count as before, and so does a file that cannot be read, since it
    proves nothing. Ceilings: a trailing comment after code still counts, and
    a multi-line non-doc string (SQL in triple quotes) reads as a docstring.
    """
    word = re.compile(rf"(?<![\w$]){re.escape(token)}(?![\w$])")
    paths = dict.fromkeys(r["path"] for r in rows)
    flags = flags or FileTestFlags()
    return any(_file_writes_as_code(root, path, word, flags) for path in paths)


def _file_writes_as_code(
    root: Path | None, path: str, word: re.Pattern, flags: FileTestFlags
) -> bool:
    """:func:`_writes_as_code` for one file, over every line of it: the scan
    cuts a file at a per-file line cap, and a write may sit past the cut."""
    text = None if is_doc_or_config_path(path) else read_repo_file_text(root, path)
    if text is None:
        return True
    lines = text.splitlines()
    masked = _string_masked_lines(tuple(lines), backticks=False).all
    suffix = Path(path).suffix.lower()
    hash_comments = suffix in _HASH_COMMENT_SUFFIXES
    test = flags.is_test_material(path)
    for n, line in enumerate(lines, 1):
        if n in masked or not word.search(line) or _is_comment_line(line.lstrip(), hash_comments):
            continue
        if not test or word.search(_unquoted(line, suffix)):
            return True
    return False


def _is_comment_line(stripped: str, hash_comments: bool) -> bool:
    if _COMMENT_OR_DOC_START_RE.match(stripped):
        return True
    return hash_comments and stripped.startswith("#")


def _unquoted(line: str, suffix: str) -> str:
    """*line* with its one-line strings blanked."""
    line = _DOUBLE_QUOTED_RE.sub(" ", line)
    if suffix in _SINGLE_QUOTE_STRING_SUFFIXES:
        line = _SINGLE_QUOTED_RE.sub(" ", line)
    return line


async def _absent_names(
    unindexed: list[str], guard: _TopicGuard, scope: str | None = None
) -> list[str]:
    """The unindexed names :func:`_names_nothing_in_code` holds absent.

    Best effort: a failed scan proves nothing, and must not cost the anchoring.
    """
    try:
        candidates = [t for t in unindexed if "." not in t and _unmistakably_code(t)]
        return [
            t
            for t in candidates[:_LITERAL_SCAN_MAX_TOKENS]
            if await _names_nothing_in_code(t, guard, scope)
        ]
    except Exception:
        return []


async def _names_nothing_in_code(token: str, guard: _TopicGuard, scope: str | None = None) -> bool:
    """An unindexed, code-shaped name that no file writes, by a scan that read them all.

    Mixed case, an underscore or a digit (``FileTree``, ``retry_policy``); an
    all-caps acronym (``SSG``) is prose often enough to be left alone. With a
    *scope*, only files under it count: the question asks about that code.
    """
    if "." in token or not _unmistakably_code(token):
        return False
    return await guard.written(token, scope) is False


def names_no_file_mentions(root: Path | None, names: Collection[str]) -> tuple[str, ...]:
    """Those of *names* that no file of the repository holds and no path carries.

    :func:`_names_nothing_in_code` lets a comment or a file outside the scope
    pass, which is enough to lower a grade but not to tell the reader the name
    is missing. Any case, a singular and ``retry-policy`` for ``RetryPolicies``
    count as holding it. Nothing is missing when git cannot say.
    """
    if root is None or not names:
        return ()
    paths = "\n".join(_listed_files(root))
    return tuple(
        n
        for n in names
        if n.isascii()
        and not re.search(spelled := _any_spelling(n), paths, re.IGNORECASE)
        and _git_paths(root, [*_MENTIONS_ARGS, spelled], _GIT_GREP_SECONDS, (0, 1)) == []
    )


_MENTIONS_ARGS = ("grep", "-l", "-z", "-i", "-I", "-E", "--no-color", "--untracked", "-e")


def _any_spelling(name: str) -> str:
    """A pattern, for git and Python alike, for *name* up to its plural ending."""
    # Before the split, where the plural of an acronym (``userIDs``) is still whole.
    singular = re.sub(r"(?<=\w{2})(?:ices|ves|ies|es|s)$", "", name, flags=re.IGNORECASE)
    spelled = "[-_ ]?".join(re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", singular))
    # ``RowIndices`` of ``RowIndex``, ``Matrices`` of ``Matrix``, ``Services`` of ``Service``.
    return f"{spelled}(ic|ex|ix)" if name.lower() == f"{singular}ices".lower() else spelled


async def _trusted_over_topic(
    by_name: dict[str, list], question_ids: set[str], guard: _TopicGuard
) -> dict[str, list]:
    """*by_name* without the defs an exact name may not anchor (see :class:`_TopicGuard`).

    A def whose parent the question names is the one it means, so it stays, and
    so does a name the question writes as the owner of a member (``Client.get``).
    """
    kept: dict[str, list] = {}
    for name, cands in by_name.items():
        # Only a sole definition: with several, the owner alone does not say which.
        owner = len(cands) == 1 and any(q.startswith(f"{name}.") for q in question_ids)
        trusted = [
            c
            for c in cands
            if owner or _question_names_parent(c, question_ids) or await guard.trusts(name, c)
        ]
        if guard.test_named and any(guard.origin(c.file_path) == "production" for c in trusted):
            # A production def of the name leads; a test of the same name is
            # never promoted over it.
            trusted = [c for c in trusted if _def_key(c) not in guard.test_named]
        if trusted:
            kept[name] = trusted
    return kept


async def _literal_holders(
    session, repo_id: str, tokens: set[str], guard: _TopicGuard
) -> tuple[dict[str, list], list[dict]]:
    """The functions holding an identifier the index does not define, by
    identifier, and its lines in files the index holds no symbol for.

    A string literal or a key (``"retry_after"``) lives in a function body, so
    no page and no symbol name carries it. A holder must pass the same guard
    as a named def; holders in top retrieved files rank first, then by how
    many of the lines they hold, at most ``_INLINE_BODY_MAX_SYMBOLS`` overall.
    """
    # Code-shaped only: ``Authorization`` or ``JVMs`` is a word prose writes too.
    plain = sorted(
        (t for t in tokens if "." not in t and _looks_like_code_name(t)),
        key=lambda t: (-len(t), t),
    )
    lines = {t: rows for t in plain[:_LITERAL_SCAN_MAX_TOKENS] if (rows := await guard.lines(t))}
    if not lines:
        return {}, []
    res = await session.execute(
        select(WikiSymbol).where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.file_path.in_({r["path"] for rows in lines.values() for r in rows}),
            WikiSymbol.kind.in_(("function", "method")),
        )
    )
    defs = [d for d in res.scalars().all() if d.start_line and d.end_line]
    found: list[tuple[tuple, str, Any]] = []
    for token, rows in lines.items():
        for d, n in _innermost_holders(defs, rows).items():
            if await guard.trusts(token, d):
                key = (d.file_path not in guard.topical, -n, d.file_path, d.start_line)
                found.append((key, token, d))
    found.sort(key=lambda t: t[0])
    out: dict[str, list] = {}
    for _key, token, d in found[:_INLINE_BODY_MAX_SYMBOLS]:
        out.setdefault(token, []).append(d)
    return out, await _unindexed_file_lines(session, repo_id, lines, {d.file_path for d in defs})


async def _unindexed_file_lines(
    session, repo_id: str, lines: dict[str, list[dict]], held: set[str]
) -> list[dict]:
    """*lines* in files the index holds no symbol for, at most ``_UNINDEXED_LINES_MAX``.

    A file ingestion left out (over the parse size cap, say) has no holder to
    anchor, so its line is the only pointer to it. Only for a name few
    production files write, the bar a holder's guard sets.
    """
    rows = [
        r
        for token_rows in lines.values()
        if len({r["path"] for r in token_rows}) <= _SPECIFIC_TOKEN_MAX_FILES
        for r in token_rows
        if r["path"] not in held
    ]
    if not rows:
        return []
    res = await session.execute(
        select(WikiSymbol.file_path)
        .where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.file_path.in_({r["path"] for r in rows}),
        )
        .distinct()
    )
    indexed = set(res.scalars().all())
    return [
        {"path": r["path"], "line": r["line"], "text": r["text"]}
        for r in rows
        if r["path"] not in indexed
    ][:_UNINDEXED_LINES_MAX]


def _innermost_holders(defs: list, rows: list[dict]) -> Counter:
    """How many of *rows* each def holds, counting a line for its innermost def only."""
    # Comment lines count on purpose: httpx writes NO_PROXY only in its holder's comments.
    held: Counter = Counter()
    for r in rows:
        holder = symbol_at((d for d in defs if d.file_path == r["path"]), r["line"])
        if holder is not None:
            held[holder] += 1
    return held


def _without_constructors(cands: list) -> list:
    """*cands* without the constructors of a class that is itself among them.

    A constructor shares its class's name, so a question writing ``Gson`` would
    otherwise get the class's overloaded constructors as homonyms of each other,
    each one "named by its parent". The name means the class.
    """
    classes = {(c.file_path, c.name) for c in cands if c.kind in ("class", "interface")}
    return [
        c
        for c in cands
        if not (
            (c.file_path, c.name) in classes
            and (c.parent_name or "").rsplit(".", 1)[-1] == c.name
        )
    ]


def _question_names_parent(cand, question_ids: set[str]) -> bool:
    """Whether the question names this def's parent, or a qualifier of it.

    A qualifier must be written as code: a plain word (``Java``) also spells a
    directory of the qualified name.
    """
    if (cand.parent_name or "").lower() in {q.lower() for q in question_ids}:
        return True
    qualified = (cand.qualified_name or "").lower()
    name = (cand.name or "").lower()
    code = {q.lower() for q in question_ids if "." in q or _folds_case(q)}
    return any(q in qualified for q in code if len(q) >= 4 and q != name)


def _defs_in_named_files(name: str, cands: list, question: str) -> list:
    """*cands* in the files whose path a question word names, when that leaves some out.

    "``serveStatic`` in the bun adapter" means the definitions under ``bun/``.
    """
    files = sorted({c.file_path for c in cands})
    picked = set(paths_the_question_names(name, files, question, best_only=True))
    return [c for c in cands if c.file_path in picked] if len(picked) < len(files) else []


async def _choose_anchor_symbols(
    by_name: dict[str, list],
    question_ids: set[str],
    verified_dict: Callable[[Any], Awaitable[dict]],
    homonyms: dict[str, Any],
    question: str = "",
) -> list:
    """The one def per question-named symbol to anchor on.

    Names with several defs that cannot be narrowed to one are recorded in
    *homonyms* instead, as a union or a qualified miss.
    """
    # Qualifiers the question used (dotted forms like ``decisionextractor.extract_all``).
    qualifiers = {q.lower() for q in question_ids if "." in q}
    chosen: list = []
    for name, cands in by_name.items():
        if len(cands) == 1:
            chosen.append(cands[0])
            continue
        # Disambiguate a homonym when the question names its parent or the
        # parent appears in the qualified name.
        leaf = (name or "").lower()
        targeted = any(q.rsplit(".", 1)[-1] == leaf and q != leaf for q in qualifiers)
        narrowed = [c for c in cands if _question_names_parent(c, question_ids)]
        if not narrowed and not targeted:
            # Or when a question word names the directory or file of some.
            narrowed = _defs_in_named_files(name, cands, question)
        if len(narrowed) == 1:
            chosen.append(narrowed[0])
            continue
        # Can't narrow to exactly one. Decide union vs qualified-miss.
        if narrowed:
            # Qualifier matched >1 def: union of the narrowed set (still all
            # genuine candidates for the qualified name).
            homonyms["union"][name] = [await verified_dict(c) for c in narrowed]
        elif targeted:
            # Qualifier present but matched nothing: do not guess.
            homonyms["qualified_miss"].append(name)
        else:
            # Bare homonym, no qualifier: union of every def.
            homonyms["union"][name] = [await verified_dict(c) for c in cands]
    return chosen


async def _anchor_chosen_symbols(
    hits: list[dict],
    chosen: list,
    verified_dict: Callable[[Any], Awaitable[dict]],
    named_by: str | None = None,
    prose: bool = False,
) -> None:
    """Boost (or insert) each chosen def's file and stash the def on it.

    ``named_by`` is the identifier the question wrote when the def holds it
    rather than being named by it. On a ``prose`` question a class the inline
    cap would cut is not stashed: its head answers no "how does X do Y", and
    its file still leads.
    """
    by_path = {h.get("target_path"): h for h in hits}
    top_score = max((h.get("score", 0.0) for h in hits), default=0.0)
    # Above the current top: an exact symbol match is stronger than prose.
    anchor_score = max(top_score + 2.0, _HIGH_CONFIDENCE_SCORE_FLOOR + 1.0)
    for sym in chosen:
        fp = sym.file_path
        if not fp:
            # A pathless anchor would take rank 1 as an empty row.
            continue
        target = _boost_or_insert_file_hit(hits, by_path, fp, anchor_score)
        target["_symbol_anchored"] = True
        # Stash the named symbol so symbol_bodies serves it even when the
        # hydration cap would drop it. Verified bounds only; an approximate
        # symbol still boosts its file.
        vd = await verified_dict(sym)
        if vd.get("_approx"):
            continue
        # The cap's own test: ``_read_symbol_source`` cuts past start + max_lines.
        if (
            prose
            and sym.kind in ("class", "interface")
            and vd["end_line"] > vd["start_line"] + _INLINE_BODY_MAX_LINES
        ):
            continue
        target.setdefault("_anchor_symbols", []).append(
            {
                "name": sym.name,
                "kind": sym.kind,
                "parent_name": sym.parent_name,
                "start_line": vd["start_line"],
                "end_line": vd["end_line"],
                **({"_named_by": named_by} if named_by else {}),
            }
        )


def lead_with_files(hits: list[dict], paths: list[str]) -> list[dict]:
    """``hits`` led by ``paths`` in their order, each scored above every other
    hit; a path no hit carries is inserted as its file page."""
    by_path = {h.get("target_path"): h for h in hits}
    top = max((h.get("score", 0.0) for h in hits), default=0.0)
    base = max(top + 2.0, _HIGH_CONFIDENCE_SCORE_FLOOR + 1.0)
    led = [
        _boost_or_insert_file_hit(hits, by_path, path, base + len(paths) - i)
        for i, path in enumerate(paths)
    ]
    led_ids = {id(h) for h in led}
    return led + [h for h in hits if id(h) not in led_ids]


# "outside foo.py", "other than src/legacy/": a file or directory the question
# rules out. Only a name with an extension or a slash counts, so prose such as
# "outside the loop" rules out nothing.
_RULED_OUT_RE = re.compile(
    r"\b(?:outside(?:\s+of)?|other\s+than|except(?:\s+(?:for|in))?|excluding|besides|"
    r"apart\s+from)\s+(?:the\s+)?[`'\"]?((?:[\w.-]+/)*[\w-]+\.\w+(?!\.?\w)|(?:[\w.-]+/)+)",
    re.IGNORECASE,
)


def drop_ruled_out_files(hits: list[dict], question: str) -> list[dict]:
    """``hits`` without the files the question explicitly rules out.

    "Which code parses X outside foo.py" asks for everything but foo.py, which
    is also the file its words match best.
    """
    ruled = [
        m.lower().removeprefix("./") for m in _RULED_OUT_RE.findall(question.replace("\\", "/"))
    ]
    if not ruled:
        return hits

    # Matched as a path suffix, so "pkg/utils.py" rules out only that file. A bare
    # "utils.py" rules out every utils.py: the question gives nothing to tell
    # them apart (ceiling; a ranked pick would need the question's other words).
    def out(path: str) -> bool:
        p = "/" + path.split("::", 1)[0].lower()
        return any(p.endswith("/" + r) if not r.endswith("/") else "/" + r in p for r in ruled)

    return [h for h in hits if not out(h.get("target_path") or "")]


# A file defining a named identifier is a milder signal than a trace frame: it
# joins just below the top three, and stays put when it already ranks there.
_NAMED_FILE_SLOT = 3
# Hits synthesis reads: a file below them reached no answer.
_SERVED_HITS = 5


def place_named_files(
    hits: list[dict],
    paths: list[str],
    found: dict[str, dict] | None = None,
    *,
    slot: int = _NAMED_FILE_SLOT,
) -> list[dict]:
    """``hits`` with each of ``paths`` outside the top three moved (or, when no
    hit carries it, inserted as its ``found`` hit or else its file page) to just
    below them, in order, scored level with the hit above."""
    out = list(hits)
    for path in paths:
        idx = next((i for i, h in enumerate(out) if h.get("target_path") == path), None)
        if idx is not None and idx < slot:
            continue
        hit = out.pop(idx) if idx is not None else _new_hit(path, found)
        pos = min(slot, len(out))
        if pos:
            hit["score"] = out[pos - 1].get("score", 0.0)
        out.insert(pos, hit)
        slot = pos + 1
    return out


def place_caller_files(
    hits: list[dict], paths: list[str], asked: Collection[str] = ()
) -> list[dict]:
    """:func:`place_named_files` for files the caller's own names pin down.

    They go below the files the question itself named (*asked*) or a clause of it
    found, never ahead of them. A file ranked by one of its symbols moves as that
    row. A row placed among the served five carries the five it changed
    (``_question_hits``), so confidence is still read from what the question
    alone retrieved (``question_hits``). A question that found nothing stays so.
    """
    if not hits:
        return hits
    kept = [
        i for i, h in enumerate(hits[:_SERVED_HITS]) if h.get("_clause") or _row_file(h) in asked
    ]
    slot = max(_NAMED_FILE_SLOT, *(i + 1 for i in kept)) if kept else _NAMED_FILE_SLOT
    row_of: dict[str, str] = {}
    for h in hits:
        row_of.setdefault(_row_file(h), h.get("target_path") or "")
    # Copied where a row may move: placing rescores it, and the original stays
    # as the question ranked it.
    rows = hits[:slot] + [dict(h) if _row_file(h) in paths else h for h in hits[slot:]]
    out = place_named_files(rows, [row_of.get(p, p) for p in paths], slot=slot)
    before = hits[:_SERVED_HITS]
    for h in out[:_SERVED_HITS]:
        if not any(h is b for b in before):
            h["_question_hits"] = before
    return out


def _row_file(hit: dict) -> str:
    return (hit.get("target_path") or "").split("::", 1)[0]


def _new_hit(path: str, found: dict[str, dict] | None) -> dict:
    return (found or {}).get(path) or _file_page_hit(path, 0.0)


def _file_page_hit(path: str, score: float) -> dict:
    return {
        "page_id": f"file_page:{path}",
        "target_path": path,
        "title": path,
        "summary": "",
        "snippet": "",
        "page_type": "file_page",
        "score": score,
    }


def _boost_or_insert_file_hit(
    hits: list[dict], by_path: dict, path: str, score: float
) -> dict:
    """The hit for *path* raised to at least *score*, or a new one at the front.

    Shared by the symbol and concept anchors, which differ only in the flags
    they set on the returned hit.
    """
    target = by_path.get(path)
    if target is None:
        target = _file_page_hit(path, score)
        hits.insert(0, target)
        by_path[path] = target
    else:
        target["score"] = max(target.get("score", 0.0), score)
    return target


def attach_truncation_contract(
    entry: dict, *, indexed_end: int, end_served: int, repo_root: Path | None
) -> None:
    """Mark an inlined body that was cut, and name what the cut withheld.

    Every site that inlines a body owes the same keys when the indexed body
    outruns what was served: ``truncated``, a ``continuation`` range, and the
    ``withheld_symbols`` in it, so the consumer knows what it is missing. One
    function, because the confidence cascade reads these keys and two copies
    would drift.

    A falsy ``indexed_end`` means the index recorded no end, which is never a
    cut. ``indexed_end`` is trusted to lie within the live file:
    ``check_symbol_bounds`` owns that clamp.
    """
    if indexed_end and indexed_end > end_served:
        entry["truncated"] = True
        entry["continuation"] = f"{entry['path']}:{end_served + 1}-{indexed_end}"
        withheld = withheld_definitions(repo_root, entry["continuation"])
        if withheld:
            entry["withheld_symbols"] = withheld


def build_homonym_union_bodies(
    repo_root: Path | None,
    union_groups: dict[str, list[dict]],
    char_budget: int = _HOMONYM_UNION_CHAR_BUDGET,
) -> tuple[list[dict], list[dict]]:
    """Inline the UNION of a homonym's defining bodies, char-budgeted.

    ``union_groups`` maps a symbol name to the list of its indexed defs (from
    ``_anchor_symbol_hits``). Returns ``(symbol_bodies, more_definitions)``:

    * ``symbol_bodies``: Read-parity entries (same shape as get_answer's
      existing ``symbol_bodies``: ``path`` / ``name`` / ``lines`` / ``source``,
      plus ``truncated`` / ``continuation`` when the body was line-capped)
      rendered greedily until ``char_budget`` is exhausted. The first def always
      renders even if it alone exceeds the budget (a homonym with one huge def
      must still answer).
    * ``more_definitions``: the defs that did not fit, each ``{file, name,
      line, symbol_id, hint}``, the hint naming the ``path:start-end`` to read
      (a get_symbol call when the stored bounds are unverified).

    Defs are ordered by (name, file_path) so output is deterministic across runs.
    """
    symbol_bodies: list[dict] = []
    more: list[dict] = []
    spent = 0
    defs: list[dict] = []
    for name in sorted(union_groups):
        for d in sorted(union_groups[name], key=lambda x: (x.get("file_path") or "")):
            defs.append(d)

    for d in defs:
        path = d.get("file_path")
        name = d.get("name")
        start = d.get("start_line") or 0
        end = d.get("end_line") or 0
        symbol_id = f"{path}::{name}"
        # Unverified bounds: a get_symbol pointer instead of a slice at
        # unreliable lines under a high-confidence envelope.
        body = (
            None
            if d.get("_approx")
            else _read_symbol_source(
                repo_root, path, start, end, max_lines=_HOMONYM_UNION_BODY_MAX_LINES
            )
        )
        # Budget: always render the first, then only while under budget.
        if body and (not symbol_bodies or spent + len(body) <= char_budget):
            served = body.count("\n") + 1
            end_served = start + served - 1
            entry: dict = {
                "path": path,
                "name": name,
                "lines": [start, end_served],
                "source": body,
            }
            attach_truncation_contract(
                entry, indexed_end=end, end_served=end_served, repo_root=repo_root
            )
            symbol_bodies.append(entry)
            spent += len(body)
        else:
            more.append(
                {
                    "file": path,
                    "name": name,
                    "line": start,
                    "symbol_id": symbol_id,
                    "hint": (
                        f"read {path}:{start}-{end}"
                        if start and end and not d.get("_approx")
                        else f"call get_symbol id='{symbol_id}' for this definition"
                    ),
                }
            )
    return symbol_bodies, more


async def _concept_anchor_hits(
    repo_root: Path | None,
    question: str,
    hits: list[dict],
) -> list[dict]:
    """Anchor the file whose rationale COMMENT explains a number-bearing question.

    For a question that pins a literal number to a described behaviour (a cap,
    a limit) but names no symbol. Greps comments carrying the number, scores
    them with the rationale miner, and injects the winning file so its comment
    reaches ``code_rationale``.

    Fires only on number-bearing questions (number-free grep is too noisy) and
    only when retrieval missed the winner; otherwise the confidence machinery
    decides. The mined rationale is stashed on the hit to avoid a second grep.

    Returns ``hits`` re-sorted by score (mutated in place). Best-effort: any
    failure leaves ``hits`` untouched.
    """
    import asyncio

    from repowise.server.mcp_server._code_rationale import (
        _salient_numbers,
        grep_comment_candidates,
        mine_rationale,
    )

    if repo_root is None or not question:
        return hits
    # Precision gate: only number-bearing questions.
    if not _salient_numbers(question):
        return hits

    # Blocking grep and file reads: keep them off the server's event loop.
    def _grep_and_mine() -> dict | None:
        candidates = grep_comment_candidates(repo_root, question)
        if not candidates:
            return None
        mined = mine_rationale(repo_root, candidates, question)
        return mined[0] if mined else None

    winner = await asyncio.to_thread(_grep_and_mine)
    if not winner:
        return hits
    winner_path = winner.get("path")
    if not winner_path:
        return hits
    # Retrieval-miss gate: if the winner already leads, leave it to the
    # confidence machinery.
    if hits and hits[0].get("target_path") == winner_path:
        return hits

    near_line = (winner.get("lines") or [0])[0]
    by_path = {h.get("target_path"): h for h in hits}
    top_score = max((h.get("score", 0.0) for h in hits), default=0.0)
    # Above the current top, so synthesis runs instead of gating low.
    anchor_score = max(top_score + 1.5, _HIGH_CONFIDENCE_SCORE_FLOOR + 0.5)
    target = _boost_or_insert_file_hit(hits, by_path, winner_path, anchor_score)
    target["_concept_anchored"] = True
    target["_concept_near_line"] = near_line
    # Served verbatim as ``code_rationale`` on any exit path.
    target["_concept_rationale"] = winner
    hits.sort(key=lambda h: h.get("score", 0.0), reverse=True)
    return hits
