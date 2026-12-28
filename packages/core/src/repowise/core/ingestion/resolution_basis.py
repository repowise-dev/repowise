"""How far a call link can be trusted, and how much of a call graph rests on a guess.

:func:`link_level` is the one classification of a link; each reader picks its own policy.
:func:`supports_claim` is the policy of every reader that states a fact from a link, and
a link it states that :func:`is_guess` says so, in the words of :data:`GUESS_PHRASE`.

Dead code reads it off the in-memory graph before calling a finding deletion-ready, the
MCP tools attach it beside an empty callers list from the stored edges. A call without an
edge is not in it: :mod:`.open_calls` says what those could run.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any, Literal

from .models import EXTENSION_TO_LANGUAGE, TS_JS_LANGUAGES
from .symbol_identity import file_of_symbol

#: Guessed origins no resolver writes any more. An index built before that holds them
#: until its files are resolved again. They can go when no such index can be opened.
RETIRED_GUESSES: frozenset[str] = frozenset({"import_elsewhere", "receiver_framework_global"})

# Resolution origins the vocabulary in ``models.ResolutionOrigin`` annotates at
# or below 0.75 confidence. Each binds a name to a symbol that merely exists
# somewhere in the repo, so the edge is a guess, not a fact. NULL is not in
# here: it means the row predates the vocabulary, which is unknown rather than
# weak, so it counts in the denominator and not as a guess.
GUESSED_ORIGINS: frozenset[str] = frozenset(
    {
        "global_unique",
        "receiver_global",
        "receiver_extension_global",
        "receiver_typed_global",
        "receiver_field_global",
        "return_type_global",
        *RETIRED_GUESSES,
    }
)

#: Origins whose call edges were all real in a hand-checked sample.
STRONG_CALL_ORIGINS: frozenset[str] = frozenset(
    {
        "same_file",
        "import_scoped",
        "self_scope",
        "receiver_typed_same_file",
        "receiver_typed_import",
        "module_alias",
        "return_type_import",
        "type_engine",
    }
)

#: Origins that count as strong for one calling language only. A Java package needs no
#: import, so its same-package forms bind as exactly as the import forms above; Kotlin,
#: Go, C# and Apex write ``same_package`` too and were not measured. A Swift module needs
#: no import either: a method found by its receiver was the compiler's in 1,519 of 1,521
#: calls of 5 repos. A guess of another language gets in at 99% right over at least 200
#: calls of 3 repos; Java (88%), C++ (96%) and Go (2 repos) did not.
STRONG_CALL_ORIGINS_BY_LANGUAGE: Mapping[str, frozenset[str]] = {
    "java": frozenset(
        {
            "same_package",
            "receiver_same_package",
            "receiver_typed_same_package",
            "receiver_field_same_package",
            "return_type_same_package",
        }
    ),
    "swift": frozenset({"receiver_global", "receiver_typed_global", "receiver_field_global"}),
}

#: ``guess``: a name match with no scope evidence. ``proven``: checked and right, by hand or
#: against a compiler.
#: ``unmeasured``: everything else. A language rule resolved it, but no sample shows it is
#: right; ``import_merged`` is known to be wrong at times.
LinkLevel = Literal["guess", "unmeasured", "proven"]


def link_level(origin: str | None, caller_language: str | None = None) -> LinkLevel:
    """How far a link of *origin*, made from code in *caller_language*, can be trusted.

    ``None`` (a row older than the vocabulary) and a word this version does not know
    are ``unmeasured``.
    """
    if origin in STRONG_CALL_ORIGINS or origin in STRONG_CALL_ORIGINS_BY_LANGUAGE.get(
        caller_language or "", ()
    ):
        return "proven"
    return "guess" if origin in GUESSED_ORIGINS else "unmeasured"


def _language_of(caller: str) -> str | None:
    """The language of the file *caller*, a path or a symbol id, is in."""
    suffix = PurePosixPath(file_of_symbol(caller)).suffix.lower()
    return EXTENSION_TO_LANGUAGE.get(suffix)


def supports_claim(origin: str | None, caller: str) -> bool:
    """Whether a statement about the code may rest on a link of *origin* made in *caller*,
    a file path or a symbol id. It may still be a guess: where the reader is shown the
    link, say so.

    Refused is only the kind most of whose links are wrong. A ``global_unique`` call from
    TypeScript or JavaScript usually means a library import the graph does not hold
    (icons, hooks, ``describe``), so the one symbol of that name is not what it calls.
    """
    return origin != "global_unique" or _language_of(caller) not in TS_JS_LANGUAGES


#: How a sentence says that the link it states is a guess. True of every guessed origin:
#: some know the receiver's type, but found that type by its name too.
GUESS_PHRASE = "matched by name with no import or scope to confirm it"


def is_guess(origin: str | None, caller: str) -> bool:
    """Whether a reader that shows a link of *origin* made in *caller*, a file path or a
    symbol id, must mark it as a guess."""
    return link_level(origin, _language_of(caller)) == "guess"


def guessed_share(origins: Mapping[str | None, int]) -> float | None:
    """Share of calls that are guessed, or None with no call.

    By kind alone, whatever the language: dead code weighs its findings by this share, and a
    deletion needs more than a kind that is right 99% of the time.
    """
    total = sum(origins.values())
    if not total:
        return None
    return sum(n for origin, n in origins.items() if link_level(origin) == "guess") / total


def call_origins_by_language(graph: Any) -> dict[str, dict[str | None, int]]:
    """``{language: {resolution origin: call edges}}``, by the caller's language."""
    out: dict[str, dict[str | None, int]] = {}
    nodes = graph.nodes
    for source, _target, data in graph.edges(data=True):
        if data.get("edge_type") != "calls":
            continue
        language = nodes[source].get("language") or ""
        origins = out.setdefault(language, {})
        origin = data.get("resolution_origin")
        origins[origin] = origins.get(origin, 0) + 1
    return out
