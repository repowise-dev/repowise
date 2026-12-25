"""Images that are not a program of the workspace: databases, brokers, tools."""

from __future__ import annotations

STORE = "store"
BROKER = "broker"
TOOL = "tool"
#: What a store or a broker holds.
DATABASE = "database"
CACHE = "cache"
SEARCH = "search"
QUEUE = "queue"

_DATABASES = (
    "cassandra clickhouse clickhouse-server influxdb mariadb mongo mongodb mysql mysql-server "
    "postgres postgresql"
)
_CACHES = "memcached redis valkey"
_SEARCH = "elasticsearch opensearch"
_QUEUES = "activemq cp-kafka kafka nats pulsar rabbitmq redpanda"

_BY_KIND = {
    STORE: f"{_DATABASES} {_CACHES} {_SEARCH} minio",
    BROKER: f"{_QUEUES} zookeeper",
    TOOL: (
        "alertmanager busybox envoy flagd fluentd grafana heapster jaeger kibana kube-state-metrics "
        "maildev nginx node-exporter opentelemetry-collector opentelemetry-collector-contrib "
        "prometheus traefik zipkin"
    ),
}

#: An image's last name part to what it is.
IMAGE_KINDS: dict[str, str] = {
    name: kind for kind, names in _BY_KIND.items() for name in names.split()
}

#: A store or broker to what it holds. One that is not here (``minio``) holds something else.
HOLDS: dict[str, str] = {
    name: kind
    for kind, names in (
        (DATABASE, _DATABASES),
        (CACHE, _CACHES),
        (SEARCH, _SEARCH),
        (QUEUE, _QUEUES),
    )
    for name in names.split()
}
