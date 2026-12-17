"""WCF SOAP contract dialect — parses ServiceContract endpoints and ChannelFactory clients."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import ContractOrigin

from ..base import line_at
from ..calls import code_matches
from ..dialect import build_contract
from ..langs import CSHARP
from .common import build_soap_client_call, declaration_body, soap_contract_id

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

_NAMESPACE_ARG_RE = re.compile(r"""Namespace\s*=\s*["']([^"']+)["']""")

_SERVICE_CONTRACT_RE = re.compile(
    r"\[ServiceContract(?:\((?P<args>[^\]]*)\))?\]\s*(?:public\s+|internal\s+)?(?:interface|class)\s+(?P<name>\w+)"
)
_OPERATION_CONTRACT_RE = re.compile(
    r"\[OperationContract(?:\((?P<args>[^\]]*)\))?\]\s*(?:[A-Za-z0-9_<>[\], ?\s]+)\s+(?P<name>\w+)\s*\("
)

_CHANNEL_FACTORY_RE = re.compile(r"ChannelFactory<(?P<iface>\w+)>")
_FACTORY_DECL_RE = re.compile(
    r"(?:ChannelFactory\s*<\s*(?P<iface1>\w+)\s*>\s+(?P<var1>\w+)|(?P<var2>\w+)\s*=\s*(?:new\s+)?ChannelFactory\s*<\s*(?P<iface2>\w+)\s*>)"
)
_FACTORY_CHANNEL_RE = re.compile(r"(?P<var>\w+)\s*=\s*(?P<factory>\w+)\s*\.\s*CreateChannel\s*\(")
_DIRECT_CHANNEL_RE = re.compile(
    r"(?P<var>\w+)\s*=\s*[^;\n]*ChannelFactory\s*<\s*(?P<iface>\w+)\s*>[^;\n]*\.\s*CreateChannel\s*\("
)
_TYPED_CHANNEL_RE = re.compile(
    r"(?P<iface>[A-Za-z0-9_]+)\s+(?P<var>\w+)\s*=\s*[^;\n]*\.CreateChannel\s*\("
)
_CREATE_CHANNEL_RE = re.compile(r"(?P<var>\w+)\s*=\s*[^;\n]*\.CreateChannel\s*\(")
_CHAINED_CHANNEL_CALL_RE = re.compile(
    r"(?P<receiver>[^;\n{}]*?)\.CreateChannel\s*\([^)]*\)\s*\.\s*(?P<op>\w+)\s*\("
)


def _extract_operation_contracts(
    ctx: ScanContext,
    bounds: tuple[int, int],
    ns: str,
    iface_name: str,
) -> list[Contract]:
    out: list[Contract] = []
    for op_m in _OPERATION_CONTRACT_RE.finditer(ctx.content, *bounds):
        if ctx.in_comment(op_m.start()) or ctx.in_string(op_m.start()):
            continue
        op_name = op_m.group("name")
        op_args = op_m.group("args") or ""
        name_m = re.search(r"""Name\s*=\s*["']([^"']+)["']""", op_args)
        if name_m:
            op_name = name_m.group(1)
        c = build_contract(
            ctx,
            contract_type="soap",
            contract_id=soap_contract_id(ns, op_name),
            role="provider",
            symbol_name=f"{iface_name}.{op_name}",
            origin=ContractOrigin.ROUTE_REGISTRATION,
            line=line_at(ctx.content, op_m.start("name")),
            meta={"namespace": ns, "operation": op_name},
        )
        out.append(c)
    return out


def _extract_providers(ctx: ScanContext) -> tuple[list[Contract], dict[str, str]]:
    out: list[Contract] = []
    contracts_by_iface: dict[str, str] = {}
    for sc_m in code_matches(ctx, _SERVICE_CONTRACT_RE):
        args = sc_m.group("args") or ""
        ns_m = _NAMESPACE_ARG_RE.search(args)
        ns = ns_m.group(1) if ns_m else "http://tempuri.org/"
        iface_name = sc_m.group("name")
        contracts_by_iface[iface_name] = ns
        if bounds := declaration_body(ctx, sc_m.end()):
            out.extend(_extract_operation_contracts(ctx, bounds, ns, iface_name))
    return out, contracts_by_iface


def _resolve_default_ns(ctx: ScanContext, contracts_by_iface: dict[str, str]) -> str:
    if contracts_by_iface:
        return next(iter(contracts_by_iface.values()))
    ns_m = _NAMESPACE_ARG_RE.search(ctx.content)
    if ns_m and not ctx.in_comment(ns_m.start()):
        return ns_m.group(1)
    return "http://tempuri.org/"


_METHOD_BLOCK = re.compile(r"\b(?P<name>\w+)\s*\([^;{}]*\)\s*\{")
_CONTROL_BLOCKS = frozenset(
    {
        "if",
        "else",
        "foreach",
        "for",
        "while",
        "using",
        "switch",
        "catch",
        "lock",
        "fixed",
        "checked",
        "unchecked",
    }
)


def _method_scopes(ctx: ScanContext) -> tuple[tuple[int, int], ...]:
    return tuple(
        bounds
        for match in code_matches(ctx, _METHOD_BLOCK)
        if match["name"] not in _CONTROL_BLOCKS
        and not ctx.in_string(match.start())
        and (bounds := declaration_body(ctx, match.end() - 1)) is not None
    )


class _ChannelScopes:
    def __init__(self, ctx: ScanContext) -> None:
        self.scopes = _method_scopes(ctx)
        self.factories: dict[tuple[int, str], str] = {}
        self.channels: dict[tuple[int, str], str] = {}

    def key(self, name: str, offset: int) -> tuple[int, str]:
        scope = max((start for start, end in self.scopes if start <= offset < end), default=-1)
        return scope, name

    def factory(self, name: str, offset: int) -> str | None:
        return self.factories.get(self.key(name, offset), self.factories.get((-1, name)))


def _collect_factory_vars(ctx: ScanContext, scope: _ChannelScopes) -> None:
    for m in _FACTORY_DECL_RE.finditer(ctx.content):
        if ctx.in_comment(m.start()):
            continue
        var = m.group("var1") or m.group("var2")
        iface = m.group("iface1") or m.group("iface2")
        if var and iface:
            scope.factories[scope.key(var, m.start())] = iface


def _collect_factory_channel_vars(
    ctx: ScanContext,
    scope: _ChannelScopes,
) -> None:
    for m in _DIRECT_CHANNEL_RE.finditer(ctx.content):
        if not ctx.in_comment(m.start()):
            scope.channels[scope.key(m["var"], m.start())] = m["iface"]
    for m in _FACTORY_CHANNEL_RE.finditer(ctx.content):
        if not ctx.in_comment(m.start()):
            var, fac = m.group("var"), m.group("factory")
            if iface := scope.factory(fac, m.start()):
                scope.channels[scope.key(var, m.start())] = iface


def _collect_typed_channels(
    ctx: ScanContext,
    scope: _ChannelScopes,
) -> None:
    for m in _TYPED_CHANNEL_RE.finditer(ctx.content):
        if not ctx.in_comment(m.start()):
            iface, var = m.group("iface"), m.group("var")
            if iface not in ("var", "dynamic"):
                scope.channels.setdefault(scope.key(var, m.start()), iface)


def _apply_lone_interface_fallback(
    ctx: ScanContext,
    scope: _ChannelScopes,
    contracts_by_iface: dict[str, str],
) -> None:
    all_fac_ifaces = set(scope.factories.values()) | set(contracts_by_iface.keys())
    fallback_iface = next(iter(all_fac_ifaces)) if len(all_fac_ifaces) == 1 else None
    if fallback_iface:
        for m in _CREATE_CHANNEL_RE.finditer(ctx.content):
            if not ctx.in_comment(m.start()):
                scope.channels.setdefault(scope.key(m["var"], m.start()), fallback_iface)


def _extract_channel_var_calls(
    ctx: ScanContext,
    iface: str,
    ns: str,
    cv: str,
    block: int,
    scope: _ChannelScopes,
) -> list[Contract]:
    out: list[Contract] = []
    call_re = re.compile(rf"\b{re.escape(cv)}\s*\.\s*(?P<op>\w+)\s*\(")
    for cm in call_re.finditer(ctx.content):
        if ctx.in_comment(cm.start()) or scope.key(cv, cm.start())[0] != block:
            continue
        op_name = cm.group("op")
        out.append(
            build_soap_client_call(
                ctx,
                namespace=ns,
                op_name=op_name,
                symbol_name=f"{iface}.{op_name}",
                offset=cm.start(),
            )
        )
    return out


def _extract_factory_calls(
    ctx: ScanContext,
    contracts_by_iface: dict[str, str],
    default_ns: str,
    scope: _ChannelScopes,
) -> list[Contract]:
    out: list[Contract] = []
    for (block, cv), iface in scope.channels.items():
        ns = contracts_by_iface.get(iface, default_ns)
        out.extend(_extract_channel_var_calls(ctx, iface, ns, cv, block, scope))
    return out


def _resolve_chained_iface(receiver: str, scope: _ChannelScopes, offset: int) -> str | None:
    direct = _CHANNEL_FACTORY_RE.search(receiver)
    if direct:
        return direct.group("iface")
    var = receiver.strip()
    if var.isidentifier():
        return scope.factory(var, offset)
    return None


def _extract_chained_channel_calls(
    ctx: ScanContext,
    contracts_by_iface: dict[str, str],
    default_ns: str,
    scope: _ChannelScopes,
) -> list[Contract]:
    out: list[Contract] = []
    for cm in _CHAINED_CHANNEL_CALL_RE.finditer(ctx.content):
        if ctx.in_comment(cm.start()):
            continue
        iface = _resolve_chained_iface(cm.group("receiver"), scope, cm.start())
        ns = contracts_by_iface.get(iface, default_ns) if iface else default_ns
        op_name = cm.group("op")
        out.append(
            build_soap_client_call(
                ctx,
                namespace=ns,
                op_name=op_name,
                symbol_name=f"{iface}.{op_name}" if iface else f"client.{op_name}",
                offset=cm.start(),
            )
        )
    return out


def _extract_consumers(ctx: ScanContext, contracts_by_iface: dict[str, str]) -> list[Contract]:
    default_ns = _resolve_default_ns(ctx, contracts_by_iface)
    scope = _ChannelScopes(ctx)
    _collect_factory_vars(ctx, scope)
    _collect_factory_channel_vars(ctx, scope)
    _collect_typed_channels(ctx, scope)
    _apply_lone_interface_fallback(ctx, scope, contracts_by_iface)
    out = _extract_factory_calls(ctx, contracts_by_iface, default_ns, scope)
    out.extend(_extract_chained_channel_calls(ctx, contracts_by_iface, default_ns, scope))
    return out


class WcfDialect:
    name = "wcf"
    extensions = CSHARP
    requires = ("System.ServiceModel", "CoreWCF")

    def extract(self, ctx: ScanContext) -> list[Contract]:
        providers, contracts_by_iface = _extract_providers(ctx)
        consumers = _extract_consumers(ctx, contracts_by_iface)
        return providers + consumers
