""".env persistence — save/load API keys in .repowise/.env."""

from __future__ import annotations

import os
from pathlib import Path

_warned_plugin_keys = False
#: What ``load_dotenv`` put into ``os.environ``, by key, so :func:`repo_environ`
#: can tell another repo's ``.env`` from the user's own environment.
_set_by_dotenv: dict[str, str] = {}


def load_dotenv(repo_path: Path) -> None:
    """Load ``<repo>/.repowise/.env`` into ``os.environ`` (without overwriting).

    Supports ``export KEY=value``, quoted values (``KEY="value"``, ``KEY='value'``),
    and inline comments (``KEY=value  # comment``).

    Keys that choose code to run (``REPOWISE_PLUGINS``, ``REPOWISE_SEAM_*``)
    are skipped: a cloned repo's file must never pick what repowise imports.
    """
    from repowise.core.registry.plugins import is_plugin_control_var

    env_file = repo_path / ".repowise" / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # Support `export KEY=value`
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        key, _, raw_value = line.partition("=")
        key = key.strip()
        # Strip inline comments from the value (e.g. "sk-xxx  # my key")
        raw_value = raw_value.strip()
        if "#" in raw_value:
            # Only strip if # is preceded by whitespace (avoid stripping # in URLs)
            hash_idx = raw_value.find(" #")
            if hash_idx == -1:
                hash_idx = raw_value.find("\t#")
            if hash_idx >= 0:
                raw_value = raw_value[:hash_idx].rstrip()
        # Strip matching surrounding quotes
        value = _strip_quotes(raw_value)
        if is_plugin_control_var(key):
            _warn_plugin_key(env_file, key)
            continue
        # Don't overwrite existing env vars (explicit env takes priority)
        if key and value and key not in os.environ:
            os.environ[key] = value
            _set_by_dotenv[key] = value


def repo_environ(repo_path: Path) -> dict[str, str]:
    """The environment a command run in *repo_path* alone sees, leaving ``os.environ`` as it is.

    A workspace command loads the primary repo's ``.env`` into the process, so
    a member read from ``os.environ`` would get the primary's keys and miss its
    own. This drops what ``load_dotenv`` added, then layers *repo_path*'s
    ``.env`` under the rest the way ``load_dotenv`` does: the process
    environment wins and plugin selection keys are never read from the file.
    Raises :class:`~repowise.core.repo_config.RepoConfigError` for a ``.env``
    that cannot be read.
    """
    from repowise.core.registry.plugins import is_plugin_control_var
    from repowise.core.repo_config import load_repo_env

    env = {k: v for k, v in os.environ.items() if _set_by_dotenv.get(k) != v}
    for key, value in load_repo_env(repo_path).items():
        if not is_plugin_control_var(key):
            env.setdefault(key, value)
    return env


def _warn_plugin_key(env_file: Path, key: str) -> None:
    global _warned_plugin_keys
    if _warned_plugin_keys:
        return
    _warned_plugin_keys = True
    import click

    click.echo(
        f"repowise: ignoring {key} in {env_file}; plugin and seam selection "
        "is read from the process environment only.",
        err=True,
    )


def _strip_quotes(value: str) -> str:
    """Strip one pair of matching surrounding single or double quotes."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def _save_key_to_dotenv(repo_path: Path, env_var: str, value: str) -> None:
    """Append or update a key in ``<repo>/.repowise/.env``.

    Thin wrapper over the shared core writer so the CLI and the server persist
    keys through one implementation (see ``core.repo_config.save_repo_env_key``).
    """
    from repowise.core.repo_config import save_repo_env_key

    save_repo_env_key(repo_path, env_var, value)
