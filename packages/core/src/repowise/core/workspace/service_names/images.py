"""Images that are not a program of the workspace: databases, brokers, tools."""

from __future__ import annotations

STORE = "store"
BROKER = "broker"
TOOL = "tool"

_BY_KIND = {
    STORE: (
        "cassandra clickhouse clickhouse-server elasticsearch influxdb mariadb memcached minio mongo "
        "mongodb mysql mysql-server opensearch postgres postgresql redis valkey"
    ),
    BROKER: "activemq cp-kafka kafka nats pulsar rabbitmq redpanda zookeeper",
    TOOL: (
        "alertmanager busybox caddy envoy flagd fluentd grafana heapster jaeger kibana kube-state-metrics "
        "maildev nginx node-exporter opentelemetry-collector opentelemetry-collector-contrib "
        "prometheus traefik zipkin"
    ),
}

#: An image's last name part to what it is.
IMAGE_KINDS: dict[str, str] = {
    name: kind for kind, names in _BY_KIND.items() for name in names.split()
}
