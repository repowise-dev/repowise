"""Protobuf IDL gRPC provider dialect.

Parses ``.proto`` service/rpc declarations into provider contracts, over the
file with its comments and strings blanked: nothing here is read out of a
string, and one may hold ``/*`` or a brace (``get: "/v1/{name=users/*}"``). A
brace-depth counter then finds where each block ends.

Beyond service/method identity, this dialect also recovers the **message field
shape** of each rpc's request and response (name, type, field number, label) and
attaches it as a :class:`~repowise.core.workspace.contract_schema.ContractSchema`
so the breaking-change guard can diff field-level changes (a removed or retyped
field, a reused field number). Message parsing reuses the same brace-depth walk
as service parsing — no new parser.
"""

from __future__ import annotations

import posixpath
import re
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, NamedTuple

from repowise.core.workspace.contract_schema import ContractSchema, SchemaField
from repowise.core.workspace.origins import ContractOrigin

from ..dialect import build_contract
from ..langs import PROTO

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext


_BRACE_RE = re.compile(r"[{}]")


class ProtoMethod(NamedTuple):
    """One ``rpc`` declaration: method name + request/response message types."""

    name: str
    request_type: str
    response_type: str


def _extract_blocks(code: str, keyword: str) -> list[tuple[str, str]]:
    """Extract ``(name, body)`` pairs for every ``<keyword> Name { ... }`` block.

    Shared by service and message parsing. *code* has its comments and strings
    blanked, so every brace left is a real one. A block that does not close is
    left out.
    """
    results: list[tuple[str, str]] = []
    for header in re.finditer(rf"\b{keyword}\s+(\w+)\s*\{{", code):
        depth = 1
        for brace in _BRACE_RE.finditer(code, header.end()):
            depth += 1 if brace.group() == "{" else -1
            if depth == 0:
                results.append((header.group(1), code[header.end() : brace.start()]))
                break
    return results


def _extract_service_blocks(code: str) -> list[tuple[str, str]]:
    """Extract ``(service_name, body)`` pairs from masked ``.proto`` source."""
    return _extract_blocks(code, "service")


#: A scalar/typed field: ``[label] <type> <name> = <number>;``. The type allows
#: dotted/qualified names (``foo.Bar``). Not line-anchored — multiple fields can
#: share a line. ``map<...>`` fields are matched separately so the ``<...>``
#: doesn't confuse the type capture.
_FIELD_RE = re.compile(
    r"(?:(repeated|optional|required)\s+)?([\w.]+)\s+(\w+)\s*=\s*(\d+)\s*;",
)
_MAP_FIELD_RE = re.compile(
    r"map\s*<[^>]+>\s+(\w+)\s*=\s*(\d+)\s*;",
)

#: Innermost nested ``message``/``enum`` block — removed so a parent message's
#: field scan never absorbs a nested type's fields. ``oneof`` is unwrapped (its
#: members ARE the message's fields) by :data:`_ONEOF_RE`.
_NESTED_BLOCK_RE = re.compile(r"\b(?:message|enum)\s+\w+\s*\{[^{}]*\}")
_ONEOF_RE = re.compile(r"\boneof\s+\w+\s*\{([^{}]*)\}")
#: A field's options: ``[deprecated = true]``, ``[(rules).int32 = { gte: 0 }]``.
_OPTIONS_RE = re.compile(r"\[[^;]*\](?=\s*;)")


def _flatten_message_body(body: str) -> str:
    """Drop field options and nested message/enum blocks, unwrap oneof groups.

    Leaves a flat body whose remaining ``;``-terminated statements are exactly
    the message's own fields (including oneof members), so the field regex never
    misattributes a nested type's fields or trips over block braces.
    """
    body = _OPTIONS_RE.sub("", body)
    prev = ""
    while prev != body:
        prev = body
        body = _NESTED_BLOCK_RE.sub(" ", body)
        body = _ONEOF_RE.sub(lambda m: f" {m.group(1)} ", body)
    return body


def _parse_message_fields(body: str) -> list[SchemaField]:
    """Parse the field declarations of a message body (excluding nested types)."""
    body = _flatten_message_body(body)
    fields: list[SchemaField] = []
    seen: set[str] = set()
    for m in _FIELD_RE.finditer(body):
        label, ftype, name, number = m.group(1), m.group(2), m.group(3), m.group(4)
        if name in seen:
            continue
        seen.add(name)
        fields.append(
            SchemaField(
                name=name,
                type=ftype,
                required=label == "required",
                number=int(number),
                repeated=label == "repeated",
            )
        )
    for m in _MAP_FIELD_RE.finditer(body):
        name, number = m.group(1), m.group(2)
        if name in seen:
            continue
        seen.add(name)
        fields.append(SchemaField(name=name, type="map", number=int(number)))
    return fields


def _parse_messages(code: str) -> dict[str, list[SchemaField]]:
    """Map every top-level/nested message name to its parsed fields."""
    messages: dict[str, list[SchemaField]] = {}
    for name, body in _extract_blocks(code, "message"):
        messages[name] = _parse_message_fields(body)
    return messages


def _short_type(type_name: str) -> str:
    """Reduce a possibly-qualified message type to its bare name for lookup."""
    return type_name.rsplit(".", 1)[-1]


def _parse_rpcs(body: str) -> list[ProtoMethod]:
    """Parse ``rpc Name (Req) returns (Res);`` declarations in a service body."""
    rpc_re = re.compile(
        r"rpc\s+(\w+)\s*\(\s*(?:stream\s+)?([\w.]+)\s*\)\s*"
        r"returns\s*\(\s*(?:stream\s+)?([\w.]+)\s*\)",
    )
    methods: list[ProtoMethod] = []
    for m in rpc_re.finditer(body):
        methods.append(
            ProtoMethod(name=m.group(1), request_type=m.group(2), response_type=m.group(3))
        )
    return methods


class _ParsedService(NamedTuple):
    name: str
    full_path: str
    methods: list[ProtoMethod]


def _parse_proto_file(
    code: str,
) -> tuple[str, list[_ParsedService], dict[str, list[SchemaField]]]:
    """Parse masked proto source, returning ``(package, services, messages)``."""
    pkg_match = re.search(r"^\s*package\s+([\w.]+)\s*;", code, re.MULTILINE)
    package = pkg_match.group(1) if pkg_match else ""

    messages = _parse_messages(code)

    services: list[_ParsedService] = []
    for svc_name, body in _extract_service_blocks(code):
        full_path = f"{package}.{svc_name}" if package else svc_name
        services.append(_ParsedService(svc_name, full_path, _parse_rpcs(body)))

    return package, services, messages


#: MSBuild projects, whose ``<Protobuf>`` items say which side a proto generates.
_PROJECT_FILES = frozenset({".csproj", ".fsproj", ".vbproj"})
_PROTOBUF_ITEM_RE = re.compile(r"<Protobuf\b([^>]*)>", re.IGNORECASE)
_ITEM_PATH_RE = re.compile(r"""\b(?:Include|Update)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_GRPC_SERVICES_RE = re.compile(r"""\bGrpcServices\s*=\s*["'](\w+)["']""", re.IGNORECASE)


def client_only_protos(project_rel_path: str, content: str) -> list[str]:
    """Repo-relative path patterns of the protos a project compiles without a server.

    ``<Protobuf Include="x.proto" GrpcServices="Client" />`` (or ``None``)
    generates a client stub or messages only, so the project serves nothing
    that proto declares. A path outside the repo is kept as written and
    matches nothing.
    """
    base = posixpath.dirname(project_rel_path)
    out: list[str] = []
    content = re.sub(r"<!--.*?-->", "", content, flags=re.DOTALL)
    for item in _PROTOBUF_ITEM_RE.finditer(content):
        attrs = item.group(1)
        side = _GRPC_SERVICES_RE.search(attrs)
        path = _ITEM_PATH_RE.search(attrs)
        if side is None or path is None or side.group(1).lower() not in ("client", "none"):
            continue
        out.append(posixpath.normpath(posixpath.join(base, path.group(1).replace("\\", "/"))))
    return out


class _ProtoPass:
    """One repo's protos, less those a project file compiles as client-only."""

    def __init__(self, dialect: ProtoDialect) -> None:
        self._dialect = dialect
        self._found: list[Contract] = []
        self._client_only: list[str] = []

    def scan(self, ctx: ScanContext) -> None:
        if ctx.suffix in _PROJECT_FILES:
            self._client_only.extend(client_only_protos(ctx.rel_path, ctx.content))
        else:
            self._found.extend(self._dialect.extract(ctx))

    def finish(self) -> list[Contract]:
        patterns = self._client_only
        return [
            c
            for c in self._found
            if not any(fnmatchcase(c.file_path.lower(), p.lower()) for p in patterns)
        ]


class ProtoDialect:
    name = "proto"
    extensions = PROTO | _PROJECT_FILES
    #: A proto provides through a ``service`` block; a project file names the
    #: client side with ``GrpcServices``.
    requires = ("service", "GrpcServices")

    def repo_pass(self) -> _ProtoPass:
        return _ProtoPass(self)

    def extract(self, ctx: ScanContext) -> list[Contract]:
        if ctx.suffix not in PROTO:
            return []
        package, services, messages = _parse_proto_file(ctx._mask(strings=True) or "")
        out: list[Contract] = []
        for svc in services:
            for method in svc.methods:
                contract = build_contract(
                    ctx,
                    contract_type="grpc",
                    contract_id=f"grpc::{svc.full_path}/{method.name}",
                    role="provider",
                    symbol_name=f"{svc.full_path}/{method.name}",
                    origin=ContractOrigin.IDL,
                    meta={
                        "package": package,
                        "service": svc.name,
                        "method": method.name,
                        "source": "proto",
                    },
                    line=None,
                )
                schema = ContractSchema(
                    source="proto",
                    request_fields=messages.get(_short_type(method.request_type), []),
                    response_fields=messages.get(_short_type(method.response_type), []),
                )
                if not schema.is_empty:
                    contract.schema = schema
                out.append(contract)
        return out
