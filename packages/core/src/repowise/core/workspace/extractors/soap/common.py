"""Shared helpers for SOAP contract extraction."""

from __future__ import annotations

from typing import TYPE_CHECKING

from repowise.core.workspace.origins import ContractOrigin

from ..base import line_at
from ..dialect import build_contract

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext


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
