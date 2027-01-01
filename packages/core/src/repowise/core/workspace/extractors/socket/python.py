"""Python socket endpoints: FastAPI websocket routes.

A route sits under its router's ``APIRouter(prefix=...)``. Ceiling: an
``include_router(prefix=...)`` mount is not composed.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..http.fastapi import router_bindings
from ..http.mounts import compose_prefix
from ..langs import PYTHON
from ..strings import Arg
from .dialect import SocketCall, SocketDialect, path_identity

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..base import ScanContext

_DEFAULT_ROUTER_NAMES = ("app", "router")


class FastApiSocketDialect(SocketDialect):
    def normalizer(
        self, ctx: ScanContext, call: SocketCall, m: re.Match[str]
    ) -> Callable[[str], str | None] | None:
        prefixes = router_bindings(ctx, None, "APIRouter|FastAPI")
        router = m.group("router")
        if router not in prefixes and router.lower() not in _DEFAULT_ROUTER_NAMES:
            return None
        prefix = prefixes.get(router, "")
        return lambda path: path_identity(compose_prefix(prefix, path))


PYTHON_SOCKETS = FastApiSocketDialect(
    name="python-sockets",
    calls=(
        SocketCall(
            head=re.compile(r"@(?P<router>\w+)\.websocket\s*\(", re.IGNORECASE),
            role="provider",
            transport="fastapi-websocket",
            label="@app.websocket",
            extensions=PYTHON,
            name=Arg(keys=("path",), pos=0),
            requires=("websocket", "Websocket", "WebSocket"),
        ),
    ),
)

__all__ = ["PYTHON_SOCKETS"]
