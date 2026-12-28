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


def _probe_bind(family: int, bind_host: str, port: int, *, own_host: bool = True) -> bool:
    """Return True if *port* can be bound on *bind_host* with *family* now.

    For the user's own host (*own_host*), a host this machine cannot bind raises
    a ``ClickException`` (see ``_bind``). For the extra wildcard probe of the
    other stack it means that stack is off (IPv6 disabled), so nothing can hold
    the port there.
    """
    try:
        sock = socket.socket(family, socket.SOCK_STREAM)
    except OSError:
        # The address family is unavailable, so nothing can hold the port on it.
        return True
    with sock:
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            _bind(sock, bind_host, port)
        except click.ClickException:
            if own_host:
                raise
            return True
        except OSError:
            return False
    return True


#: Hosts whose port a browser can also reach over IPv6, so both stacks are probed.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
_IPV4_WILDCARDS = frozenset({"", "0.0.0.0"})


def _is_port_free(host: str, port: int) -> bool:
    """Return True if *port* can be bound on *host* right now.

    A port held on the other address family is invisible to a bind on this
    one: the stacks are independent on Windows and other platforms, and
    browsers try `localhost` on both. Loopback and wildcard hosts therefore
    probe the IPv6 wildcard too, so an IPv6-only listener (a typical `vite`
    dev server on `::3000`) counts as in use.
    """
    if ":" in host:
        if not _probe_bind(socket.AF_INET6, host, port):
            return False
        return host != "::" or _probe_bind(socket.AF_INET, "", port, own_host=False)
    if not _probe_bind(socket.AF_INET, host, port):
        return False
    if host in _LOOPBACK_HOSTS or host in _IPV4_WILDCARDS:
        return _probe_bind(socket.AF_INET6, "::", port, own_host=False)
    return True


def _find_free_port(
    host: str, preferred: int, label: str, max_attempts: int = 20, *, exclude: int | None = None
) -> int:
    """Return *preferred* if free, otherwise the next free port within range.

    *exclude* is a port already chosen for the other server, which does not
    listen on it yet.

    Falls back to an OS-assigned port if a contiguous slot can't be found.
    Prints a notice when the preferred port is unavailable so the user knows
    the bind moved.
    """
    if preferred != exclude and _is_port_free(host, preferred):
        return preferred

    for offset in range(1, max_attempts + 1):
        candidate = preferred + offset
        if candidate > 65535:
            break
        if candidate != exclude and _is_port_free(host, candidate):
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
