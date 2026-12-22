"""Settings a plugin declares, and how a host reads them for a source.

A plugin builds each setting with :func:`plugin_setting` and adds them from
its ``register()``::

    from repowise.core.settings.plugins import plugin_setting, register_settings

    TEAM = plugin_setting("linear", "team", "str", None, "Linear team key to read.")
    TOKEN = plugin_setting("linear", "token", "str", None, "Linear API key.", secret=True)

    def register():
        register_settings(TEAM, TOKEN)

A plain setting is keyed ``plugins.<plugin>.<name>`` in ``.repowise/config.yaml``
and can also come from ``REPOWISE_PLUGIN_<PLUGIN>_<NAME>`` (the file wins). A
secret is read from that variable (or the repository's git-ignored
``.repowise/.env``, where ``repowise config set-secret`` saves it) and keyed by
it, as every repowise credential is, so no config file or listing ever holds
its value. A destination
(``destination=True``: a URL or host a secret is sent to) is read from the
process environment only, keyed by its variable too: neither the repository's
config nor its ``.repowise/.env`` can choose where the secret goes, since a
cloned repository can commit both. A setting with no
default (``None``) is required: a source that reads it is configured only
once it is set.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from repowise.core.settings.model import Env, Setting, SettingType
from repowise.core.settings.registry import register_settings

__all__ = [
    "ENV_PREFIX",
    "fix_command",
    "is_destination",
    "is_destination_var",
    "is_plugin_secret",
    "is_set",
    "plugin_setting",
    "register_settings",
    "set_secret_command",
    "source_values",
]

#: The start of every plugin setting's variable.
ENV_PREFIX = "REPOWISE_PLUGIN_"
_NAME = re.compile(r"[a-z][a-z0-9_-]*")


def plugin_setting(
    plugin: str,
    name: str,
    type_: SettingType,
    default: Any,
    description: str,
    *,
    secret: bool = False,
    destination: bool = False,
    **fields: Any,
) -> Setting:
    """One setting of *plugin*, keyed and named the way every plugin setting is.

    *plugin* and *name* are lowercase words (``a-z``, digits, ``_`` and ``-``).
    *destination* marks a URL or host that a secret is sent to: it is read
    from the process environment only, never from the repository's config or
    ``.repowise/.env``. *fields* are any other :class:`Setting` fields
    (``choices``, ``minimum``).
    """
    for part in (plugin, name):
        if not _NAME.fullmatch(part):
            raise ValueError(f"{part!r}: plugin and setting names are lowercase words")
    if secret and destination:
        raise ValueError(f"{plugin}.{name}: a secret is not also where a secret is sent")
    variable = ENV_PREFIX + f"{plugin}_{name}".upper().replace("-", "_")
    common: dict[str, Any] = {
        "type": type_,
        "default": default,
        "description": description,
        "area": "plugins",
        "env": Env(variable),
        # Read by the plugin when it runs; nothing the index holds depends on it.
        "reload": "immediate",
        **fields,
    }
    if secret or destination:
        # Keyed by its variable with scope "env": no config file is read for it.
        return Setting(key=variable, scope="env", secret=secret, **common)
    return Setting(key=f"plugins.{plugin}.{name}", **common)


def is_destination(s: Setting) -> bool:
    """*s* names where a secret is sent: an env-only plugin setting that is not a secret."""
    return s.area == "plugins" and s.scope == "env" and not s.secret


def is_plugin_secret(s: Setting) -> bool:
    """*s* is a plugin's secret, which ``repowise config set-secret`` saves in ``.repowise/.env``."""
    return s.area == "plugins" and s.scope == "env" and s.secret


def set_secret_command(variable: str) -> str:
    """The command that asks for *variable*'s value and saves it in ``.repowise/.env``."""
    return f"repowise config set-secret {variable}"


def is_destination_var(name: str) -> bool:
    """True for the variable of a destination setting, which a ``.env`` file never sets.

    Installed plugins are loaded first (once, only for a plugin variable), so
    a plugin's destination is known before any command has loaded it.
    """
    variable = name.upper()
    if not variable.startswith(ENV_PREFIX):
        return False
    from repowise.core.registry.plugins import load_plugins
    from repowise.core.settings import registry

    load_plugins()
    s = registry.by_env(variable)
    return s is not None and is_destination(s)


def is_set(value: Any) -> bool:
    """A resolved value counts as given: not ``None`` and not blank text."""
    return value is not None and not (isinstance(value, str) and not value.strip())


def source_values(
    settings: Iterable[Setting],
    config: Mapping[str, Any] | None,
    environ: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], list[Setting]]:
    """``(plain, secrets, missing)`` for the settings a source reads, keyed by setting key.

    *config* is the repository's ``.repowise/config.yaml`` mapping, *environ*
    the environment (``os.environ`` when ``None``). *missing* lists each
    required setting with no usable value, in declaration order.
    """
    from repowise.core.settings.resolve import resolve

    plain: dict[str, Any] = {}
    secrets: dict[str, Any] = {}
    missing: list[Setting] = []
    for s in settings:
        value = resolve(s, config, environ=environ).value
        if not is_set(value):
            if s.default is None:
                missing.append(s)
            continue
        (secrets if s.secret else plain)[s.key] = value
    return plain, secrets, missing


def fix_command(s: Setting) -> str:
    """The one command that gives *s* a value.

    ``config set-secret`` for a secret, which then persists across shells and
    agent sessions. An ``export`` for a destination, which the process
    environment alone may set. ``config set`` for the rest.
    """
    from repowise.core.settings.views import set_command

    if is_plugin_secret(s):
        return set_secret_command(s.key)
    if s.scope == "env" and s.env is not None:
        return f"export {s.env.name}=<value>"
    return set_command(s.key, "<value>")
