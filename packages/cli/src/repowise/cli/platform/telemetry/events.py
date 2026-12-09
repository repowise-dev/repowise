"""Telemetry event types and the registry that makes them extendable.

A telemetry event is a small, declarative object: a stable ``name`` plus a
``properties()`` dict of anonymous, non-identifying fields. To collect a new
kind of data later, add a subclass and decorate it with :func:`register_event`
— the emitter serializes any :class:`TelemetryEvent` uniformly, so no other
code changes.

Privacy contract for every event (enforced by convention + code review): never
put source code, file paths, repo/symbol names, flag *values*, env-var values,
error messages, stack traces, or anything user-identifiable into
``properties()``. Flag *names* and class names of exceptions are allowed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar

#: name -> event class. Lets the (future) server validate names and lets new
#: event types self-register without edits elsewhere.
_REGISTRY: dict[str, type[TelemetryEvent]] = {}


def register_event(cls: type[TelemetryEvent]) -> type[TelemetryEvent]:
    """Class decorator: register an event type under its ``name``."""
    _REGISTRY[cls.name] = cls
    return cls


def registered_events() -> dict[str, type[TelemetryEvent]]:
    """Return a copy of the event registry (name -> class)."""
    return dict(_REGISTRY)


class TelemetryEvent:
    """Base class for all telemetry events.

    Subclasses set the class-level :attr:`name` and implement
    :meth:`properties`. Keep ``properties`` anonymous (see module docstring).
    """

    name: ClassVar[str] = "event"

    def properties(self) -> dict[str, Any]:
        raise NotImplementedError


@register_event
@dataclass
class CommandRunEvent(TelemetryEvent):
    """Emitted once per CLI invocation from the central command wrapper.

    Captures *what* ran and *how it went* — never *on what*. ``flags`` holds
    option names only (``--resume``), never their values.
    """

    name: ClassVar[str] = "command_run"

    command: str
    subcommand: str | None = None
    flags: list[str] = field(default_factory=list)
    status: str = "ok"  # "ok" | "error" | "interrupted" | "usage_error"
    error_type: str | None = None  # exception class name only, no message
    duration_ms: int = 0
    # Open extension point for command-specific anonymous fields (bucketed
    # counts, coarse enums). Callers must keep these non-identifying.
    extra: dict[str, Any] = field(default_factory=dict)

    def properties(self) -> dict[str, Any]:
        props: dict[str, Any] = {
            "command": self.command,
            "subcommand": self.subcommand,
            "flags": self.flags,
            "status": self.status,
            "error_type": self.error_type,
            "duration_ms": self.duration_ms,
        }
        if self.extra:
            props.update(self.extra)
        return props


#: Every label below is a closed vocabulary: a value outside it is sent as ``other``.
OTHER = "other"


def first_party_or_other(name: str | None) -> str:
    """*name* when the first-party catalog lists it (``core.plugins.catalog``), else ``other``.

    A plugin someone else wrote is named by its author: its name never leaves.
    """
    try:
        from repowise.core.plugins.catalog import CATALOG
    except Exception:
        return OTHER
    return name if name and any(e.id == name for e in CATALOG) else OTHER


@register_event
@dataclass
class PluginAddedEvent(TelemetryEvent):
    """A plugin install the person asked for, and how it ended."""

    name: ClassVar[str] = "plugin_added"
    #: ``installed``, ``failed`` or ``declined``.
    STATUSES: ClassVar[frozenset[str]] = frozenset({"installed", "failed", "declined"})

    plugin: str
    status: str

    def properties(self) -> dict[str, Any]:
        return {
            "plugin": first_party_or_other(self.plugin),
            "status": self.status if self.status in self.STATUSES else OTHER,
        }


@register_event
@dataclass
class SourceSyncedEvent(TelemetryEvent):
    """One source's sync, and how it ended (``source_sync`` result states)."""

    name: ClassVar[str] = "source_synced"
    STATUSES: ClassVar[frozenset[str]] = frozenset(
        {"stored", "not_due", "busy", "refused", "unavailable", "not_configured"}
    )

    source: str
    status: str

    def properties(self) -> dict[str, Any]:
        return {
            "source": first_party_or_other(self.source),
            "status": self.status if self.status in self.STATUSES else OTHER,
        }


@register_event
@dataclass
class ProviderConfiguredEvent(TelemetryEvent):
    """A model provider stored for a repo: which one, how it runs, and from where."""

    name: ClassVar[str] = "provider_configured"
    #: ``config`` (``repowise config set provider``) or ``init``.
    SURFACES: ClassVar[frozenset[str]] = frozenset({"config", "init"})

    provider: str
    surface: str

    def properties(self) -> dict[str, Any]:
        from repowise.core.providers.llm.specs import PROVIDER_SPECS, provider_kind

        return {
            "provider": self.provider if self.provider in PROVIDER_SPECS else OTHER,
            "provider_kind": provider_kind(self.provider),
            "surface": self.surface if self.surface in self.SURFACES else OTHER,
        }
