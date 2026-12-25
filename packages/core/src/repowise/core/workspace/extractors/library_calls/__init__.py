"""HTTP calls read from the stored graph: a library call, its URL, and the callers that name it.

It runs beside the text readers of :mod:`..http` and adds what they miss.
"""

from .resolver import (
    LIBRARY_CALLS_CUT_STAT,
    ResolvedCall,
    resolve_library_calls,
    with_resolved_calls,
)

__all__ = [
    "LIBRARY_CALLS_CUT_STAT",
    "ResolvedCall",
    "resolve_library_calls",
    "with_resolved_calls",
]
