"""How a contract id is written for matching. Imports nothing, so reading stored links stays light."""

from __future__ import annotations


def normalize_contract_id(contract_id: str) -> str:
    """Normalize a contract ID for matching.

    - ``http::GET::/Api/Users/`` → ``http::GET::/api/users``
    - ``grpc::PKG.Service/Method`` → ``grpc::pkg.service/Method``
    - ``socket::/Game/State/`` → ``socket::/game/state``
    - ``topic::Orders`` → ``topic::orders``
    - ``data::Orders`` → ``data::orders`` (via the lowercase fallback; table
      quoting/schema rules are applied at extraction time in
      ``extractors.data.names``)
    """
    parts = contract_id.split("::", 2)
    if len(parts) < 2:
        return contract_id.lower()

    ctype = parts[0].lower()

    if ctype == "http" and len(parts) == 3:
        method = parts[1].upper()
        path = parts[2].lower().rstrip("/")
        if not path:
            path = "/"
        return f"http::{method}::{path}"

    if ctype == "grpc" and len(parts) == 2:
        value = parts[1]
        # Split package.Service/Method — lowercase package+service, keep method case
        slash_idx = value.rfind("/")
        if slash_idx >= 0:
            prefix = value[:slash_idx].lower()
            method = value[slash_idx:]  # includes the /
            return f"grpc::{prefix}{method}"
        return f"grpc::{value.lower()}"

    if ctype == "socket" and len(parts) == 2:
        path = parts[1].lower().rstrip("/")
        if not path:
            path = "/"
        return f"socket::{path}"

    if ctype == "topic" and len(parts) == 2:
        return f"topic::{parts[1].lower()}"

    # Package name is case-insensitive, the symbol is not: the lowercase
    # fallback would conflate `Order` with `order`.
    if ctype == "code" and len(parts) == 3:
        return f"code::{parts[1].lower()}::{parts[2]}"

    return contract_id.lower()
