"""Accept the argument shapes MCP clients send, before FastMCP validates them.

Clients do not all follow a tool's input schema to the letter. Three shapes
turn a call that means something into a rejection:

* a bare string where the schema asks for a list (``targets="a.py"``,
  ``include="callers"``): FastMCP parses a JSON-encoded list, not a plain
  string, so validation fails before the tool runs;
* ``null`` for an optional argument whose type has no ``None``
  (``limit=null``), or ``""`` for an optional list: validation fails, though
  the client meant "the default";
* a key the tool does not have (``files=[...]`` for ``targets``): FastMCP drops
  it silently, so the tool answers as if the argument was never sent.

The first two are coerced here. The third cannot be mapped safely, so the
unknown keys are remembered for the call and an ``invalid_args`` reply names
them next to the arguments the tool takes (see ``error_reply``).
"""

from __future__ import annotations

import json
import types
from contextvars import ContextVar
from typing import Any, Union, get_args, get_origin

#: The unknown argument keys of the call in flight, and the tool's own names.
_UNRECOGNIZED: ContextVar[tuple[list[str], list[str]] | None] = ContextVar(
    "repowise_mcp_unrecognized_arguments", default=None
)


def _members(annotation: Any) -> tuple[Any, ...]:
    if get_origin(annotation) in (Union, types.UnionType):
        return get_args(annotation)
    return (annotation,)


def _takes_list(annotation: Any) -> bool:
    members = _members(annotation)
    return str not in members and any(m is list or get_origin(m) is list for m in members)


def _takes_none(annotation: Any) -> bool:
    return annotation is Any or type(None) in _members(annotation)


def _as_list(value: str) -> Any:
    """``value`` as a one-item list, unless it is already a JSON-encoded list."""
    try:
        parsed = json.loads(value)
    except ValueError:
        return [value]
    # FastMCP parses a JSON-encoded list itself; leave that string alone.
    return value if isinstance(parsed, list) else [value]


#: A value :func:`_coerce` drops, so the argument takes its default.
_DEFAULT = object()


def _coerce(value: Any, info: Any) -> Any:
    """*value* in the shape *info*'s annotation takes, or :data:`_DEFAULT`."""
    optional = not info.is_required()
    if value is None and optional and not _takes_none(info.annotation):
        return _DEFAULT
    if isinstance(value, str) and _takes_list(info.annotation):
        if optional and not value.strip():
            return _DEFAULT
        return _as_list(value)
    return value


def normalize(arguments: dict[str, Any], arg_model: Any, advertised: list[str]) -> dict[str, Any]:
    """*arguments* with the shapes above coerced. Records unknown keys for the call.

    *advertised* is the tool's schema properties, the names a reply offers back.
    """
    fields: dict[str, Any] = {}
    for name, info in arg_model.model_fields.items():
        fields[name] = info
        if info.alias:
            fields[info.alias] = info
    out: dict[str, Any] = {}
    unknown: list[str] = []
    for key, value in arguments.items():
        info = fields.get(key)
        if info is None:
            unknown.append(key)
            out[key] = value
        elif (coerced := _coerce(value, info)) is not _DEFAULT:
            out[key] = coerced
    _UNRECOGNIZED.set((unknown, advertised) if unknown else None)
    return out


def unrecognized() -> dict[str, list[str]]:
    """Fields naming the call's unknown keys and the tool's own, or ``{}``."""
    noted = _UNRECOGNIZED.get()
    if noted is None:
        return {}
    unknown, expected = noted
    return {"unrecognized_arguments": unknown, "expected_arguments": expected}


def clear() -> None:
    """Forget the call's unknown keys, once the call has answered."""
    _UNRECOGNIZED.set(None)
