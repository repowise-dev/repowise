"""Anonymous, opt-out CLI telemetry.

Public surface used by the rest of the CLI:

* :func:`record_command_run` — central per-invocation event (called once from
  the root command wrapper in ``main.py``).
* :func:`maybe_show_notice` — the one-time opt-out notice.
* :func:`record` — emit any :class:`TelemetryEvent` (extension point for
  future, richer events).
* :func:`record_plugin_added`, :func:`record_source_synced`,
  :func:`record_provider_configured` — the setup events, closed labels only.

Everything is fail-silent and respects consent; see :mod:`..settings`.
"""

from __future__ import annotations

from typing import Any

from repowise.cli.platform.telemetry.consent import (
    TELEMETRY_DOC_URL,
    maybe_show_notice,
    status_lines,
)
from repowise.cli.platform.telemetry.emitter import record
from repowise.cli.platform.telemetry.events import (
    CommandRunEvent,
    PluginAddedEvent,
    ProviderConfiguredEvent,
    SourceSyncedEvent,
    TelemetryEvent,
    register_event,
    registered_events,
)

__all__ = [
    "TELEMETRY_DOC_URL",
    "CommandRunEvent",
    "TelemetryEvent",
    "add_command_outcome",
    "drain_command_outcome",
    "maybe_show_notice",
    "missing_module_label",
    "record",
    "record_command_run",
    "record_plugin_added",
    "record_provider_configured",
    "record_source_synced",
    "register_event",
    "registered_events",
    "status_lines",
]


#: Anonymous outcome fields a command stashes for THIS invocation's
#: ``command_run`` event. A CLI process runs exactly one command, so a plain
#: module global is sufficient (no contextvar needed); the root wrapper drains
#: it once when it records the event.
_command_outcome: dict[str, Any] = {}


def bucket_count(n: int) -> str:
    """Bucket a count into a coarse, non-identifying range for telemetry.

    Exact file/page counts can help fingerprint a specific repo; buckets give
    the size distribution we actually want without that risk.
    """
    if n <= 0:
        return "0"
    if n < 10:
        return "1-9"
    if n < 100:
        return "10-99"
    if n < 500:
        return "100-499"
    if n < 1000:
        return "500-999"
    if n < 5000:
        return "1k-5k"
    return "5k+"


#: Top-level modules a failed import may name in ``missing_module``: repowise
#: itself, the packages it installs and theirs that the server loads (by import
#: name), and the standard-library modules a broken Python can lack. Anything
#: else is reported as ``other``, so the label never carries a name from the
#: user's own environment. Ceiling: kept by hand; a new dependency missing from
#: it reads as ``other`` until it is added here.
_KNOWN_MODULES = frozenset(
    {
        "repowise",
        "aiosqlite",
        "annotated_types",
        "alembic",
        "anthropic",
        "anyio",
        "apscheduler",
        "asyncpg",
        "certifi",
        "click",
        "cryptography",
        "distro",
        "dotenv",
        "fastapi",
        "fastembed",
        "git",
        "gitdb",
        "google",
        "graspologic",
        "greenlet",
        "h11",
        "httpcore",
        "httpx",
        "httpx_sse",
        "idna",
        "jinja2",
        "jiter",
        "jsonschema",
        "jwt",
        "litellm",
        "markdown_it",
        "markupsafe",
        "mdurl",
        "mcp",
        "multipart",
        "networkx",
        "numpy",
        "openai",
        "packaging",
        "pathspec",
        "pgvector",
        "pydantic",
        "pydantic_core",
        "pydantic_settings",
        "pygments",
        "pywintypes",
        "repowise_grammars",
        "rich",
        "sniffio",
        "sqlalchemy",
        "sqlglot",
        "sse_starlette",
        "starlette",
        "structlog",
        "tenacity",
        "tree_sitter",
        "tree_sitter_language_pack",
        "typing_extensions",
        "typing_inspection",
        "uvicorn",
        "watchdog",
        "win32api",
        "yaml",
        "_cffi_backend",
        "_ctypes",
        "_sqlite3",
        "_ssl",
        "ctypes",
        "sqlite3",
        "ssl",
    }
)


def _module_label(name: str) -> str:
    """*name*'s top-level module when it is a known one, else a fixed label."""
    top = name.split(".", 1)[0]
    if top in _KNOWN_MODULES:
        return top
    return "tree_sitter_grammar" if top.startswith("tree_sitter_") else "other"


def missing_module_label(exc: BaseException | None) -> str | None:
    """The top-level module a failed import names, as a fixed label, or None.

    Walks *exc*, the exceptions it was raised ``from`` and the leaves of an
    exception group (not ``__context__``: an import a command handled earlier
    did not end the run), and labels the first ``ImportError`` that names a module.
    A tree-sitter grammar reads as ``tree_sitter_grammar`` and a module outside
    :data:`_KNOWN_MODULES` as ``other``.
    """
    seen: set[int] = set()
    pending = [exc]
    while pending:
        current = pending.pop(0)
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        name = getattr(current, "name", None) if isinstance(current, ImportError) else None
        if isinstance(name, str) and name:
            return _module_label(name)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        pending.append(current.__cause__)
    return None


def add_command_outcome(**fields: Any) -> None:
    """Attach anonymous outcome fields to this invocation's ``command_run`` event.

    For coarse, non-identifying context a command wants reported alongside the
    generic outcome: bucketed counts, coarse enums, booleans (e.g. an index's
    file-count bucket or configured provider). Same privacy contract as events —
    never pass source, paths, repo/symbol names, or raw values.
    """
    _command_outcome.update(fields)


def drain_command_outcome() -> dict[str, Any]:
    """Return and clear the stashed outcome fields (called once by the wrapper)."""
    outcome = dict(_command_outcome)
    _command_outcome.clear()
    return outcome


def record_command_run(
    command: str,
    *,
    subcommand: str | None = None,
    flags: list[str] | None = None,
    status: str = "ok",
    error_type: str | None = None,
    duration_ms: int = 0,
    extra: dict[str, Any] | None = None,
) -> None:
    """Record a :class:`CommandRunEvent`. Convenience wrapper over :func:`record`."""
    record(
        CommandRunEvent(
            command=command,
            subcommand=subcommand,
            flags=list(flags or []),
            status=status,
            error_type=error_type,
            duration_ms=duration_ms,
            extra=dict(extra or {}),
        )
    )


def record_plugin_added(plugin: str, status: str) -> None:
    """A plugin install ended: *plugin* is its catalog id (any other name goes as ``other``)."""
    record(PluginAddedEvent(plugin=plugin, status=status))


def record_source_synced(source: str, status: str) -> None:
    """One source synced: *status* is its result ``state`` (``stored``, ``refused``, ...)."""
    record(SourceSyncedEvent(source=source, status=status))


def record_provider_configured(provider: str, surface: str) -> None:
    """A model provider was stored for a repo, from *surface* (``config`` or ``init``)."""
    record(ProviderConfiguredEvent(provider=provider, surface=surface))
