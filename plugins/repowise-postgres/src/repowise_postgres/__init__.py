"""Production statement statistics from a Postgres database: the ``evidence-source`` named ``postgres``.

Each sync reads ``pg_stat_statements`` once, read-only, through a role that
may only read statistics, and stores the statements that ran since the
previous sync as a production ``statement_stats`` run. That run is stored the
way ``repowise evidence add`` stores a ``pg_stat_statements`` export, so the
statement join, its next steps and the measured view read it unchanged.

Settings: the URL is a secret (``REPOWISE_PLUGIN_POSTGRES_URL``, read from the
environment or the git-ignored ``.repowise/.env``); the rest live in ``.repowise/config.yaml`` under
``plugins.postgres``. README.md has the role to create and the commands.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from repowise.core.evidence.sources import (
    SourceBatch,
    SourceNotDue,
    SourceRefused,
    SourceRequest,
    SourceUnavailable,
    evidence_sources,
)
from repowise.core.settings.plugins import plugin_setting, register_settings

URL = plugin_setting(
    "postgres",
    "url",
    "str",
    None,
    "Connection URL of a role that may only read statistics (README: the role to create).",
    secret=True,
)
WORKLOAD = plugin_setting(
    "postgres", "workload", "str", "prod db", "Workload name the statement runs are stored under."
)
ROLE = plugin_setting(
    "postgres",
    "role",
    "str",
    "",
    "Only the statements this database role ran (the application's role); empty reads every role.",
)
MIN_WINDOW_HOURS = plugin_setting(
    "postgres",
    "min_window_hours",
    "float",
    12.0,
    "Shortest window a sync stores; a sync sooner than this after the last one stores nothing.",
    minimum=0,
)
ALLOW_INSECURE = plugin_setting(
    "postgres",
    "allow_insecure",
    "bool",
    False,
    "Allow a remote database without TLS. Leave off unless the network is trusted.",
)

SETTINGS = (URL, WORKLOAD, ROLE, MIN_WINDOW_HOURS, ALLOW_INSECURE)


class StatementSource:
    """Reads ``pg_stat_statements`` and stores the window since the last sync."""

    name = "postgres"
    kinds = ("statement_stats",)
    settings = SETTINGS

    def __init__(self, connect: Any = None) -> None:
        # A test passes a fake connection; repowise uses psycopg.
        self._connect = connect

    def fetch(self, request: SourceRequest) -> Iterator[SourceBatch]:
        from .window import NotDueError, build_window, decode_cursor, encode_cursor

        settings = request.settings
        snapshot = self._read(request)
        try:
            window = build_window(
                snapshot,
                decode_cursor(request.cursor),
                float(settings.get(MIN_WINDOW_HOURS.key, MIN_WINDOW_HOURS.default)),
            )
        except NotDueError as exc:
            # Not a failure: the cursor stays, so the next sync stores the longer window.
            raise SourceNotDue(str(exc), due_at=exc.due) from None
        yield SourceBatch(
            kind="statement_stats",
            workload=str(settings.get(WORKLOAD.key) or WORKLOAD.default),
            workload_class=None,
            commit=None,
            measured_at=window.end,
            entries=window.entries,
            document={
                "tool": {"name": "pg_stat_statements"},
                "window": {
                    "start": window.start.isoformat() if window.start else None,
                    "end": window.end.isoformat(),
                },
            },
            next_cursor=encode_cursor(snapshot),
            note=window.note,
        )

    def _read(self, request: SourceRequest) -> Any:
        """One read of the counters, with every driver failure as the seam's own."""
        from .snapshot import classify, connection_params, psycopg_connect, read_only, read_snapshot

        url = (request.credentials or {}).get(URL.key)
        if not url:
            raise SourceRefused(
                f"{URL.key} is not set. Save the read-only role's URL with "
                f"`repowise config set-secret {URL.key}`."
            )
        settings = request.settings
        params = connection_params(url, bool(settings.get(ALLOW_INSECURE.key, False)))
        role = (settings.get(ROLE.key) or "").strip() or None
        try:
            with read_only(self._connect or psycopg_connect, params) as cur:
                return read_snapshot(cur, role)
        except (SourceRefused, SourceUnavailable):
            raise
        except Exception as exc:
            failure = classify(exc, url)
            if failure is exc:
                raise
            raise failure from None


def register() -> None:
    register_settings(*SETTINGS)
    evidence_sources.register(StatementSource.name, StatementSource())


# The oldest plugin API this plugin works with; `repowise plugins` shows the current one.
MIN_PLUGIN_API_VERSION = 1
