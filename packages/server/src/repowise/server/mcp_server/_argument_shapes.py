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

A value no coercion fixes (``depth="two"``, ``query=["a", "b"]``, a required
argument left out) still fails FastMCP's validation. That failure is remembered
too, and the call goes through the tool's own layers with the failure shield
answering it (:func:`rejected_reply`), so it is counted like any other call and
the agent reads which argument takes what, not pydantic's text.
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


def numeric_argument(value: Any, default: Any) -> tuple[Any, str | None]:
    """*value* with a numeric string read as the int it spells, and the string
    that spelled no number, or ``None``.

    The transport turns ``limit="5"`` into ``5`` before a tool runs; a host
    calling a tool through ``tool_middleware`` gets no such step, so the tool
    itself takes the string. One that spells no number falls back to
    *default*, and the caller names it in its reply. Anything that is not a
    string is returned unchanged.
    """
    if not isinstance(value, str):
        return value, None
    try:
        return int(value.strip()), None
    except ValueError:
        return default, value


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


def unknown_arguments_reply(tool: str) -> dict[str, Any] | None:
    """The ``invalid_args`` reply for a call carrying keys *tool* does not take, else None.

    A tool whose arguments are all optional cannot rely on validation to notice:
    the unknown key is dropped, the call runs against the default subject and
    answers as if the argument had been read. Tools that review a default
    subject (``get_change_risk`` reviews ``HEAD``) call this first, so the
    caller reads which key did nothing instead of a review of the wrong change.
    """
    noted = _UNRECOGNIZED.get()
    if noted is None:
        return None
    from repowise.server.mcp_server._savings.interaction import error_reply

    unknown, expected = noted
    named = ", ".join(f"`{name}`" for name in unknown)
    return error_reply(
        "invalid_args",
        {
            "error": f"{tool}: it takes no argument named {named}.",
            "remedy": "Retry with the arguments it takes; expected_arguments lists them.",
            "expected_arguments": expected,
        },
    )


#: The call's failed validation: the tool's name, the errors, its schema properties.
_REJECTED: ContextVar[tuple[str, list[dict[str, Any]], dict[str, Any]] | None] = ContextVar(
    "repowise_mcp_rejected_arguments", default=None
)

#: How a reply names a JSON schema type.
_KINDS = {
    "string": "a string",
    "integer": "an integer",
    "number": "a number",
    "boolean": "true or false",
    "array": "a list",
    "object": "an object",
}

#: The JSON type of a value the client sent, for "got ...".
_SENT = {
    str: "string",
    bool: "boolean",
    int: "integer",
    float: "number",
    list: "array",
    dict: "object",
}


def _variants(prop: dict[str, Any]) -> list[dict[str, Any]]:
    """*prop*'s non-null alternatives (``anyOf``), or *prop* itself."""
    options = prop.get("anyOf") or [prop]
    return [o for o in options if o.get("type") != "null"] or [prop]


def _kind(prop: dict[str, Any]) -> str:
    """*prop*'s type in words: "an integer", "a list of strings"."""
    words = []
    for option in _variants(prop):
        kind = _KINDS.get(option.get("type", ""), "a value")
        item = (option.get("items") or {}).get("type")
        if option.get("type") == "array" and item in _KINDS:
            kind = f"a list of {item}s"
        words.append(kind)
    return " or ".join(dict.fromkeys(words))


def _example(prop: dict[str, Any]) -> Any:
    """A value of *prop*'s type: its default when it has a non-empty one."""
    if prop.get("default") not in (None, "", []):
        return prop["default"]
    option = _variants(prop)[0]
    kind = option.get("type")
    if kind == "array":
        return [_example(option.get("items") or {"type": "string"})]
    return {"integer": 1, "number": 1.0, "boolean": True, "object": {}}.get(kind, "...")


def validation_errors(tool: Any, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """The errors FastMCP's own validation of *arguments* for *tool* would raise, or ``[]``."""
    from pydantic import ValidationError

    metadata = tool.fn_metadata
    try:
        metadata.arg_model.model_validate(metadata.pre_parse_json(arguments))
    except ValidationError as exc:
        return exc.errors(include_url=False)
    return []


def reject(tool: str, errors: list[dict[str, Any]], parameters: dict[str, Any]) -> None:
    """Remember that the call's arguments failed validation, for :func:`rejected_reply`."""
    _REJECTED.set((tool, errors, parameters))


def rejected_reply() -> dict[str, Any] | None:
    """The ``invalid_args`` reply for a call whose arguments failed validation, else None.

    Names each failing argument, the type it takes and a value of that type.
    """
    noted = _REJECTED.get()
    if noted is None:
        return None
    from repowise.server.mcp_server._savings.interaction import error_reply

    tool, errors, parameters = noted
    properties = parameters.get("properties", {})
    problems: list[str] = []
    retry: list[str] = []
    for err in errors:
        name = str(err["loc"][0]) if err.get("loc") else ""
        prop = properties.get(name, {})
        if not name or name in retry:
            continue
        retry.append(name)
        kind = str(err.get("type", ""))
        if kind == "missing":
            problems.append(f"`{name}` is required ({_kind(prop)}).")
        elif kind.endswith(("_type", "_parsing")):
            sent = _SENT.get(type(err.get("input")), "")
            got = f", got {_KINDS[sent]}" if sent else ""
            problems.append(f"`{name}` takes {_kind(prop)}{got}.")
        else:  # a constraint on a value of the right type: pydantic's own line
            problems.append(f"`{name}`: {err.get('msg', 'invalid value')}.")
    example = ", ".join(f"{n}={json.dumps(_example(properties.get(n, {})))}" for n in retry)
    return error_reply(
        "invalid_args",
        {
            "error": f"{tool}: " + " ".join(problems),
            "remedy": f"Retry with {example}.",
            "expected_arguments": list(properties),
        },
    )


def clear() -> None:
    """Forget the call's unknown keys and failed validation, once the call has answered."""
    _UNRECOGNIZED.set(None)
    _REJECTED.set(None)
