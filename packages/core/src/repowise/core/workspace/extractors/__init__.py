"""Contract extractors: HTTP routes, gRPC services, sockets, message topics,
MassTransit message types, database tables.

The names load on first use: a reader of one dialect's helper does not build every other one."""

from __future__ import annotations

from typing import TYPE_CHECKING

from repowise.core.lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .data import DataExtractor, normalize_table_name
    from .grpc import GrpcExtractor
    from .http import HttpExtractor, HttpRouteExtractor, normalize_http_path
    from .masstransit import MassTransitExtractor, build_message_type_index
    from .openapi import OpenApiExtractor, merge_openapi_providers
    from .socket import SocketExtractor
    from .topic import TopicExtractor

__all__ = [
    "DataExtractor",
    "GrpcExtractor",
    "HttpExtractor",
    "HttpRouteExtractor",
    "MassTransitExtractor",
    "OpenApiExtractor",
    "SocketExtractor",
    "TopicExtractor",
    "build_message_type_index",
    "merge_openapi_providers",
    "normalize_http_path",
    "normalize_table_name",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "DataExtractor": ".data",
        "GrpcExtractor": ".grpc",
        "HttpExtractor": ".http",
        "HttpRouteExtractor": ".http",
        "MassTransitExtractor": ".masstransit",
        "OpenApiExtractor": ".openapi",
        "SocketExtractor": ".socket",
        "TopicExtractor": ".topic",
        "build_message_type_index": ".masstransit",
        "merge_openapi_providers": ".openapi",
        "normalize_http_path": ".http",
        "normalize_table_name": ".data",
    },
    globals(),
)
