"""Best-effort check for whether the installed ``repowise`` CLI is stale.

This is intentionally conservative:

* Current version comes from :data:`repowise.cli.__version__`.
* Latest version is fetched from the PyPI JSON endpoint via the already-bundled
  ``httpx`` with a short timeout.
* An install-method-appropriate upgrade *command* is suggested, but never run.

Network failures are swallowed — callers (e.g. ``repowise doctor``) must keep
working when PyPI is unreachable. This module never raises and never invokes a
package manager.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# Version comparison and the PyPI fetch are defined once in core (the server
# shares them too). Re-exported here so existing ``repowise.cli.update_check``
# importers keep working.
from repowise.core.upgrade.release import (
    DEFAULT_TTL_HOURS,
    fetch_latest_version,
    is_newer_version,
)

__all__ = [
    "DEFAULT_TTL_HOURS",
    "UpdateCheck",
    "get_cli_update_check",
    "get_cli_update_check_cached",
    "is_newer_version",
    "path_fix",
    "suggest_update_command",
    "windows_upgrade_caveat",
]


@dataclass(frozen=True)
class UpdateCheck:
    """Result of a CLI update check.

    ``update_available`` is ``None`` when the latest version could not be
    determined (network error, parse failure) so callers can distinguish
    "up to date" from "unknown".
    """

    current_version: str
    latest_version: str | None
    resolved_executable: str | None
    running_executable: str
    python: str
    update_available: bool | None
    suggested_command: str
    install_hint: str
    error: str | None = None


def suggest_update_command(executable: str | None, python: str) -> tuple[str, str]:
    """Suggest an upgrade command and human-readable install hint.

    Heuristic, based on the resolved executable path. Returns
    ``(command, hint)``. When the install method is unknown, falls back to a
    safe ``<python> -m pip install -U repowise``.
    """
    path = (executable or "").replace("\\", "/").lower()

    if "pipx" in path:
        return ("pipx upgrade repowise", "pipx")
    # uv tool installs live under a uv data dir, e.g.
    # ~/.local/share/uv/tools/... or a uv-managed bin shim.
    if "/uv/" in path or "uv/tools" in path or "/uv/tools/" in path:
        return ("uv tool upgrade repowise", "uv tool")
    return (f"{python} -m pip install -U repowise", "pip")


def path_fix(script: str = "repowise") -> str:
    """How to put the running install's *script* on PATH, as a clause.

    Read from the running environment, not its path, so a custom
    ``UV_TOOL_DIR`` is still a uv tool install. A uv tool or pipx environment
    is private to that tool: the tool's own shim directory goes on PATH, and
    the tool has one command that does it. A ``uvx`` run has no install to put
    on PATH. A virtual environment is activated, or its scripts directory
    added. Anything else names the scripts directory holding *script*.
    """
    import sysconfig

    from repowise.cli.mcp_config import _looks_transient, resolve_repowise_command

    prefix = Path(sys.prefix)
    if (prefix / "uv-receipt.toml").is_file():
        return "run `uv tool update-shell`, then restart your terminal and editor"
    if (prefix / "pipx_metadata.json").is_file():
        return "run `pipx ensurepath`, then restart your terminal and editor"
    if _looks_transient(prefix):
        return "install it with `uv tool install repowise`, then run `uv tool update-shell`"
    pinned = resolve_repowise_command(script)
    if pinned != script:
        scripts = Path(pinned).parent
    else:
        # The interpreter's own directory may not hold it (a system Python on
        # Windows, a `pip install --user`): look where pip puts scripts.
        suffix = ".exe" if sys.platform == "win32" else ""
        candidates = [Path(sysconfig.get_path("scripts"))]
        with contextlib.suppress(KeyError, ValueError):
            user = sysconfig.get_preferred_scheme("user")
            candidates.append(Path(sysconfig.get_path("scripts", user)))
        scripts = next(
            (d for d in candidates if (d / f"{script}{suffix}").is_file()), candidates[0]
        )
    if sys.prefix != sys.base_prefix:
        return (
            f"activate the virtual environment at {prefix.as_posix()} before starting "
            f"the editor, or add {scripts.as_posix()} to PATH"
        )
    return f"add {scripts.as_posix()} to PATH"


def windows_upgrade_caveat() -> str | None:
    """Return the pre-upgrade process warning needed on Windows."""
    if sys.platform != "win32":
        return None
    return (
        "On Windows, stop any running Repowise server or MCP process before upgrading. "
        "`Repowise: Stop Server` only stops a server started by the VS Code extension; "
        "otherwise close the MCP client or stop the server in its terminal."
    )


def _editable_checkout() -> Path | None:
    """Return the repo root when ``repowise`` is running from a source checkout.

    Detected by the package not living under ``site-packages``/``dist-packages``
    while a parent directory carries both ``pyproject.toml`` and ``.git``.
    """
    try:
        from repowise.cli import __file__ as cli_file
    except Exception:
        return None
    pkg = Path(cli_file).resolve()
    if "site-packages" in pkg.parts or "dist-packages" in pkg.parts:
        return None
    for parent in pkg.parents:
        if (parent / "pyproject.toml").exists() and (parent / ".git").exists():
            return parent
    return None


def get_cli_update_check(timeout: float = 2.0) -> UpdateCheck:
    """Check whether the installed ``repowise`` CLI is out of date.

    Always returns an :class:`UpdateCheck`; never raises. On network/parse
    failure, ``latest_version`` is ``None``, ``update_available`` is ``None``,
    and ``error`` carries a short description.
    """
    from repowise.cli import __version__

    current = __version__
    resolved = shutil.which("repowise")
    running = sys.argv[0] if sys.argv else ""
    python = sys.executable or "python"

    checkout = _editable_checkout()
    if checkout is not None:
        suggested = f"cd {checkout} && git pull && {python} -m pip install -e ."
        hint = "editable"
    else:
        suggested, hint = suggest_update_command(resolved or running, python)

    latest, error = fetch_latest_version(timeout=timeout)
    if latest is None:
        update_available: bool | None = None
    else:
        update_available = is_newer_version(latest, current)

    return UpdateCheck(
        current_version=current,
        latest_version=latest,
        resolved_executable=resolved,
        running_executable=running,
        python=python,
        update_available=update_available,
        suggested_command=suggested,
        install_hint=hint,
        error=error,
    )


def _cache_path() -> Path:
    from repowise.cli.helpers import user_global_dir

    return user_global_dir() / "update-check.json"


def _build_from_cached_latest(latest: str | None, error: str | None) -> UpdateCheck:
    """Assemble an :class:`UpdateCheck` from a cached ``latest`` + local facts.

    Only ``latest_version`` requires the network; everything else (current
    version, resolved executable, suggested command) is cheap and local, so a
    cache hit recomputes them freshly rather than persisting stale paths.
    """
    from repowise.cli import __version__

    current = __version__
    resolved = shutil.which("repowise")
    running = sys.argv[0] if sys.argv else ""
    python = sys.executable or "python"
    checkout = _editable_checkout()
    if checkout is not None:
        suggested = f"cd {checkout} && git pull && {python} -m pip install -e ."
        hint = "editable"
    else:
        suggested, hint = suggest_update_command(resolved or running, python)
    update_available = is_newer_version(latest, current) if latest else None
    return UpdateCheck(
        current_version=current,
        latest_version=latest,
        resolved_executable=resolved,
        running_executable=running,
        python=python,
        update_available=update_available,
        suggested_command=suggested,
        install_hint=hint,
        error=error,
    )


def get_cli_update_check_cached(
    ttl_hours: float = DEFAULT_TTL_HOURS, timeout: float = 2.0
) -> UpdateCheck:
    """TTL-cached variant of :func:`get_cli_update_check`. Never raises.

    Reuses the last fetched ``latest_version`` from ``~/.repowise/update-check.json``
    while it is younger than *ttl_hours*, so routine commands stay offline. On a
    miss it performs the live check and persists the result. Cache I/O is
    best-effort: any read/write failure degrades to a live check.
    """
    path = _cache_path()
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        age = time.time() - float(cached["checked_at"])
        if 0 <= age < ttl_hours * 3600:
            return _build_from_cached_latest(cached.get("latest_version"), cached.get("error"))
    except Exception:
        pass  # missing / corrupt / stale -> fall through to a live check

    result = get_cli_update_check(timeout=timeout)
    if result.latest_version is not None:
        with contextlib.suppress(Exception):  # caching is opportunistic
            path.write_text(
                json.dumps(
                    {
                        "checked_at": time.time(),
                        "latest_version": result.latest_version,
                        "error": result.error,
                    }
                ),
                encoding="utf-8",
            )
    return result
