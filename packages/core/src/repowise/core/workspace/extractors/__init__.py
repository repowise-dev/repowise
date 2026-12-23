"""Contract extractors: HTTP routes, gRPC services, sockets, message topics,
MassTransit message types, database tables, service boundaries."""

from __future__ import annotations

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
