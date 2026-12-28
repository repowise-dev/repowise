"""Syntax tree to type-engine facts, one lowering per language.

The only code that sees a tree on the engine's behalf. A language not in
:data:`LOWERERS` costs nothing and stores no facts.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

import structlog
from tree_sitter import Parser

from ...models import CallSite, Symbol
from ...type_engine.facts import FlowFacts, Header, pack
from ...type_engine.limits import make_room
from ..enclosing import Enclosing
from ..grammars import _get_language
from .cpp import lower_cpp
from .csharp import lower_csharp
from .gdscript import lower_gdscript
from .java import lower_java
from .kotlin import lower_kotlin
from .php import lower_php
from .python import lower_python
from .rust import lower_rust
from .swift import lower_swift
from .symbols import SymbolIds
from .typescript import lower_typescript

log = structlog.get_logger(__name__)

_STUBS = Path(__file__).parents[2] / "type_engine" / "stubs"

LOWERERS: dict[str, Callable[[Any, bytes, SymbolIds], FlowFacts]] = {
    "cpp": lower_cpp,
    "csharp": lower_csharp,
    "gdscript": lower_gdscript,
    "java": lower_java,
    "kotlin": lower_kotlin,
    "php": lower_php,
    "python": lower_python,
    "rust": lower_rust,
    "swift": lower_swift,
    "typescript": lower_typescript,
    "javascript": lower_typescript,
}


def flow_facts(
    language: str,
    path: str,
    root: Any,
    source: bytes,
    symbols: Iterable[Symbol],
    dropped: Iterable[Symbol],
    calls: Iterable[CallSite],
    enclosing: Enclosing,
    written: bytes = b"",
) -> tuple[bytes | None, list[CallSite]]:
    """The packed facts of one file, *written* so, None where its language has no lowering, and its
    calls where the lowering reads those too: all of them, or those none of *calls* is.

    A file that cannot be lowered keeps its parse and loses only its facts: without them
    no call in it is resolved.
    """
    lower = LOWERERS.get(language)
    if lower is None:
        return None, []
    make_room()
    ids = SymbolIds(symbols, dropped, calls, enclosing, written)
    try:
        return pack(lower(root, source, ids)), ids.calls
    except Exception as exc:
        log.warning("flow_facts_failed", path=path, error=repr(exc))
        return None, ids.calls


@lru_cache
def library_header(language: str, name: str) -> Header:
    """The declarations of one file of bundled library signatures, empty without a
    grammar."""
    grammar = _get_language(language)
    if grammar is None:
        return Header()
    source = (_STUBS / name).read_bytes()
    root = Parser(grammar).parse(source).root_node
    return LOWERERS[language](root, source, SymbolIds((), ())).header


@lru_cache
def library_modules(language: str) -> dict[str, Header]:
    """The bundled signatures of a language that keeps a file per module, by its name."""
    files = sorted((_STUBS / language).iterdir())
    return {f.name.partition(".")[0]: library_header(language, f"{language}/{f.name}") for f in files}
