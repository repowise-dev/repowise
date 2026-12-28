"""HTTP route contract extraction.

Scans source files for route handler declarations (providers) and HTTP client
calls (consumers). Each framework / client library is an independent *dialect*
module registered in :data:`PROVIDER_DIALECTS` / :data:`CONSUMER_DIALECTS`; the
:class:`HttpExtractor` orchestrator owns only the file walk and dispatch. Adding
a framework means dropping one dialect module and appending it to a registry —
no orchestrator edits. HTTP keeps its own orchestrator rather than the shared
:class:`..dialect.DialectExtractor` because it runs two passes the others do
not: router mounts collected across files, and the index-backed routes and
client calls. Each dialect still runs through :func:`..dialect.run_dialect`,
the one gate and comment check every contract type shares.

The names load on first use: a reader of ``.paths`` does not build every dialect.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from repowise.core.lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .extractor import (
        CONSUMER_DIALECTS,
        PROVIDER_DIALECTS,
        HttpExtractor,
        HttpRouteExtractor,
    )
    from .paths import normalize_http_path

__all__ = [
    "CONSUMER_DIALECTS",
    "PROVIDER_DIALECTS",
    "HttpExtractor",
    "HttpRouteExtractor",
    "normalize_http_path",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "CONSUMER_DIALECTS": ".extractor",
        "PROVIDER_DIALECTS": ".extractor",
        "HttpExtractor": ".extractor",
        "HttpRouteExtractor": ".extractor",
        "normalize_http_path": ".paths",
    },
    globals(),
)
