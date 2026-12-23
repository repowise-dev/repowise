"""Which imports a declaration's written type goes through.

``pt: Item`` names another class once its file imports ``Item`` from elsewhere,
with no letter of the declaration edited. What the planner compares therefore
holds the imports beside the text.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from typing import Any

_NAME = re.compile(r"[^\W\d][\w$]*")
_MEMBER = re.compile(r"\.\s*([^\W\d][\w$]*)")


def imports_spelled(text: str | None, imports: Iterable[Any]) -> tuple[str, ...]:
    """What the names in *text* are imported as, one ``path:name`` for each import.

    A ``*`` import can bind any name, so it counts for every text.
    """
    if not text:
        return ()
    spelled = set(_NAME.findall(text))
    return tuple(
        sorted(
            {
                f"{imp.module_path}:{binding.exported_name or ''}"
                for imp in imports
                for binding in imp.bindings
                if binding.local_name == "*" or binding.local_name in spelled
            }
        )
    )


def written_texts(parsed: Any) -> Iterator[tuple[str, str | None, str | None]]:
    """``(name, parent, text)`` for each signature and base class *parsed* writes."""
    for sym in parsed.symbols:
        yield sym.name, sym.parent_name, sym.signature
    for rel in parsed.heritage:
        yield rel.child_name, None, rel.parent_name


def declared_through(
    names: Collection[str],
    members: Collection[str],
    parsed: Any,
    recorded: Mapping[str, Mapping[str, str | None]],
) -> set[str]:
    """What a file declares, symbols and *recorded* fields, with a changed name in its text.

    That is one of *names* anywhere, or one of *members* read off something: a
    file that imports the module writes ``module.Item``.
    """
    texts = [(name, text) for name, _parent, text in written_texts(parsed)]
    texts += [pair for declared in recorded.values() for pair in declared.items()]
    names, members = set(names), set(members)
    return {
        name
        for name, text in texts
        if text
        and not (names.isdisjoint(_NAME.findall(text)) and members.isdisjoint(_MEMBER.findall(text)))
    }
