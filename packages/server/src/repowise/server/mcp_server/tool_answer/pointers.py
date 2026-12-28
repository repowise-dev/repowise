"""Locate pointers on a get_answer reply, so placing a cited detail needs no Read.

Quoted code in the answer gets the line range it came from; functions the
answer names without serving their bodies get the range that reads them
(``next_actions``: ``read path:start-end (name)``, checked against the live
file; a helper that cannot be located there keeps a get_symbol call, and on an
answer with a flow path the entry comes first); and code names the reply
writes without a line get where they are defined (``anchors``), so placing
one needs no Grep. A helper already in ``anchors`` is not repeated in
``next_actions``. Agents read a range they are handed with their own file
tools. Applied at projection time, so cached replies get them too.
Best-effort: a failure leaves the reply as it was.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

from sqlalchemy import select

from repowise.core.code_origin import path_origin
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.server._test_flags import FileTestFlags, file_test_flags

_log = logging.getLogger("repowise.mcp.answer.pointers")

#: A fenced code block, fences on their own lines; group 1 is its body (None when empty).
_FENCE_RE = re.compile(r"^[ \t]*```[^\n`]*\n(?:(.*?)\n)?[ \t]*```[ \t]*$", re.S | re.M)
#: The citation right after a block: ``(src/x.ts)`` or ``(`src/x.ts`, ...)``.
_CITE_RE = re.compile(r"\s*\(\s*`?(?P<path>[\w./-]+\.\w{1,8})(?=[`),;\s])")
#: A backticked code name: ``fetch()``, ``Client.send``, ``Hono::#handleError``,
#: ``budget(...)``. Group 2 is set when it is written as a call.
_NAME_RE = re.compile(r"`([A-Za-z_$#][\w$#]*(?:(?:\.|::)[A-Za-z_$#][\w$#]*)*)(\([^`)]*\))?`")
#: A plain lowercase word (``scheme``, ``compose``) reads as a field or value
#: unless written as a call or qualified.
_PLAIN_WORD = re.compile(r"[a-z]+")
#: Lines an answer writes in place of code it left out.
_ELISION = frozenset({"...", "…", "// ...", "# ..."})
#: Source lines a quoted block may skip between two of its lines.
_MAX_GAP = 12
#: A block shorter than this (``}``, ``return x``) could stand anywhere.
_MIN_BLOCK_CHARS = 16
#: How far after a block a citation in another form (``see src/x.ts``) is looked for.
_CITE_WINDOW = 120
_MAX_HELPER_CALLS = 3
_CALLABLE_KINDS = ("function", "method")
#: Kinds a name is anchored to anywhere in the repo. A constant or variable is
#: anchored only in a file the reply rests on: a lone ``symbol_bodies = ...``
#: elsewhere is rarely what a reply naming a response field means.
_DEFINITION_KINDS = frozenset(
    ("function", "method", "class", "interface", "type_alias", "struct", "enum", "trait")
)
#: Anchors per reply: the first names written, so the field stays a short list.
_MAX_ANCHORS = 12
#: Names whose definitions are fetched in one query; past it, the tail is dropped.
_MAX_ANCHOR_NAMES = 40
#: The symbol columns pointers read; the docstring and signature stay in the database.
_ROW_COLUMNS = (
    "file_path",
    "name",
    "parent_name",
    "kind",
    "start_line",
    "end_line",
    "symbol_id",
    "language",
)
#: A ``path:line`` written right after a name: it is already placed.
_PLACED_RE = re.compile(r"\s*[(\[]?\s*`?[\w./-]+:\d+")

Reader = Callable[[str], "list[str] | None"]
#: A row's live ``(start, end)`` lines, or None when they cannot be confirmed.
Locator = Callable[[Any], "tuple[int, int] | None"]


def _block_span(code: str | None, source: list[str]) -> tuple[int, int] | None:
    """The 1-based ``(first, last)`` source lines a quoted block reproduces, in order.

    None unless the block is long enough to be specific and appears exactly once.
    """
    want = [s for ln in (code or "").splitlines() if (s := ln.strip()) and s not in _ELISION]
    if sum(map(len, want)) < _MIN_BLOCK_CHARS:
        return None
    spans = [
        (start + 1, end + 1)
        for start, line in enumerate(source)
        if line.strip() == want[0] and (end := _follows(want[1:], source, start)) is not None
    ]
    return spans[0] if len(spans) == 1 else None


def _follows(rest: list[str], source: list[str], at: int) -> int | None:
    """Index of the last of *rest* matched in order after *at*, each within the gap."""
    for target in rest:
        stop = min(len(source), at + 2 + _MAX_GAP)
        at = next((i for i in range(at + 1, stop) if source[i].strip() == target), -1)
        if at < 0:
            return None
    return at


def anchor_code_blocks(answer: str, citations: list[str], read: Reader) -> str:
    """*answer* with each quoted block's file citation carrying ``:first-last``.

    A block followed by a ``(path)`` citation is located in that file. An
    uncited block gets a citation only when exactly one cited file holds it.
    """
    out: list[str] = []
    pos = 0
    for m in _FENCE_RE.finditer(answer):
        out.append(answer[pos : m.end()])
        pos = m.end()
        if cite := _CITE_RE.match(answer, pos):
            lines = read(cite["path"]) if cite["path"] in citations else None
            if lines and (span := _block_span(m[1], lines)):
                out.append(f"{answer[pos : cite.end('path')]}:{span[0]}-{span[1]}")
                pos = cite.end("path")
            continue
        if any(p in answer[pos : pos + _CITE_WINDOW] for p in citations):
            continue  # cited in a form the pattern does not read; leave it
        found = [(p, s) for p in citations if (ls := read(p)) and (s := _block_span(m[1], ls))]
        if len(found) == 1:
            path, (first, last) = found[0]
            out.append(f"\n({path}:{first}-{last})")
    out.append(answer[pos:])
    return "".join(out)


def _named(answer: str) -> list[tuple[str | None, str]]:
    """``(qualifier, name)`` per backticked code name in the prose, in first-mention order."""
    seen: dict[tuple[str | None, str], None] = {}
    for token, call in _NAME_RE.findall(_FENCE_RE.sub("", answer)):
        parts = re.split(r"\.|::", token)
        if len(parts) == 1 and not call and _PLAIN_WORD.fullmatch(token):
            continue
        seen.setdefault((parts[-2] if len(parts) > 1 else None, parts[-1]), None)
    return list(seen)


Named = tuple[str | None, str, str, bool]


def _unplaced(text: str) -> list[Named]:
    """``(qualifier, name, written, called)`` per code name in *text* not already placed.

    Placed: followed by a ``path:line``. ``called`` is set when it is written as a call.
    """
    prose = _FENCE_RE.sub("", text)
    out: dict[tuple[str | None, str], tuple[str, bool]] = {}
    placed: set[tuple[str | None, str]] = set()
    for m in _NAME_RE.finditer(prose):
        token, call = m[1], m[2]
        parts = re.split(r"\.|::", token)
        if len(parts) == 1 and not call and _PLAIN_WORD.fullmatch(token):
            continue
        key = (parts[-2] if len(parts) > 1 else None, parts[-1])
        if _PLACED_RE.match(prose, m.end()):
            placed.add(key)
        out.setdefault(key, (token, bool(call)))
    return [(q, n, w, c) for (q, n), (w, c) in out.items() if (q, n) not in placed]


def _of(row: Any, qualifier: str | None, files: set[str]) -> bool:
    """Whether *row* is the definition ``qualifier.name`` means: its class, or a cited module.

    The module reading (``gate.apply`` -> ``gate.py``) holds only for a file the
    reply rests on: elsewhere ``payload.get`` is a variable's method, not
    whatever ``get`` some ``payload.py`` defines.
    """
    if qualifier is None or row.parent_name == qualifier:
        return True
    stem = row.file_path.rsplit("/", 1)[-1].split(".", 1)[0]
    return stem == qualifier and not row.parent_name and row.file_path in files


def _in_module(row: Any, written: str) -> bool:
    """Whether the module a fully qualified name writes (``one.Client.send``) holds *row*."""
    outer = re.split(r"\.|::", written)[:-2]
    if not outer:
        return True
    return outer[-1] in re.split(r"[/.]", row.file_path)


def _whole_word_at(lines: list[str], name: str, start: int) -> bool:
    """Whether *name* is written whole at or just past *start* (past decorators).

    The shared bounds gate matches a substring, so ``load_config_v2`` on the
    stored line would pass for ``load_config``; an anchor wants the name itself.
    """
    pattern = re.compile(rf"(?<![\w$#]){re.escape(name)}(?![\w$#])")
    return any(pattern.search(text) for text in lines[max(start - 1, 0) : start + 20])


def _verified_span(row: Any, read: Reader, parses: dict) -> tuple[int, int] | None:
    """*row*'s ``(start, end)`` checked against the live file, or None when it cannot be.

    *parses* memoises one re-parse per file across the names of one reply.
    """
    from repowise.server.mcp_server._verify import check_symbol_bounds, parse_live_symbols

    lines = read(row.file_path)
    if not lines:
        return None
    text = "\n".join(lines)

    def parsed() -> list | None:
        if row.file_path not in parses:
            parses[row.file_path] = parse_live_symbols(row, text)
        return parses[row.file_path]

    check = check_symbol_bounds(row, text, parsed)
    if not check.verified or not _whole_word_at(lines, row.name, check.start_line):
        return None
    return check.start_line, check.end_line


def _listed_lines(payload: dict[str, Any]):
    """``(name, line)`` of each symbol a guess or evidence row lists."""
    for key, field, line_key in (
        ("best_guesses", "functions", "line"),
        ("retrieval", "key_symbols", "start_line"),
    ):
        rows = [r for r in payload.get(key) or [] if isinstance(r, dict)]
        for sym in (sym for row in rows for sym in row.get(field) or []):
            if isinstance(sym, dict):
                yield sym.get("name"), sym.get(line_key)


def _located(payload: dict[str, Any]) -> set[str]:
    """Names the reply already gives a line for: listed symbols and served bodies."""
    names = {str(name) for name, line in _listed_lines(payload) if isinstance(line, int)}
    bodies = payload.get("symbol_bodies") or []
    return names | {str(b.get("name")) for b in bodies if isinstance(b, dict)}


def _reply_texts(payload: dict[str, Any]) -> list[str]:
    """The prose a reply writes code names in: answer, mined comments, guess reasons.

    A generated "Defines ..." reason is left out where the guess lists definitions
    with lines: those were chosen for the question, the reason's names were not.
    """
    texts = [payload.get("answer")]
    texts += [r.get("comment") for r in payload.get("code_rationale") or [] if isinstance(r, dict)]
    texts += [
        r.get("why_relevant")
        for r in payload.get("best_guesses") or []
        if isinstance(r, dict)
        and not (r.get("functions") and str(r.get("why_relevant")).startswith("Defines `"))
    ]
    return [t for t in texts if isinstance(t, str) and "`" in t]


def _reply_files(payload: dict[str, Any]) -> set[str]:
    """Every file the reply cites, guesses, quotes or serves a body from."""
    files = set(_answer_files(payload))
    for key in ("best_guesses", "code_rationale", "symbol_bodies", "retrieval"):
        for row in payload.get(key) or []:
            if isinstance(row, dict) and isinstance(p := row.get("file") or row.get("path"), str):
                files.add(p.split("::", 1)[0])
    return files


def _definition(
    rows: list, named: Named, files: set[str], flags: FileTestFlags
) -> Any | None:
    """The one definition *named* means among *rows*, or None when it is not settled."""
    qualifier, name, written, called = named
    defs = [r for r in rows if _of(r, qualifier, files) and _in_module(r, written)]
    local = [r for r in defs if r.file_path in files]
    if local:
        return local[0] if len(local) == 1 else None
    if not (qualifier or called or name != name.lower()):
        return None
    # Outside the reply's files, production code only: a test helper or
    # fixture sharing a tool's name (``get_context``) is not what a reply means.
    code = [
        r
        for r in defs
        if r.kind in _DEFINITION_KINDS
        and path_origin(r.file_path, is_test=flags.get(r.file_path)) == "production"
    ]
    return code[0] if len(code) == 1 else None


def anchor_names(
    named: list[Named],
    rows: list,
    files: set[str],
    located: set[str],
    read: Reader,
    locate: Locator | None = None,
    flags: FileTestFlags | None = None,
) -> dict[str, str]:
    """``{written name: "path:start-end"}`` for each name with exactly one definition.

    One definition in the files the reply rests on wins; otherwise the name
    must be written as code beyond doubt (qualified, a call, or with a capital,
    as a class is) and have exactly one production definition of a code kind
    in the repo: a bare ``symbol_bodies`` is far more often a field the reply
    names than the one function of that name elsewhere. A name the
    reply already places, or whose line the live file does not confirm, is
    left out: a wrong line costs a Read, a missing one costs a Grep.

    *locate* places a picked row; by default its line is confirmed in the live
    file through *read*. A caller without a checkout passes its own (such as
    the stored bounds, :func:`_indexed_span`). *rows* carry ``name``,
    ``parent_name``, ``file_path``, ``start_line``, ``end_line`` and ``kind``.
    *flags* are their files' stored test flags; without them the path decides.
    """
    flags = flags or FileTestFlags()
    by_name: dict[str, list] = {}
    for row in rows:
        by_name.setdefault(row.name, []).append(row)
    anchors: dict[str, str] = {}
    tried = 0
    parses: dict = {}
    for qualifier, name, written, called in named:
        # Attempts, not successes, are capped: each may re-parse a file.
        if name in located or tried >= _MAX_ANCHORS:
            continue
        pick = _definition(by_name.get(name, []), (qualifier, name, written, called), files, flags)
        if pick is None:
            continue
        tried += 1
        span = locate(pick) if locate else _verified_span(pick, read, parses)
        where = f"{pick.file_path}:{span[0]}-{span[1]}" if span else None
        if where and where not in anchors.values():
            anchors[written] = where
    return anchors


def _pick(rows: list, qualifier: str | None, mentioned: set[str]) -> Any | None:
    """The one definition a name means, or None when the answer does not settle it."""
    if qualifier:
        rows = [r for r in rows if r.parent_name == qualifier]
    elif len(rows) > 1:
        rows = [r for r in rows if r.parent_name in mentioned]
    return rows[0] if len(rows) == 1 else None


def _indexed_span(row: Any) -> tuple[int, int] | None:
    start, end = getattr(row, "start_line", None), getattr(row, "end_line", None)
    return (start, end) if start and end else None


def helper_calls(
    answer: str, rows: list, served: set[tuple[str, str]], locate: Locator = _indexed_span
) -> list[str]:
    """Where to read the functions *answer* names whose bodies were not served.

    ``read path:start-end (name)`` for a row *locate* places, else the
    get_symbol call that finds it. *rows* are the indexed functions and
    methods of the files the answer rests on; a name with several definitions
    there needs a qualifier, or a parent the answer also names, to be picked.
    """
    by_name: dict[str, list] = {}
    for row in rows:
        by_name.setdefault(row.name, []).append(row)
    named = _named(answer)
    mentioned = {name for _, name in named}
    calls: list[str] = []
    for qualifier, name in named:
        row = _pick(by_name.get(name, []), qualifier, mentioned)
        if row is None or (row.file_path, row.name) in served:
            continue
        span = locate(row)
        call = (
            f"read {row.file_path}:{span[0]}-{span[1]} ({row.name})"
            if span
            else f"get_symbol('{row.symbol_id}')"
        )
        if call not in calls:
            calls.append(call)
        if len(calls) >= _MAX_HELPER_CALLS:
            break
    return calls


def _call_name(call: str) -> str:
    """The helper a ``read ... (name)`` or ``get_symbol('...::name')`` step reads."""
    if call.startswith("read "):
        return call.rsplit("(", 1)[-1].rstrip(")")
    return re.split(r"::|'", call)[-2]


def chain_first(calls: list[str], question: str = "") -> list[str]:
    """*calls* led by the chain's entry: the first helper the question names, else the first.

    A get_symbol entry (a helper with no live range) also reads its callees
    (``depth=2``): one call returns the chain, where one per helper costs a
    round trip each.
    """
    if not calls:
        return calls
    asked = set(re.findall(r"[A-Za-z_$#][\w$#]*", question))
    entry = next((c for c in calls if _call_name(c) in asked), calls[0])
    lead = f"{entry[:-1]}, depth=2)" if entry.startswith("get_symbol(") else entry
    return [lead, *(c for c in calls if c != entry)]


def _answer_files(payload: dict[str, Any]) -> list[str]:
    """The files the answer cites, then the files on its flow path."""
    files = [c for c in payload.get("citations") or [] if isinstance(c, str) and "." in c]
    for hop_chain in payload.get("flow_path") or []:
        files += [file_of_symbol(hop) for hop in str(hop_chain).split(" -> ") if "::" in hop]
    return list(dict.fromkeys(files))


def _served(payload: dict[str, Any]) -> set[tuple[str, str]]:
    """``(path, name)`` of each body served whole; a cut body still needs its call."""
    return {
        (b.get("path"), b.get("name"))
        for b in payload.get("symbol_bodies") or []
        if isinstance(b, dict) and not b.get("truncated") and "continuation" not in b
    }


def _live_locator(read: Reader) -> Locator:
    """A :data:`Locator` that checks a row's stored bounds against the live file."""
    from repowise.server.mcp_server._verify import check_symbol_bounds

    def locate(row: Any) -> tuple[int, int] | None:
        lines = read(row.file_path)
        if not lines:
            return None
        check = check_symbol_bounds(row, "\n".join(lines))
        return None if check.approximate else (check.start_line, check.end_line)

    return locate


def _file_reader(root: Any) -> Reader:
    """A cached live-file line reader for the checkout at *root*."""
    from repowise.server.mcp_server._helpers import read_repo_file_text

    cache: dict[str, list[str] | None] = {}

    def read(path: str) -> list[str] | None:
        if path not in cache:
            text = read_repo_file_text(root, path, allow_extracted=False) if root else None
            # ``\n`` only: ``splitlines`` also breaks on form feeds and the like,
            # which the parser's line numbers do not count.
            cache[path] = text.split("\n") if text is not None else None
        return cache[path]

    return read


async def _named_rows(ctx: Any, names: set[str]) -> tuple[list, FileTestFlags]:
    """The indexed definitions called *names*, anywhere in the repo, and their files' test flags."""
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import WikiSymbol
    from repowise.server.mcp_server._helpers import _get_repo

    async with get_session(ctx.session_factory) as session:
        repo_id = (await _get_repo(session)).id
        res = await session.execute(
            select(*(getattr(WikiSymbol, c) for c in _ROW_COLUMNS)).where(
                WikiSymbol.repository_id == repo_id,
                WikiSymbol.name.in_(names),
            )
        )
        rows = list(res.all())
        return rows, await file_test_flags(session, repo_id, (r.file_path for r in rows))


async def _lookups(
    payload: dict[str, Any], repo: str | None, files: list[str], named: list[Named], wanted: set
) -> tuple[list, dict[str, str], Reader]:
    """Anchor the answer's quoted code in place; return the named rows, the anchors and the reader."""
    from repowise.server.mcp_server._helpers import _resolve_repo_context

    ctx = await _resolve_repo_context(repo)
    read = _file_reader(getattr(ctx, "path", None))
    if files and "```" in payload["answer"]:
        payload["answer"] = anchor_code_blocks(payload["answer"], files, read)
    if not wanted:
        return [], {}, read
    rows, flags = await _named_rows(ctx, wanted)
    # Off the event loop: a moved symbol is re-parsed to verify its line.
    anchors = await asyncio.to_thread(
        anchor_names, named, rows, _reply_files(payload), _located(payload), read, None, flags
    )
    return rows, anchors, read


async def attach_pointers(
    payload: dict[str, Any], repo: str | None, question: str = "", chain: bool = False
) -> None:
    """Add line ranges to quoted code, ``next_actions`` for unserved helpers and ``anchors``."""
    answer = payload.get("answer")
    texts = _reply_texts(payload)
    if repo == "all" or payload.get("error") or not isinstance(answer, str) or not texts:
        return
    files = _answer_files(payload)
    named = list({row[:2]: row for t in texts for row in _unplaced(t)}.values())[:_MAX_ANCHOR_NAMES]
    helpers = {name for _, name in _named(answer)} if files else set()
    wanted = helpers | {row[1] for row in named}
    if not wanted and not (files and "```" in answer):
        return
    try:
        rows, anchors, read = await _lookups(payload, repo, files, named, wanted)
        in_files = [
            r for r in rows if r.file_path in files and r.kind in _CALLABLE_KINDS and r.name in helpers
        ]
        # Off the loop: a drifted row's bounds check re-parses its file.
        calls = await asyncio.to_thread(
            helper_calls, answer, in_files, _served(payload), _live_locator(read)
        )
    except Exception:  # pointers are a convenience; never fail the answer over one
        _log.debug("get_answer: locate pointers skipped", exc_info=True)
        return
    placed = set(anchors.values())
    if calls := [c for c in calls if not c.startswith("read ") or c.split()[1] not in placed]:
        payload["next_actions"] = chain_first(calls, question) if chain else calls
    if anchors:
        payload["anchors"] = anchors
