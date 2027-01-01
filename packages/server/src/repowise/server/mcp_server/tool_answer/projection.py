"""One external projection for every fresh and cached ``get_answer`` reply."""

from __future__ import annotations

import asyncio
import copy
import re
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any

from repowise.server.mcp_server._code_rationale import can_lead_answer
from repowise.server.mcp_server._helpers import resolve_enum_argument
from repowise.server.mcp_server._meta import answer_hint
from repowise.server.mcp_server._submodules import attach_submodules_note
from repowise.server.mcp_server.tool_answer.config import (
    _BODY_NOTE,
    _BODY_NOTE_TAIL,
    _CANDIDATE_FILES_HIGH,
    _CANDIDATE_FILES_MAX,
    _CUT_BODY_NOTE_TAIL,
    _LARGE_FILE_BYTES,
    _NO_SYNTHESIS_NOTE,
    _RATIONALE_NOTE,
)
from repowise.server.mcp_server.tool_answer.errors import attach_errors
from repowise.server.mcp_server.tool_answer.measured import attach_measured
from repowise.server.mcp_server.tool_answer.named_lines import attach_named_lines, find_names
from repowise.server.mcp_server.tool_answer.origin import wants_origin
from repowise.server.mcp_server.tool_answer.pointers import attach_pointers
from repowise.server.mcp_server.tool_answer.symbols import attach_truncation_contract
from repowise.server.mcp_server.tool_answer.verify import (
    NOT_FOUND_STEP,
    answer_anchor,
    is_not_found,
    verify_line,
)
from repowise.server.mcp_server.tool_answer.withheld import (
    _parse_continuation,
    cut_body_step,
    whole_body_step,
)

_COLLECTIONS = (
    "citations",
    "retrieval",
    "quotes",
    "symbol_bodies",
    "best_guesses",
    "code_rationale",
    "candidates",
    "fallback_targets",
)

# ``evidence`` restores the expanded projection; ``diagnostics`` adds
# ``retrieval_quality``, which feeds ``confidence`` and is otherwise not served
# so the agent reads one trust signal.
_INCLUDES = frozenset({"evidence", "diagnostics"})
#: Why a keyless reply ignores ``include=["evidence"]``: it has no expanded
#: shape, and the files the expansion would quote are already listed.
_KEYLESS_EVIDENCE_REQUIRES = "an LLM provider; Read candidate_files"


def _path(row: Any) -> str | None:
    if isinstance(row, str):
        return row
    if not isinstance(row, dict):
        return None
    return row.get("path") or row.get("file") or row.get("target_path")


def _nav_path(row: Any) -> str | None:
    """Comparable file path for navigation rows and symbol-qualified evidence."""
    path = row["file"] if isinstance(row, dict) and row.get("file") else _path(row)
    return path.split("::", 1)[0].split("#", 1)[0] if isinstance(path, str) else None


def _text(row: Any, *keys: str) -> str:
    if not isinstance(row, dict):
        return ""
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _unique(rows: list[Any], identity: Callable[[Any], Any]) -> list[Any]:
    seen: set[Any] = set()
    emitted: list[Any] = []
    for row in rows:
        marker = identity(row)
        if marker in seen:
            continue
        seen.add(marker)
        emitted.append(row)
    return emitted


def _contained(text: str, slabs: list[str]) -> bool:
    compact = " ".join(text.split())
    return bool(compact) and any(compact in " ".join(slab.split()) for slab in slabs)


_SYMBOL_TEXT_KEYS = ("source_excerpt", "docstring")


def _body_spans(bodies: list[Any]) -> list[tuple[str, int, int]]:
    """The file and line range of every body this response already serves."""
    spans: list[tuple[str, int, int]] = []
    for row in bodies:
        if not isinstance(row, dict):
            continue
        path = _nav_path(row)
        lines = row.get("lines")
        if not path or not isinstance(lines, list | tuple) or len(lines) != 2:
            continue
        start, end = lines
        if isinstance(start, int) and isinstance(end, int):
            spans.append((path, start, end))
    return spans


def _inside_served_body(
    entry: dict[str, Any], path: str | None, spans: list[tuple[str, int, int]]
) -> bool:
    """True when this symbol's lines sit inside a body served for the same file."""
    start = entry.get("start_line")
    end = entry.get("end_line")
    if not path or not isinstance(start, int) or not isinstance(end, int):
        return False
    return any(
        span_path == path and span_start <= start and end <= span_end
        for span_path, span_start, span_end in spans
    )


def _trim_key_symbols(
    row: dict[str, Any], spans: list[tuple[str, int, int]], served_text: list[str]
) -> None:
    """Drop a key symbol's source and docstring when those bytes are served elsewhere.

    The symbol still names and locates itself, so nothing is lost for navigation.
    """
    symbols = row.get("key_symbols")
    if not isinstance(symbols, list):
        return
    row_path = _nav_path(row)
    trimmed: list[Any] = []
    for original in symbols:
        if not isinstance(original, dict):
            trimmed.append(original)
            continue
        entry = dict(original)
        inside = _inside_served_body(entry, _nav_path(entry) or row_path, spans)
        for key in _SYMBOL_TEXT_KEYS:
            text = _text(entry, key)
            if text and (inside or _contained(text, served_text)):
                entry.pop(key, None)
        trimmed.append(entry)
    row["key_symbols"] = trimmed


_RATIONALE_TEXT_KEYS = ("rationale", "comment", "quote", "source", "text")


def _lines_of(row: Any) -> tuple:
    return tuple(row.get("lines") or ())


def _drop_served_text(row: Any, text_keys: tuple[str, ...], slabs: list[str]) -> Any:
    """A copy of *row* without its *text_keys* text when *slabs* already serve it."""
    if not isinstance(row, dict):
        return row
    row = dict(row)
    if _contained(_text(row, *text_keys), slabs):
        for key in text_keys:
            row.pop(key, None)
    return row


def _dedupe_bodies(payload: dict[str, Any]) -> list[Any]:
    bodies = _unique(
        list(payload.get("symbol_bodies") or []),
        lambda row: (_path(row), row.get("name"), _lines_of(row)),
    )
    payload["symbol_bodies"] = bodies
    return bodies


def _dedupe_quotes(payload: dict[str, Any], body_text: list[str]) -> list[Any]:
    quotes = _unique(
        [
            row
            for row in (payload.get("quotes") or [])
            if not _contained(_text(row, "quote"), body_text)
        ],
        lambda row: (_path(row), _lines_of(row), _text(row, "quote")),
    )
    payload["quotes"] = quotes
    return quotes


def _dedupe_rationale(payload: dict[str, Any], served: list[str]) -> list[Any]:
    rationale = _unique(
        [
            row
            for row in (payload.get("code_rationale") or [])
            if not _contained(_text(row, *_RATIONALE_TEXT_KEYS), served)
        ],
        lambda row: (_path(row), _lines_of(row), _text(row, *_RATIONALE_TEXT_KEYS)),
    )
    payload["code_rationale"] = rationale
    return rationale


def _dedupe_guesses(payload: dict[str, Any], served: list[str]) -> list[Any]:
    unique = _unique(
        list(payload.get("best_guesses") or []),
        lambda row: (_path(row), _text(row, "excerpt"), _text(row, "why_relevant", "reason")),
    )
    guesses = [_drop_served_text(row, ("excerpt",), served) for row in unique]
    payload["best_guesses"] = guesses
    return guesses


def _dedupe_retrieval(
    payload: dict[str, Any],
    served: list[str],
    body_spans: list[tuple[str, int, int]],
    symbol_served: list[str],
) -> list[Any]:
    unique = _unique(
        list(payload.get("retrieval") or []),
        lambda row: (
            _path(row),
            row.get("page_id") if isinstance(row, dict) else None,
            _text(row, "excerpt", "snippet"),
            _text(row, "summary"),
        ),
    )
    retrieval: list[Any] = []
    for original in unique:
        row = _drop_served_text(original, ("excerpt", "snippet"), served)
        if isinstance(row, dict):
            _trim_key_symbols(row, body_spans, symbol_served)
        retrieval.append(row)
    payload["retrieval"] = retrieval
    return retrieval


def _dedupe_navigation(payload: dict[str, Any], evidence: tuple[list[Any], ...]) -> None:
    """Keep fallback targets and candidates only for files no evidence row names."""
    citations = _unique(list(payload.get("citations") or []), lambda row: row)
    payload["citations"] = citations
    occupied = {path for path in map(_nav_path, citations) if path}
    occupied.update(path for rows in evidence for path in map(_nav_path, rows) if path)

    fallbacks = [
        row
        for row in _unique(list(payload.get("fallback_targets") or []), lambda row: row)
        if _nav_path(row) not in occupied
    ]
    payload["fallback_targets"] = fallbacks

    ranked_paths = {path for path in map(_nav_path, fallbacks) if path}
    payload["candidates"] = [
        row
        for row in _unique(list(payload.get("candidates") or []), lambda row: _path(row))
        if _nav_path(row) not in occupied and _nav_path(row) not in ranked_paths
    ]


def _deduplicate(payload: dict[str, Any]) -> None:
    """Keep each source fragment once, then keep paths only where they add navigation."""
    bodies = _dedupe_bodies(payload)
    body_text = [_text(row, "source") for row in bodies]
    quotes = _dedupe_quotes(payload, body_text)
    quote_text = [_text(row, "quote") for row in quotes]
    rationale = _dedupe_rationale(payload, [*body_text, *quote_text])
    rationale_text = [_text(row, *_RATIONALE_TEXT_KEYS) for row in rationale]
    guesses = _dedupe_guesses(payload, [*body_text, *quote_text, *rationale_text])
    guess_text = [_text(row, "excerpt") for row in guesses]
    retrieval = _dedupe_retrieval(
        payload,
        [*body_text, *quote_text, *rationale_text, *guess_text],
        _body_spans(bodies),
        [*body_text, *quote_text],
    )
    _dedupe_navigation(payload, (bodies, quotes, rationale, guesses, retrieval))


def _same_file(a: str | None, b: str | None) -> bool:
    return bool(a and b) and a.replace("\\", "/") == b.replace("\\", "/")


def _lead_rationale(payload: dict[str, Any]) -> dict[str, Any] | None:
    """The rationale row ``answer`` may lead with: one from the top-ranked file.

    A row from any other file would name a file retrieval did not put first,
    and one matching a single question word is not an answer (`can_lead_answer`).
    """
    rows = [
        row
        for row in payload.get("code_rationale") or []
        if isinstance(row, dict) and can_lead_answer(row)
    ]
    if not rows:
        return None
    guess = _first_guess(payload)
    if guess is None:
        return rows[0]
    top = _nav_path(guess)
    return next((row for row in rows if _same_file(_nav_path(row), top)), None)


# Generic sentences a keyless ``note`` drops: ``degraded`` and ``answer`` already
# say synthesis is off, and each field the rest names sits beside it. The cut
# body sentence stays: it is the prose pointer at a body's continuation.
_KEYLESS_GENERIC_NOTES = (
    _NO_SYNTHESIS_NOTE,
    _RATIONALE_NOTE,
    _BODY_NOTE,
)


def _trim_keyless_note(payload: dict[str, Any]) -> None:
    """Drop the generic sentences from a keyless ``note``; a sentence naming a
    path or continuation is not one of them and stays."""
    note = payload.get("note")
    if payload.get("degraded") != "no-llm-provider" or not isinstance(note, str):
        return
    for generic in _KEYLESS_GENERIC_NOTES:
        note = note.replace(generic, "")
    if note.strip():
        payload["note"] = note.strip()
    else:
        payload.pop("note", None)


def _rewrite_degraded_answer(payload: dict[str, Any]) -> None:
    """Describe only evidence that survived the external projection."""
    reason = payload.get("degraded")
    if not reason:
        return
    if payload.get("call_path"):
        payload["answer"] = (
            f"Synthesis is unavailable ({reason}). call_path: the calls "
            f"{payload.get('call_path_from')} in call order, one per row as caller "
            "file:call line -> callee file:definition line, shipped code only; a call "
            "may sit on a branch that does not always run."
        )
    elif payload.get("symbol_bodies") and payload.get("grounding"):
        payload["answer"] = (
            f"Synthesis is unavailable ({reason}), but symbol_bodies contains live source "
            "for the named code. Use that evidence directly."
        )
    elif payload.get("symbol_bodies"):
        # No ``grounding``: the question names this code as the place it asks about.
        payload["answer"] = (
            f"Synthesis is unavailable ({reason}). symbol_bodies holds the code the "
            "question names, but not what it asks; "
            f"{'best_guesses' if payload.get('best_guesses') else 'retrieval'} "
            "ranks the files to read."
        )
    elif (row := _lead_rationale(payload)) is not None:
        conclusion = _text(row, "rationale", "comment", "quote", "source", "text")
        path = _path(row) or "the top source match"
        payload["answer"] = (
            f"Synthesis is unavailable ({reason}). Source rationale in {path}: "
            f"{conclusion[:400]}"
        )
    elif payload.get("best_guesses"):
        first = _path(payload["best_guesses"][0])
        payload["answer"] = (
            f"Synthesis is unavailable ({reason}). Local retrieval points first to "
            f"{first}; best_guesses carries the evidence and ranking reason."
        )
    elif payload.get("retrieval"):
        first = _path(payload["retrieval"][0])
        payload["answer"] = (
            f"Synthesis is unavailable ({reason}). Local retrieval points first to "
            f"{first}; inspect the emitted evidence before answering."
        )
    else:
        payload["answer"] = (
            f"Synthesis is unavailable ({reason}), and no local evidence matched. "
            "Refine the question with a symbol or path."
        )


def _lead_with_findings(payload: dict[str, Any]) -> None:
    """Open an answer no model wrote with the callers the graph found, with the
    tests the question asked for, or with the names in it that no code writes.

    Synthesised prose already had them as evidence; the keyless and union
    replies are assembled text, so a finding has to be stated. The
    lead file's users follow the answer that names that file.
    """
    sentence = payload.pop("_graph_callers_answer", None)
    users = payload.pop("_graph_neighbors_answer", None)
    absent = payload.pop("_absent_names_answer", None)
    if not (payload.get("degraded") or payload.get("grounding") == "exact_symbol"):
        return
    if tests := payload.pop("covering_tests", None):
        sentence = f"{sentence} {tests}" if sentence else tests
    if sentence:
        payload["answer"] = f"{sentence} {payload.get('answer') or ''}".rstrip()
    if users:
        payload["answer"] = f"{payload.get('answer') or ''} {users}".lstrip()
    if absent:
        payload["answer"] = f"{absent} {payload.get('answer') or ''}".rstrip()


def _keep(payload: dict[str, Any], key: str, limit: int | None) -> None:
    rows = payload.get(key)
    if not isinstance(rows, list):
        return
    if limit is None:
        return
    payload[key] = rows[:limit]


def _shape_confidence(payload: dict[str, Any]) -> Any:
    # A degraded payload keeps the fullest shape whatever it graded: trimming is
    # keyed on prose replacing evidence, and there the evidence IS the product.
    return "low" if payload.get("degraded") else payload.get("confidence", "low")


def _shape_candidate_files(payload: dict[str, Any], *, expanded: bool) -> None:
    """Serve the ranked paths the final citations do not already name."""
    rows = payload.pop("candidate_files", None)
    if not isinstance(rows, list):
        return
    cited = {path for path in map(_nav_path, payload.get("citations") or []) if path}
    spent = cited
    if payload.get("degraded"):
        # Keyless citations also name the ranked guesses; they keep their
        # shortlist slots so citing them reorders the files served, not adds.
        evidence = set(map(_nav_path, payload.get("symbol_bodies") or []))
        evidence.update(map(_nav_path, payload.get("code_rationale") or []))
        spent = cited - (set(map(_nav_path, payload.get("best_guesses") or [])) - evidence)
    paths = [
        path for path in dict.fromkeys(row for row in rows if isinstance(row, str))
        if path not in spent
    ]
    high = not expanded and _shape_confidence(payload) == "high"
    paths = paths[: _CANDIDATE_FILES_HIGH if high else _CANDIDATE_FILES_MAX]
    paths = [path for path in paths if path not in cited]
    if paths:
        payload["candidate_files"] = paths


# Only the legacy abstain reply points at excerpts; once slimmed there are none.
_EXCERPT_NOTE = re.compile(r", and its excerpt carries that page's actual content(?=\.)")


def _first_guess(payload: dict[str, Any]) -> dict[str, Any] | None:
    """The first ``best_guesses`` row naming a file: what both hints point at."""
    return next(
        (
            row for row in payload.get("best_guesses") or []
            if isinstance(row, dict) and _nav_path(row)
        ),
        None,
    )


def _slim_best_guesses(payload: dict[str, Any], facts: dict[str, Any]) -> bool:
    """Swap each low-confidence guess's page excerpt for compact facts about its file.

    Rows, keys and order stay; ``excerpt`` returns with ``include=["evidence"]``
    on a keyed reply.
    The row's own ``why_relevant`` and ``score`` win: they come from the same hit.
    Returns whether there were rows to slim, so sizes are stamped on those only.
    """
    guesses = payload.get("best_guesses")
    if not isinstance(guesses, list) or not guesses:
        return False
    dropped = False
    # A served body is the code the question names; the documents then only rank.
    quotes = not payload.get("symbol_bodies")
    for row in guesses:
        if not isinstance(row, dict):
            continue
        dropped |= row.pop("excerpt", None) is not None
        known = facts.get(_nav_path(row))
        if not isinstance(known, dict):
            continue
        if quotes and known.get("passage"):
            # The document's own words say more than its opening line, and take
            # the room of the second comment.
            row.pop("why_relevant", None)
            row["passage"] = known["passage"]
            _keep(payload, "code_rationale", 1)
            continue
        if not row.get("why_relevant") and known.get("why"):
            row["why"] = known["why"]
        if known.get("functions"):
            row["functions"] = known["functions"]
    first = _first_guess(payload)
    if dropped:
        note = payload.get("note")
        if isinstance(note, str):
            payload["note"] = _EXCERPT_NOTE.sub("", note)
        hint = payload.get("next_action_hint")
        if first and isinstance(hint, str) and hint.startswith("Start from the excerpt of "):
            payload["next_action_hint"] = (
                f"Read {_nav_path(first)} first: it scored highest, and best_guesses "
                "says why each file is in the running."
            )
    return True


#: What a navigation ``key_symbols`` entry keeps: the keys
#: ``serialize_hits(lean_symbols=True)`` serves on the low path.
_LEAN_SYMBOL_KEYS = ("name", "kind", "signature", "start_line", "end_line")


def _strip_row_text(row: dict[str, Any]) -> bool:
    """Drop a row's page text and symbol text in place; whether anything went."""
    dropped = False
    for key in ("excerpt", "snippet"):
        dropped |= row.pop(key, None) is not None
    symbols = row.get("key_symbols")
    if isinstance(symbols, list):
        lean = [
            {k: sym[k] for k in _LEAN_SYMBOL_KEYS if sym.get(k) is not None}
            if isinstance(sym, dict)
            else sym
            for sym in symbols
        ]
        dropped |= lean != symbols
        row["key_symbols"] = lean
    return dropped


def _slim_retrieval(payload: dict[str, Any], facts: dict[str, Any]) -> bool:
    """Serve a synthesized reply's ``retrieval`` rows as navigation, not page text.

    The answer was written from these page excerpts, so by default a row keeps
    its path, title, score and lean ``key_symbols`` (name, signature and lines,
    which point a Read). Rows are never dropped here: the next step and the
    fallback pruning already counted them. A row without symbols gets the
    file's ``functions`` instead, as slim ``best_guesses`` rows do. ``include=["evidence"]`` restores the
    excerpts and symbol text. Returns whether any text was dropped.
    """
    rows = payload.get("retrieval")
    if not isinstance(rows, list) or not rows:
        return False
    dropped = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        dropped |= _strip_row_text(row)
        known = facts.get(_nav_path(row))
        if not row.get("key_symbols") and isinstance(known, dict) and known.get("functions"):
            row["functions"] = known["functions"]
    return dropped


def _prune_fallback_targets(
    payload: dict[str, Any], raw_fallbacks: list[Any] | None
) -> None:
    """Retain fallback targets not already represented in emitted evidence rows."""
    fallbacks = (
        raw_fallbacks
        if raw_fallbacks is not None
        else payload.get("fallback_targets") or []
    )
    if not fallbacks:
        payload.pop("fallback_targets", None)
        return

    emitted = {
        path
        for key in (
            "citations",
            "symbol_bodies",
            "code_rationale",
            "quotes",
            "best_guesses",
            "retrieval",
        )
        for row in payload.get(key) or []
        if (path := _nav_path(row))
    }
    targets = [row for row in fallbacks if _nav_path(row) not in emitted]
    if targets:
        payload["fallback_targets"] = targets
    else:
        payload.pop("fallback_targets", None)


def _default_shape(
    payload: dict[str, Any], question: str, *, raw_fallbacks: list[Any] | None = None
) -> None:
    confidence = _shape_confidence(payload)
    why = question.lstrip().lower().startswith("why")
    if confidence == "high":
        for key in ("retrieval", "best_guesses", "candidates", "fallback_targets"):
            payload.pop(key, None)
        if not payload.get("grounding"):
            _keep(payload, "symbol_bodies", 1)
        _keep(payload, "quotes", 1)
        if payload.get("quotes") or not why:
            payload.pop("code_rationale", None)
        else:
            _keep(payload, "code_rationale", 1)
        return

    if confidence == "medium":
        # A union reply says every definition is here.
        if payload.get("grounding") != "exact_symbol":
            _keep(payload, "symbol_bodies", 1)
        _keep(payload, "quotes", 2)
        _keep(payload, "code_rationale", 2)
        if payload.get("best_guesses"):
            payload.pop("retrieval", None)
            _keep(payload, "best_guesses", 2)
        else:
            _keep(payload, "retrieval", 2)
        payload.pop("candidates", None)
        if payload.get("best_guesses") or payload.get("retrieval"):
            payload.pop("fallback_targets", None)
        return

    _keep(payload, "symbol_bodies", 2)
    _keep(payload, "code_rationale", 2)
    _keep(payload, "quotes", 1)
    if payload.get("best_guesses"):
        payload.pop("retrieval", None)
        _keep(payload, "best_guesses", 3)
    else:
        _keep(payload, "retrieval", 3)
    payload.pop("candidates", None)
    _prune_fallback_targets(payload, raw_fallbacks)

    if not payload.get("error") and not str(payload.get("answer") or "").strip():
        payload["answer"] = str(payload.get("note") or "No grounded answer was found.")


_RANKED_RATIONALE_CHARS = 200


def _passage_step(payload: dict[str, Any]) -> str | None:
    """The next step when the first guess is a document this reply quotes."""
    guess = _first_guess(payload) or {}
    passage = guess.get("passage")
    if not passage:
        return None
    lines = passage.get("lines")
    at = f"{_nav_path(guess)}:{lines[0]}-{lines[1]}" if lines else f"{_nav_path(guess)}"
    return (
        f"The first guess quotes {at} in `passage`; read further only for what it "
        "does not show."
    )


def _ranked_list_only(payload: dict[str, Any]) -> bool:
    """Keyless, weak retrieval and no body: the ranked files are the whole product."""
    return (
        payload.get("degraded") == "no-llm-provider"
        and payload.get("retrieval_quality") == "weak"
        and payload.get("confidence") == "low"
        and not payload.get("symbol_bodies")
        and not payload.get("call_path")
        and _first_guess(payload) is not None
    )


def _serve_ranked_list(payload: dict[str, Any], question: str) -> None:
    """Cut a keyless weak reply to best_guesses, candidate_files and one guidance line.

    A rationale row from the top guess, or one opening with its file's
    ``why_relevant``, adds nothing; one other row survives, shortened.
    A keyless reply has no expanded shape, so this list is the whole reply.
    """
    top = _nav_path(_first_guess(payload))
    why = {
        _nav_path(guess): " ".join(_text(guess, "why_relevant", "why").rstrip(".").split())
        for guess in payload["best_guesses"]
        if isinstance(guess, dict)
    }

    def _restates(row: dict[str, Any]) -> bool:
        path = _nav_path(row)
        if path == top:
            return True
        opening = why.get(path)
        comment = " ".join(_text(row, "rationale", "comment", "quote", "source", "text").split())
        return bool(opening) and comment.startswith(opening)

    row = next(
        (
            row for row in payload.get("code_rationale") or []
            if isinstance(row, dict) and not _restates(row)
        ),
        None,
    )
    payload.pop("code_rationale", None)
    # A quoted document passage takes the place of a comment that matched loosely.
    if row is not None and not any(g.get("passage") for g in payload["best_guesses"]):
        comment = _text(row, "rationale", "comment", "quote", "source", "text")
        if len(comment) > _RANKED_RATIONALE_CHARS:
            comment = comment[:_RANKED_RATIONALE_CHARS].rstrip() + "…"
        payload["code_rationale"] = [
            {"path": _path(row), "lines": row.get("lines"), "comment": comment}
        ]
    # Every cited path is a guess or a rationale row, so citations would repeat them.
    # An origin question's hint names the git command for its history, which
    # no ranked file repeats.
    dropped = ("citations", "note", "fallback_targets")
    for key in dropped if wants_origin(question) else (*dropped, "next_action_hint"):
        payload.pop(key, None)
    if isinstance(payload.get("_meta"), dict):
        payload["_meta"].pop("hint", None)
    anchor = answer_anchor(payload, question)
    if step := _passage_step(payload):
        payload["answer"] = f"No synthesis ({payload['degraded']}), weak retrieval. {step}"
        return
    payload["answer"] = (
        f"No synthesis ({payload['degraded']}), weak retrieval: best_guesses ranks the "
        f"likeliest files. {verify_line(anchor, 'low')}"
        if anchor
        else f"No synthesis ({payload['degraded']}), weak retrieval: best_guesses ranks the "
        f"likeliest files, {top} first. If none fits, refine with search_codebase."
    )


#: The next step when the reply names no file to check, by shape confidence.
_DEFAULT_NEXT_STEP = {
    "high": "Use the answer and citations directly.",
    "medium": "Verify the top evidence row before relying on details the answer does not settle.",
    "low": "Use the first emitted evidence row; refine the question if it does not resolve the issue.",
}
#: The generic ``_meta.hint`` texts a verify line replaces; one reply gives one next step.
_GENERIC_META_HINTS = frozenset(
    hint
    for hint in (
        answer_hint("low"),
        answer_hint("low", degraded="-"),
        answer_hint("low", degraded="-", has_bodies=True),
        answer_hint("low", degraded="-", retrieval_quality="weak"),
    )
    if hint
)


def _set_next_step(payload: dict[str, Any], question: str, *, expanded: bool) -> None:
    """Name the line to check the reply against, in place of a generic next step.

    A hint a gate or a cut body wrote is specific and stays. With no file to
    name, the default shape keeps its generic step.
    """
    if payload.get("error"):
        return
    anchor = answer_anchor(payload, question)
    if anchor is None:
        if is_not_found(payload):
            payload.setdefault("next_action_hint", NOT_FOUND_STEP)
            # One next step: the generic "read the top row" hint contradicts it.
            meta = payload.get("_meta")
            if isinstance(meta, dict) and meta.get("hint") in _GENERIC_META_HINTS:
                meta.pop("hint")
        elif not expanded:
            step = _DEFAULT_NEXT_STEP.get(_shape_confidence(payload), _DEFAULT_NEXT_STEP["low"])
            payload.setdefault("next_action_hint", step)
        return
    # A specific hint or the verify line is the next step: the generic one goes.
    meta = payload.get("_meta")
    if isinstance(meta, dict) and meta.get("hint") in _GENERIC_META_HINTS:
        meta.pop("hint")
    if "next_action_hint" not in payload:
        step = None if payload.get("symbol_bodies") else _passage_step(payload)
        payload["next_action_hint"] = step or verify_line(anchor, str(payload.get("confidence")))


# Keyless replies serve source in place of prose. Past this many chars across
# symbol_bodies, a body keeps its leading lines and a continuation to Read.
_KEYLESS_BODY_CHARS = 2_000
_KEYLESS_BODY_REASON = "keyless_body_budget"


def _cut_body(entry: dict[str, Any], chars: int, root: Path | None) -> int:
    """Cut one body to whole lines within *chars* (at least its first line).

    Re-derives the truncation contract over everything now unserved and records
    the line counts beside it. Returns the chars still served.
    """
    # Not splitlines(): a form feed or U+2028 inside a line would shift the range.
    lines = entry["source"].split("\n")
    kept, used = 0, 0
    for line in lines:
        cost = len(line) + (1 if kept else 0)
        if kept and used + cost > chars:
            break
        kept, used = kept + 1, used + cost
    start, end = entry["lines"]
    span = _parse_continuation(entry.get("continuation"))
    indexed_end = span[2] if span else end
    new_end = start + kept - 1
    entry["source"] = "\n".join(lines[:kept])
    entry["lines"] = [start, new_end]
    for key in ("truncated", "continuation"):
        entry.pop(key, None)
    prior_withheld = entry.pop("withheld_symbols", None)
    attach_truncation_contract(entry, indexed_end=indexed_end, end_served=new_end, repo_root=root)
    # Without a readable root the prior list is still true: it covers a suffix of the new range.
    if prior_withheld and "withheld_symbols" not in entry:
        entry["withheld_symbols"] = prior_withheld
    # Not the *_total/*_emitted stem: completeness sums those as rows.
    entry["source_lines"] = len(lines)
    entry["source_lines_served"] = kept
    entry["source_lines_cut_reason"] = _KEYLESS_BODY_REASON
    return used


def _point_guidance_at_cuts(
    payload: dict[str, Any], cuts: list[tuple[dict, str, str]], first: dict[str, Any]
) -> None:
    """Keep the note and hint true for bodies this projection cut.

    ``cuts`` holds ``(body, served-through phrase, continuation)`` from before the cut,
    ``first`` the body a hint about a whole one was written for.
    """
    note = payload.get("note")
    if isinstance(note, str):
        payload["note"] = note.replace(_BODY_NOTE_TAIL, _CUT_BODY_NOTE_TAIL)
    hint = payload.get("next_action_hint")
    if not isinstance(hint, str):
        return
    for row, served, continuation in cuts:
        if row is first and hint == whole_body_step(row):
            hint = cut_body_step(row)
            break
        hint = hint.replace(served, f"{row['name']} was served through line {row['lines'][1]};")
        if continuation and row.get("continuation"):
            # The hint names the range as ``read <path>:<a>-<b>``; a longer path
            # or number sharing the text is not it. A withheld symbol's range
            # (its line to the same end) still holds after the cut.
            hint = re.sub(
                rf"(?<![\w/.-]){re.escape(continuation)}(?!\d)",
                lambda _m, new=row["continuation"]: new,
                hint,
            )
    payload["next_action_hint"] = hint


def _budget_keyless_bodies(payload: dict[str, Any], root: Path | None) -> bool:
    """Bound a keyless reply's symbol_bodies to :data:`_KEYLESS_BODY_CHARS`.

    The top-ranked file's body goes first and keeps the most; the rest shrink
    to their signature line. Returns whether any body was cut.
    """
    if payload.get("degraded") != "no-llm-provider":
        return False
    bodies = payload.get("symbol_bodies")
    if not isinstance(bodies, list) or not all(
        isinstance(row, dict) and isinstance(row.get("source"), str)
        and isinstance(row.get("lines"), list) and len(row["lines"]) == 2
        for row in bodies
    ):
        return False
    if sum(len(row["source"]) for row in bodies) <= _KEYLESS_BODY_CHARS:
        return False
    guess = _first_guess(payload)
    citations = payload.get("citations") or []
    top = _nav_path(guess) if guess else (_nav_path(citations[0]) if citations else None)
    first = bodies[0]
    bodies.sort(key=lambda row: _nav_path(row) != top)
    budget = _KEYLESS_BODY_CHARS
    cuts: list[tuple[dict, str, str]] = []
    for row in bodies:
        if len(row["source"]) <= budget:
            budget -= len(row["source"])
            continue
        served = f"{row.get('name')} was served through line {row['lines'][1]};"
        continuation = row.get("continuation") or ""
        budget = max(0, budget - _cut_body(row, budget, root))
        # A single line over the budget stays whole. Every real cut has a continuation.
        if row["source_lines_served"] < row["source_lines"]:
            cuts.append((row, served, continuation))
    _point_guidance_at_cuts(payload, cuts, first)
    return True


def _record_reductions(
    payload: dict[str, Any], totals: dict[str, int], *, scope: str | None, repo: str | None,
    expanded: bool, ranked: bool = False, bodies_cut: bool = False
) -> None:
    reduced = bodies_cut
    reason = "deduplicated" if expanded else "confidence_projection_and_deduplication"
    # Ranked shape only: rows summed across every reduced collection.
    shown = hidden = 0
    for key in _COLLECTIONS:
        # By default ``candidate_files`` carries these paths, so counting the
        # hidden rows would only advertise what the reply already serves.
        if key == "candidates" and not expanded:
            continue
        total = totals.get(key, 0)
        emitted = len(payload.get(key) or []) if isinstance(payload.get(key), list) else 0
        if total <= emitted:
            continue
        reduced = True
        if ranked:
            shown, hidden = shown + emitted, hidden + total
            continue
        payload[f"{key}_total"] = total
        payload[f"{key}_emitted"] = emitted
        payload[f"{key}_reduced_reason"] = reason
    if ranked and reduced:
        # One row instead of three sibling counts per collection: the ranked
        # list is the product, and ``_meta.completeness`` still rolls this up.
        payload.setdefault("_meta", {}).setdefault("reductions", []).append(
            {"field": "evidence", "total": hidden, "emitted": shown, "reason": reason}
        )
    # A keyless reply has no expanded shape to recover.
    if reduced and not expanded and payload.get("degraded") != "no-llm-provider":
        projection = payload.setdefault("_meta", {}).setdefault("projection", {})
        # The caller already holds the question; restating a long one costs
        # tokens on every reduced reply. Short scope and repo stay, so a caller
        # that rebuilds the call from this block cannot widen it silently.
        arguments: dict[str, Any] = {"include": ["evidence"]}
        if scope is not None:
            arguments["scope"] = scope
        if repo is not None:
            arguments["repo"] = repo
        projection["recovery"] = {
            "tool": "get_answer",
            "same_arguments": True,
            "arguments": arguments,
        }


def project_answer_payload(
    raw: dict[str, Any], *, question: str, scope: str | None = None,
    repo: str | None = None, include: list[str] | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Return the cache-independent, confidence-specific external response."""
    return _project(
        raw, question=question, scope=scope, repo=repo, include=include, repo_root=repo_root
    )[0]


def _project(
    raw: dict[str, Any], *, question: str, scope: str | None,
    repo: str | None, include: list[str] | None, repo_root: Path | None = None
) -> tuple[dict[str, Any], bool, bool]:
    """The projection, whether it slimmed ``best_guesses``, and whether it is the ranked list."""
    payload = copy.deepcopy(raw)
    raw_fallbacks = _unique(list(payload.get("fallback_targets") or []), lambda row: row)
    totals = {
        key: len(payload.get(key) or []) if isinstance(payload.get(key), list) else 0
        for key in _COLLECTIONS
    }
    _deduplicate(payload)
    asked = set(include or [])
    # Keyless replies have one shape: with no prose to check, the expanded rows
    # are long excerpts of ranked files that stay in the caller's context, and
    # every file they name is already a guess or a citation to Read.
    keyless = payload.get("degraded") == "no-llm-provider"
    expanded = "evidence" in asked and not keyless
    facts = payload.pop("_candidate_file_facts", None)
    slimmed = False
    if not expanded:
        _default_shape(payload, question, raw_fallbacks=raw_fallbacks)
        if _shape_confidence(payload) == "low":
            slimmed = _slim_best_guesses(payload, facts if isinstance(facts, dict) else {})
    # Synthesized replies only: a degraded reply's excerpts are its evidence.
    excerpts_cut = (
        not expanded
        and not payload.get("degraded")
        and _slim_retrieval(payload, facts if isinstance(facts, dict) else {})
    )
    bodies_cut = not expanded and _budget_keyless_bodies(payload, repo_root)
    _shape_candidate_files(payload, expanded=expanded)
    _rewrite_degraded_answer(payload)
    _trim_keyless_note(payload)
    ranked = not expanded and _ranked_list_only(payload)
    if ranked:
        _serve_ranked_list(payload, question)
    else:
        _set_next_step(payload, question, expanded=expanded)
    _lead_with_findings(payload)
    for key in _COLLECTIONS:
        if not payload.get(key):
            payload.pop(key, None)
    _record_reductions(
        payload, totals, scope=scope, repo=repo, expanded=expanded, ranked=ranked,
        bodies_cut=bodies_cut or excerpts_cut,
    )
    if "diagnostics" not in asked:
        payload.pop("retrieval_quality", None)
    ignored: list[dict[str, Any]] = []
    for key in sorted(asked):
        resolve_enum_argument(key, _INCLUDES, argument="include", ignored=ignored)
    if keyless and "evidence" in asked:
        # Named with its reason and where the files are, so it is not re-asked.
        ignored.append(
            {"argument": "include", "values": ["evidence"], "requires": _KEYLESS_EVIDENCE_REQUIRES}
        )
    if ignored:
        payload.setdefault("_meta", {})["ignored_arguments"] = ignored
    return payload, slimmed, ranked


def _served_paths(payload: dict[str, Any]) -> list[str]:
    paths = [path for path in payload.get("citations") or [] if isinstance(path, str)]
    for key in _COLLECTIONS:
        if key == "citations":
            continue
        paths.extend(path for path in map(_path, payload.get(key) or []) if path)
    return list(dict.fromkeys(paths))


def _hint_with_update_pointer(
    hint: Any, confidence: Any, freshness: dict[str, Any]
) -> Any:
    """Add the behind-index fact to a low-confidence hint."""
    if freshness.get("index_behind") is not True or confidence != "low":
        return hint
    # A stale_warning already states the index commit, so don't say it twice.
    if freshness.get("stale_warning"):
        return hint
    from repowise.server.mcp_server._meta import INDEX_BEHIND_LOW_CONFIDENCE_HINT

    existing = hint.strip() if isinstance(hint, str) else ""
    if not existing:
        return INDEX_BEHIND_LOW_CONFIDENCE_HINT
    return f"{existing} {INDEX_BEHIND_LOW_CONFIDENCE_HINT}"


async def _refresh_freshness(payload: dict[str, Any], repo: str | None) -> None:
    """Scope trust metadata to evidence in the final fresh/cache projection."""
    if repo == "all":
        return
    try:
        from repowise.core.persistence.database import get_session
        from repowise.server.mcp_server._helpers import _get_repo, _resolve_repo_context
        from repowise.server.mcp_server._meta import freshness_from_repo

        served = _served_paths(payload)
        ctx = await _resolve_repo_context(repo)
        async with get_session(ctx.session_factory) as session:
            repository = await _get_repo(session)
        freshness = freshness_from_repo(repository, targets=served)
    except Exception:
        return
    meta = payload.setdefault("_meta", {})
    for key in (
        "index_age_days",
        "indexed_commit",
        "live_head",
        "index_behind",
        "stale_warning",
        "working_tree_dirty",
        # Retired; a cached payload may still carry it.
        "scope_hint",
    ):
        meta.pop(key, None)
    meta.update(freshness)
    # An error reply carries confidence "low" too, and its fault is not the
    # index, so the pointer would only misdirect there.
    try:
        hint = _hint_with_update_pointer(
            meta.get("hint"),
            None if payload.get("error") else payload.get("confidence"),
            freshness,
        )
    except Exception:
        return
    if hint:
        meta["hint"] = hint


_LINE_COUNT_MAX_BYTES = 2_000_000


def _file_size(root: Path, path: str) -> tuple[int | None, int] | None:
    """``(lines, size_bytes)`` of a repo file on disk, or None when it is not one.

    Size from ``stat``; lines by streaming, and None above
    :data:`_LINE_COUNT_MAX_BYTES` so a huge file is never read to count them.
    """
    try:
        from repowise.core.ingestion.document_extractors import is_extracted_document
        from repowise.core.private_paths import servable_path

        # An index row is not a trust boundary.
        abs_path = servable_path(root, path)
        if abs_path is None or not abs_path.is_file():
            return None
        size = abs_path.stat().st_size
        if size > _LINE_COUNT_MAX_BYTES:
            return None, size
        if is_extracted_document(root / path):
            return None
        lines, last = 0, b""
        with abs_path.open("rb") as handle:
            while chunk := handle.read(65536):
                lines += chunk.count(b"\n")
                last = chunk[-1:]
    except (OSError, ValueError):
        return None
    return lines + (1 if last and last != b"\n" else 0), size


def _add_file_sizes(payload: dict[str, Any], root: Path | None, *, ranked: bool = False) -> None:
    """Stamp live ``lines`` / ``size_bytes`` on slimmed guesses and cue a ranged read.

    Serve-time, not cached, so a dirty tree reports the bytes an agent would Read.
    """
    if root is None:
        return
    for row in payload.get("best_guesses") or []:
        path = _nav_path(row) if isinstance(row, dict) else None
        size = _file_size(root, path) if path else None
        if size is None:
            continue
        lines, row["size_bytes"] = size
        if lines is not None:
            row["lines"] = lines
    top = _first_guess(payload)
    if top and top.get("size_bytes", 0) > _LARGE_FILE_BYTES:
        path = _nav_path(top)
        cue = (
            f"{path} is {top['size_bytes'] // 1024} KB: Read a line range, or call "
            f"get_context(targets=[\"{path}\"], include=[\"skeleton\"]), "
            "rather than the whole file."
        )
        # The keyless ranked list carries its one guidance line in ``answer``.
        key = "answer" if ranked else "next_action_hint"
        hint = payload.get(key)
        payload[key] = f"{hint.rstrip()} {cue}" if isinstance(hint, str) else cue


async def _resolve_root(repo: str | None) -> Path | None:
    """The checkout root for serve-time reads, or None. Best-effort."""
    if repo == "all":
        return None
    try:
        from repowise.server.mcp_server._helpers import _resolve_repo_context
        from repowise.server.mcp_server.tool_answer.evidence import _repo_root

        return _repo_root(await _resolve_repo_context(repo))
    except Exception:
        return None


async def _refresh_file_sizes(
    payload: dict[str, Any], repo: str | None, *, ranked: bool = False
) -> None:
    """Size the slimmed guesses. Best-effort: a sync stat and bounded read of <= 3 files."""
    _add_file_sizes(payload, await _resolve_root(repo), ranked=ranked)


def _whole_bodies(payload: dict[str, Any]) -> int:
    """Count symbol bodies that survived the projection intact.

    A body that was cut, or that carries a continuation to fetch the rest, is
    not a whole unit and must never be claimed as one.
    """
    return sum(
        1
        for row in payload.get("symbol_bodies") or []
        if isinstance(row, dict)
        and row.get("verified") is True
        and not row.get("truncated")
        and "continuation" not in row
    )


def _stamp_completeness(payload: dict[str, Any]) -> None:
    """Set or clear ``_meta.complete`` for what this projection actually served."""
    from repowise.server.mcp_server._meta import completeness_line

    line = completeness_line(bodies=_whole_bodies(payload))
    meta = payload.get("_meta")
    if line:
        if not isinstance(meta, dict):
            meta = payload.setdefault("_meta", {})
        meta["complete"] = line
    elif isinstance(meta, dict):
        # A cached payload can carry a claim the current projection no longer
        # serves, so drop it rather than let it stand.
        meta.pop("complete", None)


#: Caller-named identifiers kept per call, and the longest name kept. A call
#: names a handful; past these it is pasting text, which the question takes.
_MAX_IDENTIFIERS = 12
_MAX_IDENTIFIER_CHARS = 100


def clean_identifiers(raw: Any) -> tuple[tuple[str, ...], dict[str, Any] | None]:
    """The names of *raw* worth ranking, and an ``ignored_arguments`` entry for the rest.

    A bare string is one name. Blanks and exact repeats drop silently; a
    name that is not a string, is longer than :data:`_MAX_IDENTIFIER_CHARS` or
    comes past the first :data:`_MAX_IDENTIFIERS` is counted in the entry. The
    call answers either way.
    """
    if raw is None:
        return (), None
    items = [raw] if isinstance(raw, str) else raw if isinstance(raw, (list, tuple)) else [raw]
    kept: dict[str, None] = {}
    dropped = 0
    for item in items:
        name = item.strip() if isinstance(item, str) else None
        if name is None or len(name) > _MAX_IDENTIFIER_CHARS:
            dropped += 1
        elif name:
            # Case is kept: ``FooBar`` ranks as two words, ``foobar`` as one.
            kept.setdefault(name, None)
    names = tuple(kept)
    dropped += max(0, len(names) - _MAX_IDENTIFIERS)
    note = None
    if dropped:
        note = {
            "argument": "identifiers",
            "dropped": dropped,
            "takes": f"up to {_MAX_IDENTIFIERS} names of at most {_MAX_IDENTIFIER_CHARS} characters",
        }
    return names[:_MAX_IDENTIFIERS], note


def projected_answer(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Project the completed raw result once, regardless of cache or early return."""

    @wraps(fn)
    async def _wrapped(
        question: str,
        scope: str | None = None,
        repo: str | None = None,
        include: list[str] | None = None,
        identifiers: Any = None,
    ) -> dict[str, Any]:
        names, dropped = clean_identifiers(identifiers)
        lookup = asyncio.create_task(find_names(repo, names))
        raw = await fn(
            question=question, scope=scope, repo=repo, include=include, identifiers=names
        )
        # Only a keyless reply with bodies reads source at projection time.
        root = (
            await _resolve_root(repo)
            if raw.get("degraded") == "no-llm-provider" and raw.get("symbol_bodies")
            else None
        )
        payload, slimmed, ranked = _project(
            raw, question=question, scope=scope, repo=repo, include=include, repo_root=root
        )
        await _refresh_freshness(payload, repo)
        # The lean projection may drop flow_path; the raw reply still says it walked a chain.
        await attach_pointers(payload, repo, question, chain=bool(raw.get("flow_path")))
        # Read per call, never cached: the newest run leads a speed question.
        await attach_measured(payload, repo, question, scope)
        # Read per call too: the newest error window leads a production-failure question.
        await attach_errors(payload, repo, question, scope)
        await attach_submodules_note(payload, repo, question)
        # After every block that names files, so a file any of them lists is not repeated.
        await attach_named_lines(payload, repo, scope, lookup)
        if slimmed:
            await _refresh_file_sizes(payload, repo, ranked=ranked)
        _stamp_completeness(payload)
        if dropped:
            payload.setdefault("_meta", {}).setdefault("ignored_arguments", []).append(dropped)
        # Named like scope and repo, so a call rebuilt from the recovery keeps its leg.
        recovery = payload.get("_meta", {}).get("projection", {}).get("recovery")
        if names and recovery:
            recovery["arguments"]["identifiers"] = list(names)
        await _declare_replaced_reads(payload, root, repo)
        return payload

    return _wrapped


async def _declare_replaced_reads(
    payload: dict[str, Any], root: Path | None, repo: str | None
) -> None:
    """Credit what this reply served with the real Read cost of its files. Never raises."""
    from repowise.server.mcp_server._savings import declare_replaced
    from repowise.server.mcp_server._savings.counterfactual import answer_replaced_tokens
    from repowise.server.mcp_server._savings.reads import file_read_tokens

    if payload.get("error"):
        return
    try:
        root = root or await _resolve_root(repo)
        read_cost = (lambda p: file_read_tokens(root, p)) if root is not None else None
        tokens = await asyncio.to_thread(answer_replaced_tokens, payload, read_cost)
    except Exception:  # savings accounting never breaks a tool call
        return
    declare_replaced(payload, tokens)


__all__ = ["clean_identifiers", "project_answer_payload", "projected_answer"]
