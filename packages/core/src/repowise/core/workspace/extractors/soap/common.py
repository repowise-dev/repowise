"""Shared helpers for SOAP contract extraction."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import ContractOrigin

from ..base import line_at
from ..dialect import build_contract

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext


_BRACE = re.compile(r"[{}]")


def declaration_body(ctx: ScanContext, start: int) -> tuple[int, int] | None:
    """Bounds of a declaration body, ignoring braces in comments and strings."""
    opening = depth = 0
    for brace in _BRACE.finditer(ctx.content, start):
        offset = brace.start()
        if ctx.in_comment(offset) or ctx.in_string(offset):
            continue
        if brace[0] == "{":
            if depth == 0:
                opening = offset
            depth += 1
        else:
            depth -= 1
            if depth <= 0:
                return (opening, offset) if depth == 0 else None
    return None


def soap_contract_id(namespace: str, operation: str) -> str:
    """Canonical SOAP contract ID: ``soap::<namespace>/<operation>`` lower-cased."""
    ns = namespace.rstrip("/")
    op = operation.strip("/").lower()
    return f"soap::{ns}/{op}".lower()


def build_soap_client_call(
    ctx: ScanContext,
    *,
    namespace: str,
    op_name: str,
    symbol_name: str,
    offset: int,
) -> Contract:
    """Build a SOAP consumer Contract for a client operation call."""
    return build_contract(
        ctx,
        contract_type="soap",
        contract_id=soap_contract_id(namespace, op_name),
        role="consumer",
        symbol_name=symbol_name,
        origin=ContractOrigin.CLIENT_CALL,
        line=line_at(ctx.content, offset),
        meta={"namespace": namespace, "operation": op_name},
    )
