"""Bounded OpenAPI 3.x provider-schema extraction.

This module deliberately implements only the approved common subset. It reuses
the workspace's shared file walk, never dereferences the network, and refuses a
whole request or response side when a construct cannot be represented faithfully.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import yaml

from repowise.core.config_text import load_json, load_yaml
from repowise.core.workspace.contract_schema import (
    ContractSchema,
    SchemaField,
    SchemaIssue,
)
from repowise.core.workspace.origins import (
    EXTRACTION_LAYER_KEY,
    ContractOrigin,
    origin_confidence,
)

from .base import SourceFile, select_files
from .http.paths import normalize_http_path

OPENAPI_SCHEMA_SOURCE = "openapi"
OPENAPI_COMPARISON_KEY = "openapi-wire-v1"
OPENAPI_EXTRACTION_LAYER = "openapi"
_SPEC_PATH_KEY = "openapi_path"
#: The generated interface an operation's handler implements (``OwnersApi``).
HANDLER_INTERFACE_KEY = "handler_interface"

_EXTENSIONS = frozenset({".json", ".yaml", ".yml"})
_HTTP_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})
_PARAMETER_LOCATIONS = frozenset({"path", "query", "header", "cookie"})
_SUPPORTED_TYPES = frozenset({"object", "array", "string", "integer", "number", "boolean"})
_VERSION_RE = re.compile(r"^3\.(0|1|2)\.\d+(?:[-+].*)?$")
_SUCCESS_STATUS_RE = re.compile(r"^2\d\d$")
_MAX_SCHEMA_DEPTH = 32
_SERVER_VARIABLE_RE = re.compile(r"\{([^{}]+)\}")
_IDENTIFIER_RE = re.compile(r"[A-Za-z_]\w*")

# ``allOf`` is read (see :func:`_merge_all_of`); the others choose between shapes.
_COMPOSITION_KEYS = frozenset({"oneOf", "anyOf", "not"})
_UNSUPPORTED_SCHEMA_KEYS = frozenset(
    {
        "additionalProperties",
        "patternProperties",
        "prefixItems",
        "contains",
        "unevaluatedProperties",
        "unevaluatedItems",
        "if",
        "then",
        "else",
        "dependentSchemas",
        "propertyNames",
        "discriminator",
    }
)
# Keywords that bound a value (``maxLength``, ``pattern``, ``format``...) are
# not listed: a field's name, type, requiredness and nullability are what a
# shape compares, and those keywords change none of them. ``readOnly`` and
# ``writeOnly`` are read: a property marked so is not sent on one side.
_HIDDEN_ON_SIDE = {"request": "readOnly", "response": "writeOnly"}
# What an ``allOf`` member may say besides its properties and leave the merged shape unchanged.
_ANNOTATION_KEYS = frozenset(
    {"title", "description", "example", "examples", "externalDocs", "deprecated", "xml", "default"}
)
# What the schema beside a single-member ``allOf`` adds to that member.
_CARRIED_KEYS = frozenset({"nullable", "readOnly", "writeOnly"})
# Where each property of a merged ``allOf`` was written, kept beside its properties.
_POINTERS_KEY = "$pointers"


class _Refusal(Exception):  # noqa: N818 - domain outcome, not a surfaced error
    def __init__(self, code: str, status: str, pointer: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.status = status
        self.pointer = pointer
        self.detail = detail


def _increment(stats: dict[str, int] | None, key: str, amount: int = 1) -> None:
    if stats is not None:
        stats[key] = stats.get(key, 0) + amount


def _record_reason(stats: dict[str, int] | None, code: str) -> None:
    """Record refusal reasons separately from stable coverage counters."""
    _increment(stats, f"openapi_reason_{code.removeprefix('openapi_')}")


def _pointer_token(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _child_pointer(pointer: str, value: str) -> str:
    return f"{pointer}/{_pointer_token(value)}"


def _is_candidate(rel_path: str) -> bool:
    name = rel_path.rsplit("/", 1)[-1].lower()
    return name in {
        "openapi.json",
        "openapi.yaml",
        "openapi.yml",
        "swagger.json",
        "swagger.yaml",
        "swagger.yml",
    } or any(
        name.endswith(suffix)
        for suffix in (
            ".openapi.json",
            ".openapi.yaml",
            ".openapi.yml",
            ".swagger.json",
            ".swagger.yaml",
            ".swagger.yml",
        )
    )


def _load_document(content: str, suffix: str, rel_path: str) -> Mapping[str, Any]:
    try:
        value = (load_json if suffix == ".json" else load_yaml)(content, rel_path)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise _Refusal("openapi_parse_error", "unresolved", rel_path, str(exc)) from exc
    if not isinstance(value, Mapping):
        raise _Refusal(
            "openapi_document_not_mapping",
            "unresolved",
            rel_path,
            "document root must be a mapping",
        )
    return value


def _lookup_pointer(document: Mapping[str, Any], ref: str, source_pointer: str) -> Any:
    if not ref.startswith("#/"):
        raise _Refusal(
            "openapi_remote_ref",
            "unsupported",
            source_pointer,
            ref,
        )
    current: Any = document
    for encoded in unquote(ref[2:]).split("/"):
        token = encoded.replace("~1", "/").replace("~0", "~")
        if isinstance(current, Mapping) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.isdigit() and int(token) < len(current):
            current = current[int(token)]
        else:
            raise _Refusal(
                "openapi_ref_unresolved",
                "unresolved",
                source_pointer,
                ref,
            )
    return current


def _resolve_object(
    document: Mapping[str, Any],
    value: Any,
    pointer: str,
    seen_refs: frozenset[str] = frozenset(),
    depth: int = 0,
) -> tuple[Mapping[str, Any], str, frozenset[str], int]:
    if depth > _MAX_SCHEMA_DEPTH:
        raise _Refusal("openapi_depth_exceeded", "unresolved", pointer)
    if not isinstance(value, Mapping):
        raise _Refusal("openapi_object_expected", "unresolved", pointer)
    if "$ref" not in value:
        return value, pointer, seen_refs, depth
    if len(value) != 1:
        raise _Refusal("openapi_ref_siblings_unsupported", "unsupported", pointer)
    ref = value.get("$ref")
    if not isinstance(ref, str):
        raise _Refusal("openapi_ref_invalid", "unresolved", pointer)
    if ref in seen_refs:
        raise _Refusal("openapi_ref_cycle", "unresolved", pointer, ref)
    resolved = _lookup_pointer(document, ref, pointer)
    return _resolve_object(document, resolved, ref, seen_refs | {ref}, depth + 1)


def _normalized_type(
    schema: Mapping[str, Any], version_family: str, pointer: str
) -> tuple[str, bool]:
    raw_type = schema.get("type")
    nullable = False
    if isinstance(raw_type, list):
        if version_family == "0":
            raise _Refusal("openapi_type_union_unsupported", "unsupported", pointer)
        if not all(isinstance(item, str) for item in raw_type):
            raise _Refusal("openapi_type_union_invalid", "unresolved", pointer)
        members = list(dict.fromkeys(raw_type))
        concrete = [item for item in members if item != "null"]
        if len(concrete) != 1 or len(concrete) == len(members):
            raise _Refusal("openapi_type_union_unsupported", "unsupported", pointer)
        raw_type = concrete[0]
        nullable = True
    if not isinstance(raw_type, str):
        raise _Refusal("openapi_type_missing", "unresolved", pointer)
    if raw_type not in _SUPPORTED_TYPES:
        raise _Refusal("openapi_type_unsupported", "unsupported", pointer, raw_type)
    if version_family == "0":
        raw_nullable = schema.get("nullable", False)
        if not isinstance(raw_nullable, bool):
            raise _Refusal("openapi_nullable_invalid", "unresolved", pointer)
        nullable = raw_nullable
    elif "nullable" in schema:
        raise _Refusal("openapi_nullable_keyword_unsupported", "unsupported", pointer)
    return raw_type, nullable


def _value_matches_type(value: Any, type_name: str) -> bool:
    if value is None:
        return False
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and (not isinstance(value, float) or math.isfinite(value))
        )
    return False


def _enum_values(
    schema: Mapping[str, Any], type_name: str, nullable: bool, pointer: str
) -> list[Any] | None:
    if "enum" not in schema:
        return None
    raw = schema["enum"]
    if not isinstance(raw, list):
        raise _Refusal("openapi_enum_invalid", "unresolved", pointer)
    if type_name not in {"string", "integer", "number", "boolean"}:
        raise _Refusal("openapi_enum_unsupported", "unsupported", pointer)
    for value in raw:
        if value is None and nullable:
            continue
        if type_name == "number" and isinstance(value, float) and not math.isfinite(value):
            raise _Refusal("openapi_enum_number_non_finite", "unresolved", pointer)
        if not _value_matches_type(value, type_name):
            raise _Refusal("openapi_enum_mixed_types", "unsupported", pointer)
    return list(raw)


def _object_keywords(
    schema: Mapping[str, Any], pointer: str
) -> tuple[Mapping[str, Any], list[str]]:
    """An object schema's ``properties`` and ``required``, checked to name each other."""
    properties = schema.get("properties", {})
    required_names = schema.get("required", [])
    if not isinstance(properties, Mapping):
        raise _Refusal("openapi_properties_invalid", "unresolved", pointer)
    if not isinstance(required_names, list) or not all(
        isinstance(item, str) for item in required_names
    ):
        raise _Refusal("openapi_required_invalid", "unresolved", pointer)
    unknown_required = set(required_names).difference(properties)
    if unknown_required:
        raise _Refusal(
            "openapi_required_property_unresolved",
            "unresolved",
            pointer,
            sorted(unknown_required)[0],
        )
    return properties, required_names


def _object_children(
    document: Mapping[str, Any],
    schema: Mapping[str, Any],
    pointer: str,
    version_family: str,
    seen_refs: frozenset[str],
    depth: int,
    side: str | None,
) -> list[SchemaField]:
    """The fields of an object schema, less those its ``readOnly``/``writeOnly`` keep off *side*."""
    properties, required_names = _object_keywords(schema, pointer)
    hidden = _HIDDEN_ON_SIDE.get(side or "")
    children: list[SchemaField] = []
    for child_name, child_schema in properties.items():
        if not isinstance(child_name, str):
            raise _Refusal("openapi_property_name_invalid", "unresolved", pointer)
        child_pointer = schema.get(_POINTERS_KEY, {}).get(child_name) or _child_pointer(
            _child_pointer(pointer, "properties"), child_name
        )
        if hidden and _marked(document, child_schema, child_pointer, seen_refs, depth, hidden):
            continue
        children.append(
            _parse_schema_node(
                document,
                child_schema,
                name=child_name,
                required=child_name in required_names,
                location=None,
                pointer=child_pointer,
                version_family=version_family,
                seen_refs=seen_refs,
                depth=depth + 1,
                side=side,
            )
        )
    return children


def _marked(
    document: Mapping[str, Any],
    value: Any,
    pointer: str,
    seen_refs: frozenset[str],
    depth: int,
    keyword: str,
) -> bool:
    """Whether the schema at *value* sets *keyword* (``readOnly``), through a ``$ref`` or an ``allOf``."""
    schema, resolved_pointer, seen_refs, depth = _resolve_object(
        document, value, pointer, seen_refs, depth
    )
    if "allOf" in schema:
        schema = _merge_all_of(document, schema, resolved_pointer, seen_refs, depth)
    return schema.get(keyword) is True


def _all_of_members(
    document: Mapping[str, Any],
    schema: Mapping[str, Any],
    pointer: str,
    seen_refs: frozenset[str],
    depth: int,
) -> list[tuple[Mapping[str, Any], str]]:
    """``(schema, pointer)`` of each ``allOf`` member, nested ``allOf`` flattened,
    the schema's own keywords beside ``allOf`` last."""
    members = schema["allOf"]
    all_of_pointer = _child_pointer(pointer, "allOf")
    if not isinstance(members, list) or not members:
        raise _Refusal("openapi_composition_invalid", "unresolved", all_of_pointer)
    out: list[tuple[Mapping[str, Any], str]] = []
    for index, raw in enumerate(members):
        member, member_pointer, member_refs, member_depth = _resolve_object(
            document, raw, _child_pointer(all_of_pointer, str(index)), seen_refs, depth + 1
        )
        if "allOf" in member:
            out.extend(_all_of_members(document, member, member_pointer, member_refs, member_depth))
        else:
            out.append((member, member_pointer))
    out.append(({k: v for k, v in schema.items() if k != "allOf"}, pointer))
    return out


def _merge_all_of(
    document: Mapping[str, Any],
    schema: Mapping[str, Any],
    pointer: str,
    seen_refs: frozenset[str],
    depth: int,
) -> Mapping[str, Any]:
    """One schema with every property and requirement of an ``allOf``'s members.

    The common use composes objects (``Owner`` = ``OwnerFields`` plus an
    ``id``), which a field set represents faithfully as the union. A member
    that is not an object, or two members that define one property
    differently, cannot be, and refuse the side.
    """
    members = _all_of_members(document, schema, pointer, seen_refs, depth)
    own = members[-1][0]
    if len(members) == 2 and not set(own).difference(_ANNOTATION_KEYS | _CARRIED_KEYS):
        # ``allOf: [$ref]`` beside a description, ``nullable`` or ``readOnly``:
        # the one member is the shape, whatever its type.
        merged = dict(members[0][0])
        merged.update({k: v for k, v in own.items() if k in _CARRIED_KEYS})
        return merged
    merged: dict[str, Any] = {"type": "object"}
    properties: dict[str, Any] = {}
    required: list[str] = []
    pointers: dict[str, str] = {}
    for member, member_pointer in members:
        _fold_member(member, member_pointer, merged, properties, required, pointers)
    # Every member's rules hold at once: null passes only if each member lets it.
    # The schema beside `allOf` counts only when it says so itself.
    stated = [m for m, _ in members[:-1]] + ([own] if "nullable" in own else [])
    if all(member.get("nullable") is True for member in stated):
        merged["nullable"] = True
    merged[_POINTERS_KEY] = pointers
    merged["properties"] = properties
    merged["required"] = list(dict.fromkeys(required))
    return merged


def _check_member(member: Mapping[str, Any], pointer: str) -> None:
    """Refuse an ``allOf`` member that is no object, or says what a field union cannot hold.

    Ceiling: a 3.1 member typed ``[object, "null"]`` is not an object here and refuses.
    """
    if member.get("type", "object") != "object":
        raise _Refusal("openapi_composition_unsupported", "unsupported", pointer, "allOf")
    refused = sorted((_COMPOSITION_KEYS | _UNSUPPORTED_SCHEMA_KEYS).intersection(member))
    if refused:
        code = (
            "openapi_composition_unsupported"
            if refused[0] in _COMPOSITION_KEYS
            else "openapi_schema_keyword_unsupported"
        )
        raise _Refusal(code, "unsupported", _child_pointer(pointer, refused[0]), refused[0])
    if not isinstance(member.get("properties", {}), Mapping):
        raise _Refusal("openapi_properties_invalid", "unresolved", pointer)
    names = member.get("required", [])
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise _Refusal("openapi_required_invalid", "unresolved", pointer)


def _fold_properties(
    value: Mapping[str, Any],
    pointer: str,
    properties: dict[str, Any],
    pointers: dict[str, str],
) -> None:
    """Add one member's properties, refusing one another member defines differently."""
    for prop, prop_schema in value.items():
        prop_pointer = _child_pointer(_child_pointer(pointer, "properties"), str(prop))
        if prop in properties and properties[prop] != prop_schema:
            raise _Refusal("openapi_composition_conflict", "unsupported", prop_pointer, str(prop))
        properties[prop] = prop_schema
        pointers.setdefault(str(prop), prop_pointer)


def _fold_member(
    member: Mapping[str, Any],
    pointer: str,
    merged: dict[str, Any],
    properties: dict[str, Any],
    required: list[Any],
    pointers: dict[str, str],
) -> None:
    """Add one ``allOf`` member's properties, requirements and other keywords to *merged*.

    *pointers* records where each property was written, so a refusal inside
    one points at its member.
    """
    _check_member(member, pointer)
    for key, value in member.items():
        if key == "properties":
            _fold_properties(value, pointer, properties, pointers)
        elif key == "required":
            required.extend(value)
        elif key in _HIDDEN_ON_SIDE.values() and value is True:
            merged[key] = True  # one member marking it read-only makes the whole so


def _parse_schema_node(
    document: Mapping[str, Any],
    value: Any,
    *,
    name: str,
    required: bool,
    location: str | None,
    pointer: str,
    version_family: str,
    seen_refs: frozenset[str] = frozenset(),
    depth: int = 0,
    side: str | None = None,
) -> SchemaField:
    schema, resolved_pointer, seen_refs, depth = _resolve_object(
        document, value, pointer, seen_refs, depth
    )
    if "allOf" in schema:
        schema = _merge_all_of(document, schema, resolved_pointer, seen_refs, depth)
    composition = sorted(_COMPOSITION_KEYS.intersection(schema))
    if composition:
        raise _Refusal(
            "openapi_composition_unsupported",
            "unsupported",
            _child_pointer(resolved_pointer, composition[0]),
            composition[0],
        )
    unsupported = sorted(_UNSUPPORTED_SCHEMA_KEYS.intersection(schema))
    if unsupported:
        raise _Refusal(
            "openapi_schema_keyword_unsupported",
            "unsupported",
            _child_pointer(resolved_pointer, unsupported[0]),
            unsupported[0],
        )

    type_name, nullable = _normalized_type(schema, version_family, resolved_pointer)
    enum_values = _enum_values(schema, type_name, nullable, resolved_pointer)
    children: list[SchemaField] = []
    items: SchemaField | None = None

    if type_name == "object":
        children = _object_children(
            document, schema, resolved_pointer, version_family, seen_refs, depth, side
        )
    elif type_name == "array":
        if "items" not in schema:
            raise _Refusal("openapi_array_items_missing", "unresolved", resolved_pointer)
        items = _parse_schema_node(
            document,
            schema["items"],
            name="$items",
            required=True,
            location=None,
            pointer=_child_pointer(resolved_pointer, "items"),
            version_family=version_family,
            seen_refs=seen_refs,
            depth=depth + 1,
            side=side,
        )

    return SchemaField(
        name=name,
        type=type_name,
        required=required,
        nullable=nullable,
        enum_values=enum_values,
        location=location,
        source_pointer=resolved_pointer,
        children=children,
        items=items,
    )


def _parameter_entries(
    document: Mapping[str, Any],
    path_item: Mapping[str, Any],
    operation: Mapping[str, Any],
    pointer: str,
) -> list[tuple[Mapping[str, Any], str]]:
    merged: dict[tuple[str, str], tuple[Mapping[str, Any], str]] = {}
    for owner, owner_pointer in ((path_item, pointer.rsplit("/", 1)[0]), (operation, pointer)):
        raw_parameters = owner.get("parameters", [])
        if not isinstance(raw_parameters, list):
            raise _Refusal("openapi_parameters_invalid", "unresolved", owner_pointer)
        for index, raw in enumerate(raw_parameters):
            item_pointer = _child_pointer(_child_pointer(owner_pointer, "parameters"), str(index))
            parameter, resolved_pointer, _, _ = _resolve_object(document, raw, item_pointer)
            name = parameter.get("name")
            location = parameter.get("in")
            if not isinstance(name, str) or not isinstance(location, str):
                raise _Refusal("openapi_parameter_identity_invalid", "unresolved", resolved_pointer)
            merged[(location, name)] = (parameter, resolved_pointer)
    return list(merged.values())


def _validate_parameter_serialization(
    parameter: Mapping[str, Any], location: str, pointer: str
) -> None:
    """Accept only OpenAPI's default parameter serialization, which we model."""
    default_style = "form" if location in {"query", "cookie"} else "simple"
    style = parameter.get("style", default_style)
    if not isinstance(style, str):
        raise _Refusal("openapi_parameter_style_invalid", "unresolved", pointer)
    if style != default_style:
        raise _Refusal("openapi_parameter_serialization_unsupported", "unsupported", pointer, style)

    default_explode = style == "form"
    explode = parameter.get("explode", default_explode)
    if not isinstance(explode, bool):
        raise _Refusal("openapi_parameter_explode_invalid", "unresolved", pointer)
    if explode != default_explode:
        raise _Refusal(
            "openapi_parameter_serialization_unsupported",
            "unsupported",
            pointer,
            f"explode={str(explode).lower()}",
        )

    allow_reserved = parameter.get("allowReserved", False)
    if not isinstance(allow_reserved, bool):
        raise _Refusal("openapi_parameter_allow_reserved_invalid", "unresolved", pointer)
    if allow_reserved:
        raise _Refusal(
            "openapi_parameter_serialization_unsupported",
            "unsupported",
            pointer,
            "allowReserved=true",
        )


def _parse_param_field(
    document: Mapping[str, Any],
    parameter: Mapping[str, Any],
    parameter_pointer: str,
    version_family: str,
) -> SchemaField:
    location = str(parameter["in"])
    if location not in _PARAMETER_LOCATIONS:
        raise _Refusal(
            "openapi_parameter_location_unsupported",
            "unsupported",
            parameter_pointer,
            location,
        )
    if "content" in parameter:
        raise _Refusal(
            "openapi_parameter_content_unsupported", "unsupported", parameter_pointer
        )
    if "schema" in parameter:
        param_schema = parameter["schema"]
        param_schema_pointer = _child_pointer(parameter_pointer, "schema")
    elif "type" in parameter:
        param_schema = {k: v for k, v in parameter.items() if k in {"type", "items", "enum"}}
        param_schema_pointer = parameter_pointer
    else:
        raise _Refusal("openapi_parameter_schema_missing", "unresolved", parameter_pointer)
    _validate_parameter_serialization(parameter, location, parameter_pointer)
    required = bool(parameter.get("required", False))
    if location == "path" and not required:
        raise _Refusal("openapi_path_parameter_optional", "unresolved", parameter_pointer)
    return _parse_schema_node(
        document,
        param_schema,
        name=str(parameter["name"]),
        required=required,
        location=location,
        pointer=param_schema_pointer,
        version_family=version_family,
    )


def _build_request(
    document: Mapping[str, Any],
    path_item: Mapping[str, Any],
    operation: Mapping[str, Any],
    pointer: str,
    version_family: str,
) -> tuple[list[SchemaField], str | None]:
    fields: list[SchemaField] = []
    body_entry: tuple[Mapping[str, Any], str] | None = None
    for parameter, parameter_pointer in _parameter_entries(document, path_item, operation, pointer):
        location = str(parameter["in"])
        if location == "body":
            if body_entry is not None:
                raise _Refusal("openapi_body_parameter_ambiguous", "unsupported", parameter_pointer)
            body_entry = (parameter, parameter_pointer)
            continue
        fields.append(
            _parse_param_field(document, parameter, parameter_pointer, version_family)
        )

    if body_entry is not None:
        body_param, body_ptr = body_entry
        if "schema" not in body_param:
            raise _Refusal("openapi_request_schema_missing", "unresolved", body_ptr)
        fields.append(
            _parse_schema_node(
                document,
                body_param["schema"],
                name="$body",
                required=bool(body_param.get("required", False)),
                location="body",
                pointer=_child_pointer(body_ptr, "schema"),
                version_family=version_family,
                side="request",
            )
        )
        return fields, "application/json"

    if "requestBody" not in operation:
        return fields, None
    body_pointer = _child_pointer(pointer, "requestBody")
    body, body_pointer, _, _ = _resolve_object(document, operation["requestBody"], body_pointer)
    content = body.get("content")
    if not isinstance(content, Mapping) or not content:
        raise _Refusal("openapi_request_content_missing", "unresolved", body_pointer)
    if "application/json" not in content:
        raise _Refusal("openapi_media_type_unsupported", "unsupported", body_pointer)
    if len(content) != 1:
        raise _Refusal("openapi_media_type_ambiguous", "unsupported", body_pointer)
    media = content["application/json"]
    if not isinstance(media, Mapping) or "schema" not in media:
        raise _Refusal("openapi_request_schema_missing", "unresolved", body_pointer)
    fields.append(
        _parse_schema_node(
            document,
            media["schema"],
            name="$body",
            required=bool(body.get("required", False)),
            location="body",
            pointer=_child_pointer(
                _child_pointer(_child_pointer(body_pointer, "content"), "application/json"),
                "schema",
            ),
            version_family=version_family,
            side="request",
        )
    )
    return fields, "application/json"


def _build_response(
    document: Mapping[str, Any], operation: Mapping[str, Any], pointer: str, version_family: str
) -> tuple[list[SchemaField], str | None, str]:
    responses = operation.get("responses")
    if not isinstance(responses, Mapping):
        raise _Refusal("openapi_responses_missing", "unresolved", pointer)
    successes = [
        (str(code), value)
        for code, value in responses.items()
        if _SUCCESS_STATUS_RE.fullmatch(str(code))
    ]
    if len(successes) != 1:
        code = (
            "openapi_success_response_missing"
            if not successes
            else "openapi_success_response_ambiguous"
        )
        raise _Refusal(code, "unresolved", _child_pointer(pointer, "responses"))
    status_code, raw_response = successes[0]
    response_pointer = _child_pointer(_child_pointer(pointer, "responses"), status_code)
    response, response_pointer, _, _ = _resolve_object(document, raw_response, response_pointer)
    content = response.get("content")
    if isinstance(content, Mapping) and content:
        if "application/json" not in content:
            raise _Refusal("openapi_media_type_unsupported", "unsupported", response_pointer)
        if len(content) != 1:
            raise _Refusal("openapi_media_type_ambiguous", "unsupported", response_pointer)
        media = content["application/json"]
        if not isinstance(media, Mapping) or "schema" not in media:
            raise _Refusal("openapi_response_schema_missing", "unresolved", response_pointer)
        root = _parse_schema_node(
            document,
            media["schema"],
            name="$response",
            required=True,
            location="body",
            pointer=_child_pointer(
                _child_pointer(_child_pointer(response_pointer, "content"), "application/json"),
                "schema",
            ),
            version_family=version_family,
            side="response",
        )
        return [root], "application/json", status_code
    if "schema" in response:
        root = _parse_schema_node(
            document,
            response["schema"],
            name="$response",
            required=True,
            location="body",
            pointer=_child_pointer(response_pointer, "schema"),
            version_family=version_family,
            side="response",
        )
        return [root], "application/json", status_code
    if status_code == "204":
        return [], None, status_code  # No Content: an empty response is the whole shape
    raise _Refusal("openapi_response_content_missing", "unresolved", response_pointer)


def _capture_side(
    side: str,
    builder: Callable[[], tuple[list[SchemaField], ...]],
    stats: dict[str, int] | None,
) -> tuple[tuple[Any, ...], str, list[SchemaIssue]]:
    try:
        result = builder()
    except _Refusal as exc:
        _increment(stats, f"openapi_{side}_{exc.status}")
        _record_reason(stats, exc.code)
        issue = SchemaIssue(exc.code, side, exc.pointer, exc.detail)
        return ([],), exc.status, [issue]
    _increment(stats, f"openapi_{side}_complete")
    return result, "complete", []


def _handler(operation: Mapping[str, Any]) -> dict[str, str]:
    """``{"handler": operationId}`` when the operation names one fit to be a method name.

    Generated server stubs (openapi-generator's Spring, ASP.NET and others)
    declare each operation as a method named after its ``operationId``, which
    the hand-written controller implements. The spec carries no code, so the
    name is how the route reaches the method serving it. The binder takes it
    when one symbol in the repo has that name, or one in a file importing the
    interface the generator names after the operation's tag (``OwnersApi``).
    """
    operation_id = operation.get("operationId")
    if not isinstance(operation_id, str) or not _IDENTIFIER_RE.fullmatch(operation_id):
        return {}
    out = {"handler": operation_id}
    tags = operation.get("tags")
    if isinstance(tags, list) and tags and isinstance(tags[0], str):
        # The generators name the interface after the first tag: `pet-v2` is `PetV2Api`.
        words = [w for w in re.split(r"[^A-Za-z0-9]+", tags[0]) if w]
        if words:
            out[HANDLER_INTERFACE_KEY] = "".join(w[0].upper() + w[1:] for w in words) + "Api"
    return out


def _operation_contract(
    document: Mapping[str, Any],
    version: str,
    version_family: str,
    rel_path: str,
    repo_alias: str,
    raw_path: str,
    effective_path: str,
    method: str,
    path_item: Mapping[str, Any],
    operation: Mapping[str, Any],
    stats: dict[str, int] | None,
) -> Any:
    from repowise.core.workspace.contracts import Contract

    operation_pointer = f"#/paths/{_pointer_token(raw_path)}/{method}"
    request_result, request_state, request_issues = _capture_side(
        "request",
        lambda: _build_request(document, path_item, operation, operation_pointer, version_family),
        stats,
    )
    response_result, response_state, response_issues = _capture_side(
        "response",
        lambda: _build_response(document, operation, operation_pointer, version_family),
        stats,
    )
    request_fields = request_result[0]
    request_media_type = request_result[1] if len(request_result) > 1 else None
    response_fields = response_result[0]
    response_media_type = response_result[1] if len(response_result) > 1 else None
    response_status_code = response_result[2] if len(response_result) > 2 else None
    normalized_path = normalize_http_path(effective_path)
    return Contract(
        repo=repo_alias,
        contract_id=f"http::{method.upper()}::{normalized_path}",
        contract_type="http",
        role="provider",
        file_path=rel_path,
        symbol_name=f"openapi:{method.upper()} {effective_path}",
        confidence=origin_confidence(ContractOrigin.IDL),
        origin=ContractOrigin.IDL,
        meta={
            EXTRACTION_LAYER_KEY: OPENAPI_EXTRACTION_LAYER,
            "openapi_version": version,
            "schema_source_file": rel_path,
            "schema_operation_pointer": operation_pointer,
            # The path as ``paths`` spells it, kept when a base path prefixes it.
            **({_SPEC_PATH_KEY: raw_path} if effective_path != raw_path else {}),
            **_handler(operation),
        },
        schema=ContractSchema(
            source=OPENAPI_SCHEMA_SOURCE,
            request_fields=request_fields,
            response_fields=response_fields,
            source_version=version,
            comparison_key=OPENAPI_COMPARISON_KEY,
            comparison_ready=True,
            request_state=request_state,
            response_state=response_state,
            request_media_type=request_media_type,
            response_media_type=response_media_type,
            response_status_code=response_status_code,
            issues=request_issues + response_issues,
        ),
    )


def _server_url(url: str, variables: Any) -> str | None:
    """*url* with each ``{variable}`` set to its default, ``None`` when one has none."""
    for name in _SERVER_VARIABLE_RE.findall(url):
        spec = variables.get(name) if isinstance(variables, Mapping) else None
        default = spec.get("default") if isinstance(spec, Mapping) else None
        if isinstance(default, bool) or not isinstance(default, (str, int, float)):
            return None  # YAML reads `default: 9966` as a number
        url = url.replace("{" + name + "}", str(default))
    return url


def _server_path(server: Any) -> str | None:
    """The path of one ``servers`` entry's URL, its variables set to their defaults.

    ``http://localhost:9966/petclinic/api`` serves ``/petclinic/api``; a URL
    with no path, or a relative one, serves from the root (``""``). ``None``
    when the entry has no URL or a variable without a default.
    """
    if not isinstance(server, Mapping) or not isinstance(server.get("url"), str):
        return None
    url = _server_url(server["url"], server.get("variables"))
    if url is None:
        return None
    try:
        path = urlsplit(url).path if "://" in url or url.startswith("//") else url
    except ValueError:  # a placeholder host: ``https://[your-domain]/api``
        return None
    return "/" + path.strip("/") if path.startswith("/") and path.strip("/") else ""


def _servers_base_path(servers: Any, stats: dict[str, int] | None) -> str:
    """The path every document-level server serves under, ``""`` for the root.

    OpenAPI 3 puts the base path in ``servers[].url``, where Swagger 2 had
    ``basePath``; each path in ``paths`` is relative to it. Servers that
    disagree (``/v1`` in one, ``/v2`` in another) leave the paths at the root
    and count a reason, rather than pick one. Ceiling: a ``servers`` list on
    a path item or operation is not read.
    """
    if not isinstance(servers, list) or not servers:
        return ""
    paths = {_server_path(server) for server in servers}
    if len(paths) != 1 or None in paths:
        _record_reason(stats, "openapi_servers_base_ambiguous")
        return ""
    return paths.pop() or ""


class OpenApiExtractor:
    """Extract HTTP provider contracts and wire shapes from OpenAPI 3.x files."""

    @classmethod
    def source_extensions(cls) -> frozenset[str]:
        return _EXTENSIONS

    def extract(
        self,
        repo_path: Path,
        repo_alias: str = "",
        exclude: Callable[[str], bool] | None = None,
        files: Sequence[SourceFile] | None = None,
        stats: dict[str, int] | None = None,
    ) -> list[Any]:
        contracts: list[Any] = []
        for rel_path, suffix, content in select_files(repo_path, _EXTENSIONS, exclude, files):
            if not _is_candidate(rel_path):
                continue
            _increment(stats, "openapi_documents")
            try:
                document = _load_document(content, suffix, rel_path)
                version = document.get("openapi")
                is_swagger_2 = False
                if isinstance(version, str):
                    match = _VERSION_RE.fullmatch(version)
                    if match is None:
                        raise _Refusal(
                            "openapi_version_unsupported",
                            "unsupported",
                            f"{rel_path}#/openapi",
                            str(version),
                        )
                    version_family = match.group(1)
                else:
                    raw_swagger = document.get("swagger")
                    if raw_swagger is not None and str(raw_swagger) == "2.0":
                        version = "2.0"
                        version_family = "0"
                        is_swagger_2 = True
                    else:
                        pointer_key = "swagger" if "swagger" in document else "openapi"
                        val = raw_swagger if "swagger" in document else (version or "missing")
                        raise _Refusal(
                            "openapi_version_unsupported",
                            "unsupported",
                            f"{rel_path}#/{pointer_key}",
                            str(val),
                        )
                paths = document.get("paths")
                if not isinstance(paths, Mapping):
                    raise _Refusal("openapi_paths_missing", "unresolved", f"{rel_path}#/paths")
            except _Refusal as exc:
                _increment(stats, "openapi_documents_unresolved")
                _record_reason(stats, exc.code)
                continue

            _increment(stats, "openapi_documents_parsed")
            if is_swagger_2:
                raw_base = document.get("basePath")
                base_path = (
                    "/" + raw_base.strip("/")
                    if isinstance(raw_base, str) and raw_base.strip("/")
                    else ""
                )
            else:
                base_path = _servers_base_path(document.get("servers"), stats)

            for raw_path, raw_path_item in paths.items():
                if not isinstance(raw_path, str) or not raw_path.startswith("/"):
                    _record_reason(stats, "openapi_path_unsupported")
                    continue
                path_pointer = f"#/paths/{_pointer_token(raw_path)}"
                try:
                    path_item, _, _, _ = _resolve_object(document, raw_path_item, path_pointer)
                except _Refusal as exc:
                    _record_reason(stats, exc.code)
                    continue
                effective_path = f"{base_path}{raw_path}"
                for method, raw_operation in path_item.items():
                    method_text = str(method).lower()
                    if method_text not in _HTTP_METHODS:
                        continue
                    if not isinstance(raw_operation, Mapping):
                        _record_reason(stats, "openapi_operation_invalid")
                        continue
                    contracts.append(
                        _operation_contract(
                            document,
                            version,
                            version_family,
                            rel_path,
                            repo_alias,
                            raw_path,
                            effective_path,
                            method_text,
                            path_item,
                            raw_operation,
                            stats,
                        )
                    )
                    _increment(stats, "openapi_operations")
        _increment(stats, "openapi_providers", len(contracts))
        return contracts


def _code_routes(
    providers: Mapping[tuple[str, str], list[Any]],
    repo: str,
    normalized_id: str,
    spec_path: str | None,
) -> list[Any]:
    """The code routes an operation describes: by its served path, else by a shorter tail of it.

    A code route may be declared without part of the server's base path,
    which a framework setting adds at run time: under ``/petclinic/api`` the
    controller says ``/api/owners`` and the servlet context path adds
    ``/petclinic``. Each tail down to the path ``paths`` spells is tried,
    longest first.
    """
    targets = providers.get((repo, normalized_id), [])
    if targets or not spec_path:
        return targets
    _, method, served = normalized_id.split("::", 2)
    segments = [s for s in served.split("/") if s]
    shortest = len([s for s in normalize_http_path(spec_path).split("/") if s])
    for keep in range(len(segments) - 1, shortest - 1, -1):
        tail = segments[len(segments) - keep :]  # `keep` 0 is the root, `/`
        targets = providers.get((repo, f"http::{method}::/" + "/".join(tail)), [])
        if targets:
            return targets
    return []


def merge_openapi_providers(contracts: list[Any], stats: dict[str, int]) -> list[Any]:
    """Attach each unambiguous spec schema to one matching code provider."""
    from repowise.core.workspace.contracts import normalize_contract_id

    def spec_key(contract: Any) -> tuple[str, str | None, str]:
        return (contract.repo, contract.service, normalize_contract_id(contract.contract_id))

    def route_key(contract: Any) -> tuple[str, str]:
        return (contract.repo, normalize_contract_id(contract.contract_id))

    source_rows: list[Any] = []
    spec_groups: dict[tuple[str, str | None, str], list[Any]] = defaultdict(list)
    for contract in contracts:
        if contract.schema is not None and contract.schema.source == OPENAPI_SCHEMA_SOURCE:
            spec_groups[spec_key(contract)].append(contract)
        else:
            source_rows.append(contract)

    providers: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for contract in source_rows:
        if contract.role == "provider" and contract.contract_type == "http":
            providers[route_key(contract)].append(contract)

    retained_specs: list[Any] = []
    for group_key, rows in spec_groups.items():
        selected = rows[0]
        if len(rows) > 1:
            _increment(stats, "openapi_duplicate_operation", len(rows) - 1)
            shapes = {json.dumps(row.schema.to_dict(), sort_keys=True) for row in rows}
            if len(shapes) > 1:
                selected.schema = ContractSchema(
                    source=OPENAPI_SCHEMA_SOURCE,
                    source_version=selected.schema.source_version,
                    comparison_key=OPENAPI_COMPARISON_KEY,
                    comparison_ready=True,
                    request_state="unresolved",
                    response_state="unresolved",
                    issues=[
                        SchemaIssue(
                            "openapi_duplicate_operation_conflict",
                            "both",
                            str(selected.meta.get("schema_operation_pointer", "")),
                        )
                    ],
                )
                _record_reason(stats, "openapi_duplicate_operation_conflict")

        repo, service, normalized_id = group_key
        targets = _code_routes(providers, repo, normalized_id, selected.meta.get(_SPEC_PATH_KEY))
        if service is not None:
            targets = [target for target in targets if target.service == service]
        if not targets:
            retained_specs.append(selected)
            _increment(stats, "openapi_spec_only_providers")
            continue
        if len(targets) > 1:
            retained_specs.append(selected)
            _record_reason(stats, "openapi_provider_ambiguous")
            continue
        target = targets[0]
        if target.schema is not None:
            retained_specs.append(selected)
            _record_reason(stats, "openapi_existing_schema_conflict")
            continue
        target.schema = selected.schema
        target.meta["schema_source_file"] = selected.file_path
        target.meta["schema_operation_pointer"] = selected.meta.get("schema_operation_pointer", "")
        target.meta["openapi_version"] = selected.meta.get("openapi_version", "")
        _increment(stats, "openapi_schemas_merged")
    return source_rows + retained_specs


__all__ = [
    "OPENAPI_COMPARISON_KEY",
    "OPENAPI_SCHEMA_SOURCE",
    "OpenApiExtractor",
    "merge_openapi_providers",
]
