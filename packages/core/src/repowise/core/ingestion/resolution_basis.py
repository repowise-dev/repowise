"""How much of a language's call graph rests on a guess.

Dead code reads it off the in-memory graph before calling a finding
deletion-ready, and counts the calls left :data:`UNDECIDED` too. The MCP tools
attach it beside an empty callers list from the stored edges, where a call
without an edge leaves no trace: their share holds the guessed edges alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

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

#: Counted beside the origins: a call the resolver knows it could not decide.
UNDECIDED = "undecided"


def guessed_share(origins: Mapping[str | None, int]) -> float | None:
    """Share of calls that are guessed or left undecided, or None with no call."""
    total = sum(origins.values())
    if not total:
        return None
    weak = GUESSED_ORIGINS | {UNDECIDED}
    return sum(n for origin, n in origins.items() if origin in weak) / total


def call_origins_by_language(graph: Any) -> dict[str, dict[str | None, int]]:
    """``{language: {resolution origin: call edges}}``, by the caller's language, with
    the calls left :data:`UNDECIDED`, which have no edge."""
    out: dict[str, dict[str | None, int]] = {}
    nodes = graph.nodes
    for node, count in nodes(data="undecided_calls"):
        if count:
            origins = out.setdefault(nodes[node].get("language") or "", {})
            origins[UNDECIDED] = origins.get(UNDECIDED, 0) + count
    for source, _target, data in graph.edges(data=True):
        if data.get("edge_type") != "calls":
            continue
        language = nodes[source].get("language") or ""
        origins = out.setdefault(language, {})
        origin = data.get("resolution_origin")
        origins[origin] = origins.get(origin, 0) + 1
    return out
