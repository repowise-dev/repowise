"""Syntax tree to type-engine facts, one lowering per language.

The only code that sees a tree on the engine's behalf. A language not in
:data:`LOWERERS` costs nothing and stores no facts.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

import structlog

from ...models import Symbol
from ...type_engine.facts import FileFacts, pack
from .csharp import lower_csharp
from .symbols import SymbolIds

log = structlog.get_logger(__name__)

LOWERERS: dict[str, Callable[[Any, bytes, SymbolIds], FileFacts]] = {"csharp": lower_csharp}


def flow_facts(
    language: str,
    path: str,
    root: Any,
    source: bytes,
    symbols: Iterable[Symbol],
    dropped: Iterable[Symbol],
) -> bytes | None:
    """The packed facts of one file, None where its language has no lowering.

    A file that cannot be lowered keeps its parse and loses only its facts.
    """
    lower = LOWERERS.get(language)
    if lower is None:
        return None
    try:
        return pack(lower(root, source, SymbolIds(symbols, dropped)))
    except Exception as exc:
        log.warning("flow_facts_failed", path=path, error=repr(exc))
        return None
