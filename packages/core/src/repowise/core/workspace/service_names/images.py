"""Images that are not a program of the workspace: databases, brokers, tools."""

from __future__ import annotations

STORE = "store"
BROKER = "broker"
TOOL = "tool"

_BY_KIND = {
    STORE: (
        "cassandra clickhouse clickhouse-server elasticsearch influxdb mariadb memcached minio mongo "
        "mongodb mysql mysql-server opensearch pgvector postgis postgres postgresql redis timescaledb "
        "valkey"
    ),
    BROKER: "activemq cp-kafka kafka nats pulsar rabbitmq redpanda zookeeper",
    TOOL: (
        "adminer alertmanager busybox caddy envoy flagd fluentd grafana haproxy heapster jaeger "
        "keycloak kibana kube-state-metrics localstack maildev mailhog mailpit nginx node-exporter "
        "opentelemetry-collector opentelemetry-collector-contrib prometheus traefik zipkin"
    ),
}

#: The tools that serve files: with code of the workspace in them they are its program.
WEB_SERVERS = frozenset({"caddy", "nginx"})

#: Images that start nothing by themselves, so one built from them needs a command.
RUNTIMES = frozenset(
    {
        "alpine",
        "amazoncorretto",
        "bun",
        "debian",
        "eclipse-temurin",
        "golang",
        "node",
        "openjdk",
        "python",
        "ruby",
        "ubuntu",
    }
)

#: An image's last name part to what it is.
IMAGE_KINDS: dict[str, str] = {
    name: kind for kind, names in _BY_KIND.items() for name in names.split()
}
