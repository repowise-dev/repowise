"""Tests for the dependency-name → C4 category classifier."""

from __future__ import annotations

import pytest

from repowise.core.ingestion.external_systems.classifier import (
    classify,
    display_name_for,
    error_reporter,
    postgres_driver,
)


def test_framework_names():
    assert classify("fastapi") == "framework"
    assert classify("next") == "framework"
    assert classify("react") == "framework"


def test_service_names_and_patterns():
    assert classify("stripe") == "service"
    assert classify("@aws-sdk/client-s3") == "service"
    assert classify("@google-cloud/storage") == "service"
    assert classify("boto3") == "service"


def test_tool_names():
    assert classify("eslint") == "tool"
    assert classify("pytest") == "tool"


def test_unknown_defaults_to_library():
    assert classify("some-random-pkg-23") == "library"


def test_classifier_is_case_insensitive():
    assert classify("FastAPI") == "framework"


def test_display_name_strips_scope_and_normalises():
    assert display_name_for("@aws-sdk/client-s3") == "Client S3"
    assert display_name_for("tree-sitter-python") == "Tree Sitter Python"


@pytest.mark.parametrize(
    ("name", "ecosystem", "source"),
    [
        ("sentry-sdk", "pypi", "sentry"),
        ("Sentry_SDK", "pypi", "sentry"),
        ("@sentry/react", "npm", "sentry"),
        ("github.com/getsentry/sentry-go", "go", "sentry"),
        ("io.sentry:sentry-spring-boot-starter-jakarta", "maven", "sentry"),
        ("Sentry.AspNetCore", "nuget", "sentry"),
        ("sentry", "cargo", "sentry"),
        ("sentry", "cmake", "sentry"),
        ("sentry-native", "vcpkg", "sentry"),
        ("sentry-native", "conan", "sentry"),
        ("sentry", "vcpkg", None),
        ("sentry-cli", "conan", None),
        ("sentry_native", "cmake", None),
        ("SentryX", "cmake", None),
        ("opentelemetry-sdk", "pypi", "opentelemetry"),
        ("opentelemetry-instrumentation-flask", "pypi", "opentelemetry"),
        ("@opentelemetry/sdk-node", "npm", "opentelemetry"),
        ("go.opentelemetry.io/otel/sdk", "go", "opentelemetry"),
        ("io.opentelemetry:opentelemetry-exporter-otlp", "maven", "opentelemetry"),
        ("OpenTelemetry.Exporter.OpenTelemetryProtocol", "nuget", "opentelemetry"),
        # API-only packages a library declares, and build tooling: nothing reported.
        ("opentelemetry-api", "pypi", None),
        ("@opentelemetry/api", "npm", None),
        ("go.opentelemetry.io/otel", "go", None),
        ("io.opentelemetry:opentelemetry-api", "maven", None),
        ("OpenTelemetry.Api", "nuget", None),
        ("@sentry/cli", "npm", None),
        ("@sentry/webpack-plugin", "npm", None),
        ("sentry-types", "cargo", None),
        ("@sentry/babel-plugin-component-annotate", "npm", None),
        ("opentelemetry-test-utils", "pypi", None),
        ("io.opentelemetry:opentelemetry-bom", "maven", None),
        ("io.opentelemetry:opentelemetry-sdk-testing", "maven", None),
        (
            "io.opentelemetry.instrumentation:opentelemetry-instrumentation-annotations",
            "maven",
            None,
        ),
        ("io.sentry:sentry-bom", "maven", None),
        ("OpenTelemetry.Exporter.InMemory", "nuget", None),
        ("Sentry.Testing", "nuget", None),
        ("io.opentelemetry:opentelemetry-api-incubator", "maven", None),
        ("opentelemetry-exporter-prometheus", "pypi", None),
        ("go.opentelemetry.io/otel/sdk/metric", "go", None),
        ("OpenTelemetry.Exporter.Prometheus.AspNetCore", "nuget", None),
        # Ruby gems and Composer packages: the SDKs and their framework integrations.
        ("sentry-ruby", "gem", "sentry"),
        ("sentry-rails", "gem", "sentry"),
        ("sentry-sidekiq", "gem", "sentry"),
        ("opentelemetry-sdk", "gem", "opentelemetry"),
        ("opentelemetry-exporter-otlp", "gem", "opentelemetry"),
        ("opentelemetry-instrumentation-rails", "gem", "opentelemetry"),
        ("sentry/sentry", "composer", "sentry"),
        ("sentry/sentry-laravel", "composer", "sentry"),
        ("sentry/sentry-symfony", "composer", "sentry"),
        ("sentry/sdk", "composer", "sentry"),
        ("open-telemetry/sdk", "composer", "opentelemetry"),
        ("open-telemetry/exporter-otlp", "composer", "opentelemetry"),
        ("opentelemetry-api", "gem", None),
        ("opentelemetry-semantic_conventions", "gem", None),
        ("opentelemetry-exporter-prometheus", "gem", None),
        ("sentry", "gem", None),
        ("open-telemetry/api", "composer", None),
        ("open-telemetry/sem-conv", "composer", None),
        # The name in another ecosystem is another package (PyPI's ``sentry`` is the server).
        ("sentry", "pypi", None),
        ("SentryX", "nuget", None),
    ],
)
def test_error_reporters_are_named_per_ecosystem(name, ecosystem, source):
    assert error_reporter(name, ecosystem) == source


@pytest.mark.parametrize(
    ("name", "ecosystem", "found"),
    [
        ("psycopg", "pypi", True),
        ("psycopg2_binary", "pypi", True),
        ("asyncpg", "pypi", True),
        ("pg", "npm", True),
        ("postgres", "npm", True),
        ("github.com/jackc/pgx/v5", "go", True),
        ("github.com/lib/pq", "go", True),
        ("org.postgresql:postgresql", "maven", True),
        ("io.r2dbc:r2dbc-postgresql", "maven", True),
        ("pg", "gem", True),
        ("tokio-postgres", "cargo", True),
        ("Npgsql", "nuget", True),
        ("Npgsql.EntityFrameworkCore.PostgreSQL", "nuget", True),
        ("gorm.io/driver/postgres", "go", True),
        ("deadpool-postgres", "cargo", True),
        ("@neondatabase/serverless", "npm", True),
        ("@supabase/supabase-js", "npm", True),
        ("supabase", "pypi", True),
        # An ORM names no database, and a name means another package elsewhere.
        ("sqlalchemy", "pypi", False),
        ("@prisma/client", "npm", False),
        ("pg", "pypi", False),
        ("pg-mem", "npm", False),
        ("mysql2", "npm", False),
    ],
)
def test_postgres_drivers_are_named_per_ecosystem(name, ecosystem, found):
    assert postgres_driver(name, ecosystem) == ("postgres" if found else None)
