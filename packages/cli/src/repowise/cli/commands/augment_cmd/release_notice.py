"""The newer-release line a person sees when a Claude Code session starts.

The MCP server names a newer release to the agent (``newer_release``), and
agents rarely pass it on: the installs it reaches upgrade about half as often
as those `repowise doctor` tells directly. Claude Code shows a hook's
``systemMessage`` to the person, so the SessionStart hook says it there.

Decided the way every other surface decides it: the latest version the shared
PyPI check cached in ``~/.repowise/update-check.json`` (written by the CLI
advisory and the MCP server's poller), newer than the running version. The hook
never goes to the network; with no cache it says nothing. Shown at most once a
day for a given release, so a person who starts many sessions is not nagged.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

#: How long one shown release stays quiet before the hook names it again.
_QUIET_S = 24 * 3600

#: Which release the hook last named, and when. Beside the shared PyPI cache,
#: which the CLI rewrites whole.
_STAMP_NAME = "update-notice-session.json"


def _home() -> Path:
    return Path.home() / ".repowise"


def _newer_cached_release(current: str) -> str | None:
    """The cached latest release when it is newer than *current*, else None."""
    from repowise.core.inventory.versions import is_newer_version

    try:
        cached = json.loads((_home() / "update-check.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    latest = cached.get("latest_version") if isinstance(cached, dict) else None
    if not isinstance(latest, str) or not is_newer_version(latest, current):
        return None
    return latest


def _claim(latest: str) -> bool:
    """Whether this session names *latest*: not when it was named in the last day."""
    stamp = _home() / _STAMP_NAME
    try:
        seen = json.loads(stamp.read_text(encoding="utf-8"))
        if (
            isinstance(seen, dict)
            and seen.get("version") == latest
            and 0 <= time.time() - float(seen.get("at", 0)) < _QUIET_S
        ):
            return False
    except (OSError, ValueError, TypeError):
        pass
    try:
        stamp.write_text(json.dumps({"version": latest, "at": time.time()}), encoding="utf-8")
    except OSError:
        # Unwritable home: say nothing rather than repeat it every session.
        return False
    return True


def release_notice() -> str | None:
    """The line to show the person, or None. Never raises."""
    try:
        from repowise.core.platform.telemetry import update_check_disabled

        if update_check_disabled():
            return None
        from repowise.cli import __version__

        latest = _newer_cached_release(__version__)
        if latest is None or not _claim(latest):
            return None
        # Only on the way to showing it: the upgrade module is slow to import.
        from repowise.core.upgrade.release import running_upgrade_command

        command = running_upgrade_command()
    except Exception:
        return None
    try:
        from repowise.cli.platform import telemetry

        telemetry.add_command_outcome(update_notice_shown=True)
    except Exception:
        pass
    return (
        f"repowise {latest} is available (you have {__version__}). "
        f"Upgrade: {command}, then restart your MCP client."
    )
