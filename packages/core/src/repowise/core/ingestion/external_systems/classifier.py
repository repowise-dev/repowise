"""Heuristic classifier mapping dependency names to C4 categories.

Categories:
    framework — opinionated runtime/HTTP/UI framework (fastapi, next, react,
                django, rails, spring, ...).
    service   — represents an external SaaS / cloud / infra dependency the
                app talks to over the network (stripe, aws-sdk, openai,
                supabase, sentry, ...).
    tool      — build/test/lint/typecheck tooling that wouldn't usually
                appear in an architecture diagram for the running system
                (eslint, vitest, ruff, pytest, mypy, ...).
    library   — default catch-all.

The dictionary is intentionally small and conservative — we'd rather
mis-classify as ``library`` than as ``service`` (a wrong "service" causes
fake boundaries in the C4 diagram). Extend it as we see real repos.
"""

from __future__ import annotations

import re

_FRAMEWORK_NAMES: frozenset[str] = frozenset({
    "fastapi", "django", "flask", "starlette", "tornado", "bottle",
    "next", "nextjs", "react", "vue", "svelte", "nuxt", "remix",
    "astro", "solid-js", "preact", "ember",
    "express", "koa", "hapi", "nestjs", "@nestjs/core",
    "rails", "sinatra", "spring", "spring-boot",
    "rocket", "actix-web", "axum", "warp",
    "gin", "echo", "fiber", "chi",
    "aspnetcore",
    # Composer: keyed by the full ``vendor/name``, which no other ecosystem spells.
    "laravel/framework", "laravel/lumen-framework", "symfony/framework-bundle",
    "slim/slim", "cakephp/cakephp", "yiisoft/yii2",
})

_SERVICE_NAMES: frozenset[str] = frozenset({
    "stripe", "twilio", "sendgrid", "mailgun", "postmark",
    "openai", "anthropic", "cohere", "together",
    "supabase", "@supabase/supabase-js", "firebase", "firebase-admin",
    "redis", "ioredis", "pymongo", "psycopg2", "psycopg", "asyncpg",
    "sqlalchemy", "prisma", "@prisma/client", "drizzle-orm", "typeorm",
    "sentry-sdk", "@sentry/node", "@sentry/nextjs", "posthog-js", "posthog-node",
    "modal",
    # Ruby gems only Ruby publishes under these names.
    "sentry-ruby", "sentry-rails", "sentry-sidekiq", "twilio-ruby",
    # Composer
    "stripe/stripe-php", "sentry/sentry", "sentry/sentry-laravel", "sentry/sentry-symfony",
    "aws/aws-sdk-php", "twilio/sdk", "predis/predis", "mongodb/mongodb",
    "doctrine/orm", "doctrine/dbal",
})

_SERVICE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^@aws-sdk/"),
    re.compile(r"^boto3?$"),
    re.compile(r"^@azure/"),
    re.compile(r"^@google-cloud/"),
    re.compile(r"^google-cloud-"),
)

_TOOL_NAMES: frozenset[str] = frozenset({
    "eslint", "prettier", "typescript", "ts-node", "tsx",
    "vitest", "jest", "mocha", "chai", "cypress", "playwright",
    "webpack", "vite", "rollup", "esbuild", "parcel", "turbopack",
    "ruff", "black", "mypy", "pyright", "pytest", "pytest-asyncio",
    "tox", "nox", "coverage", "pylint", "flake8", "isort",
    "alembic",
    "rspec", "rspec-rails", "rubocop", "rubocop-rails", "simplecov",
    "phpunit/phpunit", "phpstan/phpstan", "squizlabs/php_codesniffer",
    "friendsofphp/php-cs-fixer", "laravel/pint", "pestphp/pest", "mockery/mockery",
})


def classify(name: str) -> str:
    """Return one of: ``framework``, ``service``, ``tool``, ``library``."""
    key = name.lower()
    if key in _FRAMEWORK_NAMES:
        return "framework"
    if key in _SERVICE_NAMES:
        return "service"
    for pat in _SERVICE_PATTERNS:
        if pat.match(key):
            return "service"
    if key in _TOOL_NAMES:
        return "tool"
    return "library"


#: Packages that report a program's errors to a tracker ``evidence add`` reads, per
#: manifest ecosystem, as the parsers name them (Maven and Gradle: ``group:artifact``).
#: Left out: OpenTelemetry's API-only packages, which a library declares and which
#: send nothing by themselves, Sentry's build tooling (CLI, source-map upload
#: plugins), which uploads files and reports no error, BOMs and test helpers, and
#: OpenTelemetry's metrics-only packages (:data:`_METRICS_ONLY`), which carry no exception.
_ERROR_REPORTERS: dict[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    "pypi": (
        ("sentry", re.compile(r"sentry-sdk")),
        (
            "opentelemetry",
            re.compile(r"opentelemetry-(?!api$|semantic-conventions$|proto$|test-utils$).+"),
        ),
    ),
    "npm": (
        (
            "sentry",
            re.compile(
                r"@sentry/(?!cli$|wizard$|types$|utils$|bundler-plugin-core$|.*-plugin(-|$)).+"
            ),
        ),
        (
            "opentelemetry",
            re.compile(r"@opentelemetry/(?!api$|api-logs$|api-events$|semantic-conventions$).+"),
        ),
    ),
    "go": (
        ("sentry", re.compile(r"github\.com/getsentry/sentry-go(/.+)?")),
        ("opentelemetry", re.compile(r"go\.opentelemetry\.io/otel/(sdk|exporters)(/.+)?")),
    ),
    "maven": (
        ("sentry", re.compile(r"io\.sentry:(?!.*-bom$).+")),
        (
            "opentelemetry",
            re.compile(
                r"io\.opentelemetry(\.[a-z.]+)?:"
                r"(?!opentelemetry-api(-.+)?$|opentelemetry-context$|opentelemetry-semconv$"
                r"|.*-bom(-alpha)?$|.*-testing$|.*-annotations$).+"
            ),
        ),
    ),
    "nuget": (
        ("sentry", re.compile(r"sentry(\.(?!testing$).+)?")),
        (
            "opentelemetry",
            re.compile(r"opentelemetry(?!\.api(\..+)?$|\.exporter\.inmemory$)(\..+)?"),
        ),
    ),
    "cargo": (("sentry", re.compile(r"sentry(-(?!types$).+)?")),),
    # sentry-ruby and its Rails, Sidekiq and Resque integrations.
    "gem": (
        ("sentry", re.compile(r"sentry-(?!test-helpers?$).+")),
        (
            "opentelemetry",
            re.compile(
                r"opentelemetry-(?!api$|semantic_conventions$|common$|registry$"
                r"|test-helpers$|helpers-.+$).+"
            ),
        ),
    ),
    # sentry/sentry and its Laravel and Symfony bundles; the sentry/sdk metapackage.
    "composer": (
        ("sentry", re.compile(r"sentry/(sentry|sdk)(-.+)?")),
        (
            "opentelemetry",
            re.compile(r"open-telemetry/(?!api$|sem-conv$|context$|gen-otlp-protobuf$).+"),
        ),
    ),
    # ``find_package(sentry)``: sentry-native, the C and C++ SDK.
    "cmake": (("sentry", re.compile(r"sentry")),),
    "vcpkg": (("sentry", re.compile(r"sentry-native")),),
    "conan": (("sentry", re.compile(r"sentry-native")),),
}


#: OpenTelemetry packages for metrics alone (a Prometheus exporter, a metrics SDK).
_METRICS_ONLY = re.compile(r"prometheus|metric")


def error_reporter(name: str, ecosystem: str) -> str | None:
    """``sentry`` or ``opentelemetry`` when *name*, declared in an *ecosystem*
    manifest, is a package that reports errors there; None otherwise."""
    key = _key(name, ecosystem)
    for source, pattern in _ERROR_REPORTERS.get(ecosystem, ()):
        if pattern.fullmatch(key):
            metrics = source == "opentelemetry" and _METRICS_ONLY.search(key)
            return None if metrics else source
    return None


#: Postgres client drivers per manifest ecosystem, as the parsers name them, and
#: Supabase and PostgREST clients, which reach one over HTTP: a program that
#: declares one talks to a Postgres database. Left out: ORMs and
#: query builders (SQLAlchemy, Prisma, Diesel's sqlx), which say nothing about
#: which database until a URL names it, and no stored fact holds that URL.
_POSTGRES_DRIVERS: dict[str, re.Pattern[str]] = {
    "pypi": re.compile(r"psycopg2?(-binary)?|asyncpg|pg8000|supabase|postgrest"),
    "npm": re.compile(
        r"pg|postgres|pg-promise|@neondatabase/serverless|@vercel/postgres"
        r"|@supabase/(supabase|postgrest)-js"
    ),
    "go": re.compile(r"github\.com/jackc/pgx(/v\d+)?|github\.com/lib/pq|gorm\.io/driver/postgres"),
    "maven": re.compile(r"(org\.postgresql|io\.r2dbc):(r2dbc-)?postgresql"),
    "gem": re.compile(r"pg"),
    "cargo": re.compile(r"(tokio-|deadpool-)?postgres"),
    # Npgsql's Entity Framework provider is how most .NET apps declare it.
    "nuget": re.compile(r"npgsql(\.entityframeworkcore\.postgresql)?"),
}


def postgres_driver(name: str, ecosystem: str) -> str | None:
    """``postgres`` when *name*, declared in an *ecosystem* manifest, is a Postgres
    client driver (:data:`_POSTGRES_DRIVERS`); None otherwise."""
    pattern = _POSTGRES_DRIVERS.get(ecosystem)
    return "postgres" if pattern is not None and pattern.fullmatch(_key(name, ecosystem)) else None


def _key(name: str, ecosystem: str) -> str:
    """*name* as the per-ecosystem patterns match it: lowercase, PyPI's separators folded."""
    key = name.strip().lower()
    return re.sub(r"[-_.]+", "-", key) if ecosystem == "pypi" else key


def display_name_for(name: str) -> str:
    """Best-effort prettifier: strip scope, replace separators, title-case."""
    base = name.split("/")[-1] if name.startswith("@") else name
    base = base.replace("-", " ").replace("_", " ")
    return base.title()
