"""The other functions of a file that use the table a data contract names.

A file has one stored row per table, so a list of contracts names each table once and a
link is one row. That row belongs to the function of the first use. The functions after
it are places in the row's ``meta``, and :func:`rows_by_function` reads them.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract
    from repowise.core.workspace.repo_index import RepoIndex

#: In ``Contract.meta``: one ``{"line", "verb", "symbol_id"}`` per further
#: function and verb.
PLACES_KEY = "places"


def add_place(contract: Contract, verb: str, line: int) -> None:
    """Record a further use of *contract*'s table, at *line* of the same file."""
    contract.meta.setdefault(PLACES_KEY, []).append({"line": line, "verb": verb})


def bind_places(contract: Contract, index: RepoIndex | None) -> None:
    """Keep the places of *contract* in a function that no earlier use names, with its id."""
    places = contract.meta.pop(PLACES_KEY, None)
    if not places or index is None:
        return
    seen = {(contract.symbol_id, contract.meta.get("verb"))}
    kept = []
    for place in places:
        symbol = index.symbol_at(contract.file_path, place["line"])
        if symbol is None or (symbol.symbol_id, place["verb"]) in seen:
            continue
        seen.add((symbol.symbol_id, place["verb"]))
        kept.append({**place, "symbol_id": symbol.symbol_id})
    if kept:
        contract.meta[PLACES_KEY] = kept


def place_symbols(contract: Contract) -> list[str]:
    """The functions of the further places of *contract*."""
    places = contract.meta.get(PLACES_KEY, ())
    return [symbol for place in places if (symbol := place.get("symbol_id"))]


def place_lines(contract: Contract) -> list[int]:
    """The lines of the further places of *contract* that lie in a function."""
    places = contract.meta.get(PLACES_KEY, ())
    return [place["line"] for place in places if place.get("symbol_id")]


def link_callers(link: Mapping[str, Any]) -> list[str]:
    """The functions of the consumer file that make the call of the stored *link*."""
    first = link.get("consumer_symbol_id")
    return [*([first] if first else []), *link.get("more_consumer_symbol_ids", ())]


def rows_by_function(contract: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    """The stored row *contract*, then one like it for each of its other places.

    For a reader that asks what one function does. A list of contracts reads the row.
    """
    meta = contract.get("meta")
    if not isinstance(meta, Mapping) or not (places := meta.get(PLACES_KEY)):
        yield contract
        return
    shared = {key: value for key, value in meta.items() if key != PLACES_KEY}
    yield {**contract, "meta": shared}
    for place in places:
        yield {
            **contract,
            "line": place["line"],
            "symbol_id": place["symbol_id"],
            "meta": {**shared, "verb": place["verb"]},
        }
