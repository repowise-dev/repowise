"""Port probing for the API and web UI binds."""

from __future__ import annotations

import errno
import os
import socket

import click

from repowise.cli.errors import reasoned_error
from repowise.cli.helpers import console

#: The port `serve` tries first for the web UI; every surface that names it reads this.
DEFAULT_UI_PORT = 3000


def _family(host: str) -> socket.AddressFamily:
    """IPv6 for an IPv6 literal such as ``::``, IPv4 for everything else."""
    return socket.AF_INET6 if ":" in host else socket.AF_INET


def _bad_host(host: str, exc: OSError) -> click.ClickException:
    return reasoned_error(
        f"Cannot bind to --host {host} ({exc.strerror or exc}). Use 127.0.0.1 for "
        "this machine only, 0.0.0.0 for every interface, or an address this machine has.",
        reason="bad_host",
    )


def _bind(sock: socket.socket, host: str, port: int) -> None:
    """Bind *sock*, turning a host this machine cannot bind into one clear error.

    A name that does not resolve or an address that is not this machine's
    fails the same way on every port, so it is not "port in use" and moving to
    the next port cannot help.
    """
    try:
        sock.bind((host, port))
    except socket.gaierror as exc:
        raise _bad_host(host, exc) from None
    except OSError as exc:
        if exc.errno == errno.EADDRNOTAVAIL:
            raise _bad_host(host, exc) from None
        raise


def _is_port_free(host: str, port: int) -> bool:
    """Return True if *port* can be bound on *host* right now.

    Raises a ``ClickException`` when *host* itself cannot be bound (see ``_bind``).
    """
    with socket.socket(_family(host), socket.SOCK_STREAM) as sock:
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            _bind(sock, host, port)
        except OSError:
            return False
    return True


def _find_free_port(host: str, preferred: int, label: str, max_attempts: int = 20) -> int:
    """Return *preferred* if free, otherwise the next free port within range.

    Falls back to an OS-assigned port if a contiguous slot can't be found.
    Prints a notice when the preferred port is unavailable so the user knows
    the bind moved.
    """
    if _is_port_free(host, preferred):
        return preferred

    for offset in range(1, max_attempts + 1):
        candidate = preferred + offset
        if candidate > 65535:
            break
        if _is_port_free(host, candidate):
            console.print(
                f"[yellow]Port {preferred} for {label} is in use, using {candidate} instead.[/yellow]"
            )
            return candidate

    with socket.socket(_family(host), socket.SOCK_STREAM) as sock:
        _bind(sock, host, 0)
        candidate = sock.getsockname()[1]
    console.print(
        f"[yellow]Port {preferred} for {label} and nearby ports are busy, using {candidate}.[/yellow]"
    )
    return candidate
