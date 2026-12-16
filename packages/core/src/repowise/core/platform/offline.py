"""``REPOWISE_OFFLINE``: one switch that keeps repowise's own code off the network.

Every path that would reach out on repowise's behalf (telemetry, update checks,
the hosted platform, the web UI download, runtime grammar downloads, the
feedback relay) asks :func:`is_offline` or calls :func:`require_online`.
:func:`apply_offline_env` tells the libraries that fetch on their own (the
HuggingFace hub under fastembed, litellm's model price map, Next.js telemetry)
to stay local too. Endpoints the user configures (model and embedding
providers, evidence sources, git remotes) and commands run to fetch something
(``grammars fetch``, ``login``, plugin installs) are not blocked here.
"""

from __future__ import annotations

import os

OFFLINE_ENV = "REPOWISE_OFFLINE"

_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: What each library reads to skip its own network calls. Offline they are
#: forced, so a value left over in the environment cannot reopen a download.
_LIBRARY_OFFLINE_ENV = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    "NEXT_TELEMETRY_DISABLED": "1",
}


class OfflineError(RuntimeError):
    """Raised when something needs the network while ``REPOWISE_OFFLINE`` is set."""


def is_offline() -> bool:
    """True when ``REPOWISE_OFFLINE`` is set to a truthy value."""
    return os.environ.get(OFFLINE_ENV, "").strip().lower() in _TRUTHY


def require_online(what: str, hint: str = "") -> None:
    """Raise :class:`OfflineError` naming *what* when offline, else return."""
    if is_offline():
        message = f"{what} needs the network, and {OFFLINE_ENV} is set"
        raise OfflineError(f"{message}. {hint}" if hint else message)


def apply_offline_env() -> None:
    """When offline, set the env vars that keep third-party libraries local.

    Call it before the library is imported: the HuggingFace hub and litellm
    read these once, at import time.
    """
    if is_offline():
        os.environ.update(_LIBRARY_OFFLINE_ENV)
