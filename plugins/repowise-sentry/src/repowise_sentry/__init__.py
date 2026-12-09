"""Production errors from Sentry: the ``evidence-source`` named ``sentry``,
and the commits Sentry says resolved one: the ``issue-source`` of the same name.

Each sync reads, per configured project and environment, the unresolved
issues seen since the previous sync (explicit ``start`` and ``end``, most
frequent first, capped), their counts in that window, and each issue's latest
event in that environment as its sample. It hands repowise one
``sentry-issues`` export per project and environment, empty or not, and
repowise's own reader joins each sample's frames to the function that raised
it. The plugin never joins, stores or logs anything, never reads the
checkout, and sends the token only to the instance the user exported.

The issue source (``fixes.py``) links each commit in the defect window that
Sentry records as resolving an error, so it counts as a fix. Same settings,
same token.

Settings: the token is a secret (the environment or the git-ignored
``.repowise/.env``) and the instance URL a destination (the process environment
only); the rest live in ``.repowise/config.yaml`` under
``plugins.sentry``. README.md has the token to create and the commands.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import fields
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from repowise.core.evidence.sources import (
    SourceBatch,
    SourceNotDue,
    SourceRefused,
    SourceRequest,
    evidence_sources,
)
from repowise.core.issues import IssueLink, IssueNote, IssueRequest, issue_sources
from repowise.core.settings.plugins import plugin_setting, register_settings

from .api import SCOPES, SentryApi
from .export import (
    NotDueError,
    budget_bytes,
    encode_cursor,
    export_bytes,
    iso,
    issue_bytes,
    issue_row,
    window,
)
from .fixes import resolved_links

TOKEN = plugin_setting(
    "sentry",
    "token",
    "str",
    None,
    f"Sentry internal integration or personal token with {SCOPES} (README: the token to create).",
    secret=True,
)
ORG = plugin_setting("sentry", "org", "str", None, "Sentry organization slug.")
PROJECTS = plugin_setting(
    "sentry", "projects", "list", None, "Sentry project slugs whose errors this repository raises."
)
ENVIRONMENTS = plugin_setting(
    "sentry", "environments", "list", ["production"], "Sentry environments to read."
)
BASE_URL = plugin_setting(
    "sentry",
    "base_url",
    "str",
    "https://sentry.io",
    "Sentry instance the token is sent to: https://sentry.io, https://de.sentry.io or a "
    "self-hosted URL. Read from the process environment only.",
    destination=True,
)
RUNTIME_ROOT = plugin_setting(
    "sentry",
    "runtime_root",
    "str",
    "",
    "Directory the code ran from in production (/app), when stack paths are absolute; "
    "empty reads them against the checkout.",
)
MAX_GROUPS = plugin_setting(
    "sentry",
    "max_groups",
    "int",
    500,
    "Most issues a sync reads per project and environment, most frequent first.",
    minimum=1,
    maximum=500,
)

SETTINGS = (TOKEN, ORG, PROJECTS, ENVIRONMENTS, BASE_URL, RUNTIME_ROOT, MAX_GROUPS)
_LOOPBACK = ("localhost", "127.0.0.1", "::1")
_SLUG = re.compile(r"[A-Za-z0-9._-]+")


class SentrySource:
    """Reads Sentry's issues and their latest events for the window since the last sync."""

    name = "sentry"
    kinds = ("error_event",)
    settings = SETTINGS

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        # A test passes httpx.MockTransport; repowise uses the network.
        self._transport = transport

    def fetch(self, request: SourceRequest) -> Iterator[SourceBatch]:
        settings = request.settings
        token = _token(request.credentials)
        base_url, instance = _instance(str(settings.get(BASE_URL.key) or BASE_URL.default))
        org = str(settings.get(ORG.key) or "").strip()
        projects = _names(settings.get(PROJECTS.key))
        environments = _names(settings.get(ENVIRONMENTS.key, ENVIRONMENTS.default))
        if not org or not projects or not environments:
            raise SourceRefused(
                "set plugins.sentry.org, plugins.sentry.projects and plugins.sentry.environments"
            )
        _check_slugs(org, projects)
        try:
            start, end = window(request.cursor, request.since, request.until, datetime.now(UTC))
        except NotDueError as exc:
            # Not a failure: the cursor stays, so the next sync reads the longer window.
            raise SourceNotDue(str(exc), due_at=exc.due) from None
        cap = int(settings.get(MAX_GROUPS.key) or MAX_GROUPS.default)
        extra = _runtime_root(settings.get(RUNTIME_ROOT.key))
        api = SentryApi(
            base_url,
            token,
            token_name=TOKEN.key,
            transport=self._transport,
            deadline=request.deadline,
        )
        pairs = [(p, e) for p in projects for e in environments]
        try:
            for i, (project, environment) in enumerate(pairs):
                data = _project_export(api, instance, org, project, environment, start, end, cap)
                yield SourceBatch(
                    kind="error_event",
                    workload=f"sentry:{instance}/{org}/{project}",
                    workload_class=None,
                    commit=None,
                    environment=environment,
                    measured_at=end,
                    data=data,
                    format="sentry-issues",
                    # Only the window's last batch moves the cursor, so a sync that
                    # stops part way reads the whole window again.
                    next_cursor=encode_cursor(end) if i == len(pairs) - 1 else None,
                    **extra,
                )
        finally:
            api.close()


class SentryFixes:
    """Links the commits Sentry records as resolving an error issue (see ``fixes.py``)."""

    name = "sentry"
    settings = (TOKEN, ORG, PROJECTS, BASE_URL)
    #: Only add links: Sentry forgets old issues, but their fixes stay fixes.
    keeps_links = True

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def fetch(self, request: IssueRequest) -> Iterator[IssueLink | IssueNote]:
        settings = request.settings or {}
        token = _token(request.credentials)
        base_url, _ = _instance(str(settings.get(BASE_URL.key) or BASE_URL.default))
        org = str(settings.get(ORG.key) or "").strip()
        projects = _names(settings.get(PROJECTS.key))
        if not org or not projects:
            raise SourceRefused("set plugins.sentry.org and plugins.sentry.projects")
        _check_slugs(org, projects)
        api = SentryApi(
            base_url,
            token,
            token_name=TOKEN.key,
            transport=self._transport,
            deadline=request.deadline,
        )
        try:
            yield from resolved_links(
                api, org, projects, request.commits, _issue_url(base_url, org)
            )
        finally:
            api.close()


def _issue_url(base_url: str, org: str) -> str:
    """Where the instance shows an issue, up to its id; https only, else no link.

    Built from the instance URL, which only the environment sets, and the
    checked org slug: nothing from Sentry's answers or the checkout.
    """
    parts = urlsplit(base_url)
    if parts.scheme != "https" or not parts.hostname:
        return ""
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    host = host if parts.port is None else f"{host}:{parts.port}"
    return f"https://{host}{parts.path.rstrip('/')}/organizations/{org}/issues/"


def _project_export(
    api: SentryApi,
    instance: str,
    org: str,
    project: str,
    environment: str,
    start: datetime,
    end: datetime,
    cap: int,
) -> bytes:
    """One project and environment's issues over the window, as ``sentry-issues`` bytes."""
    params = {
        "project": api.project_id(org, project),
        "environment": environment,
        # Explicit bounds; statsPeriod would override them, so it is never sent.
        "start": iso(start),
        "end": iso(end),
        "query": "is:unresolved",
        "sort": "freq",
        # No histogram; the window's counts stay (collapsing "stats" drops them).
        "groupStatsPeriod": "",
        "collapse": ["lifetime", "unhandled"],
    }
    issues, left_out = api.issues(org, params, cap)
    rows: list[dict[str, Any]] = []
    room = budget_bytes()
    for n, issue in enumerate(issues):
        row = issue_row(
            issue, api.latest_event(org, str(issue["id"]), environment, iso(start), iso(end))
        )
        room -= issue_bytes(row)
        if room < 0:
            # Most frequent first, so the least frequent are the ones left out.
            left_out += len(issues) - n
            break
        rows.append(row)
    return export_bytes(
        instance=instance,
        org=org,
        project=project,
        environment=environment,
        start=start,
        end=end,
        issues=rows,
        truncated=left_out,
    )


def _token(credentials: Any) -> str:
    token = str((credentials or {}).get(TOKEN.key) or "").strip()
    if not token:
        raise SourceRefused(f"{TOKEN.key} is not set: export a Sentry token with {SCOPES}")
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if token.startswith("sntrys_"):
        raise SourceRefused(
            f"{TOKEN.key} is an organization auth token, which only carries org:ci and cannot "
            f"read issues. Create an internal integration (or a personal token) with {SCOPES}."
        )
    return token


def _instance(base_url: str) -> tuple[str, str]:
    """``(base URL, instance)``: an https URL (http only on this machine) and its host, lowercased.

    The instance keeps a port only when it is not the scheme's default, as the
    export's ``instance`` does.
    """
    parts = urlsplit(base_url.strip())
    host = (parts.hostname or "").lower()
    if (
        not host
        or parts.scheme not in ("https", "http")
        or (parts.scheme == "http" and host not in _LOOPBACK)
    ):
        raise SourceRefused(
            f"{BASE_URL.key} must be an https URL such as https://sentry.io, since the token "
            "is sent there."
        )
    if parts.username is not None or parts.password is not None:
        # The HTTP client would send them in place of the token.
        raise SourceRefused(
            f"{BASE_URL.key} must not hold a user or password; the token is enough."
        )
    default = 443 if parts.scheme == "https" else 80
    instance = host if parts.port in (None, default) else f"{host}:{parts.port}"
    return f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/"), instance


def _check_slugs(org: str, projects: list[str]) -> None:
    """Refuse a slug that is not one, so it never reaches another API path."""
    for slug in (org, *projects):
        if not _SLUG.fullmatch(slug) or set(slug) <= {"."}:
            raise SourceRefused(
                f"{slug!r} is not a Sentry slug; plugins.sentry.org and plugins.sentry.projects "
                "take slugs such as acme and api."
            )


def _names(value: Any) -> list[str]:
    items = [value] if isinstance(value, str) else list(value or ())
    # In order, once each: a name listed twice is still one run per window.
    return list(dict.fromkeys(s for s in (str(v).strip() for v in items) if s))


def _runtime_root(value: Any) -> dict[str, Any]:
    """The batch field that carries the runtime root, when one is set."""
    root = str(value or "").strip()
    if not root:
        return {}
    if "runtime_root" not in {f.name for f in fields(SourceBatch)}:
        raise SourceRefused(
            "this repowise does not take plugins.sentry.runtime_root; upgrade repowise"
        )
    return {"runtime_root": root}


def register() -> None:
    register_settings(*SETTINGS)
    evidence_sources.register(SentrySource.name, SentrySource())
    issue_sources.register(SentryFixes.name, SentryFixes())


# The oldest plugin API this plugin works with; `repowise plugins` shows the current one.
MIN_PLUGIN_API_VERSION = 1

__all__ = [
    "BASE_URL",
    "ENVIRONMENTS",
    "MAX_GROUPS",
    "ORG",
    "PROJECTS",
    "RUNTIME_ROOT",
    "SETTINGS",
    "TOKEN",
    "SentryFixes",
    "SentrySource",
    "register",
]
