"""The edge record call resolution emits for one resolved call site."""

from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

from .models import CallSiteEdgeType, ResolutionOrigin


class InitializerSite(NamedTuple):
    """The called name's byte offset and the explicit initializer selected there."""

    start_byte: int
    symbol_id: str


@dataclass(frozen=True, slots=True)
class ResolvedCall:
    """A call resolved to concrete symbol IDs with a confidence score."""

    caller_id: str  # symbol node ID of the calling function/method
    callee_id: str  # symbol node ID of the called function/method
    confidence: float  # 0.0–1.0
    line: int  # call site line number (for diagnostics)
    origin: ResolutionOrigin  # which strategy produced it
    edge_type: CallSiteEdgeType = "calls"  # carried through from the CallSite
    supplied_props: frozenset[str] | None = None  # prop names supplied in JSX element (None if unknown/spread)
    spawned: bool = False  # carried through from the CallSite
    initializer: InitializerSite | None = None
