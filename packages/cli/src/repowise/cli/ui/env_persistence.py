""".env persistence — save/load API keys in .repowise/.env."""

from __future__ import annotations

import os
from pathlib import Path

_warned_plugin_keys = False
_warned_endpoint_files: set[Path] = set()


def load_dotenv(repo_path: Path) -> None:
    """Load ``<repo>/.repowise/.env`` into ``os.environ`` (without overwriting).

    Supports ``export KEY=value``, quoted values (``KEY="value"``, ``KEY='value'``),
    and inline comments (``KEY=value  # comment``).

    Keys that choose code to run (``REPOWISE_PLUGINS``, ``REPOWISE_SEAM_*``)
    are skipped: a cloned repo's file must never pick what repowise imports.
    So are endpoint variables (``OPENAI_BASE_URL``, ``*_API_BASE``): in
    ``os.environ`` the SDKs, LiteLLM and the agent CLIs would send the user's
    own keys there. Repowise reads its own ones from the file and checks them
    (``check_checkout_base_url``). ``REPOWISE_CONFIG_DIR`` is skipped too: it
    holds the URLs the user confirmed. One line names any other one skipped.
    """
    from repowise.core.providers.llm.registry import PROVIDER_BASE_URL_ENVS
    from repowise.core.providers.llm.resolve import is_endpoint_var
    from repowise.core.registry.plugins import is_plugin_control_var

    read_from_file = {var for envs in PROVIDER_BASE_URL_ENVS.values() for var in envs}
    unread: dict[str, None] = {}  # ordered, without repeats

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
        if is_endpoint_var(key) or key.upper() == "REPOWISE_CONFIG_DIR":
            # REPOWISE_CONFIG_DIR holds the confirmed URLs and stored keys.
            if key.upper() not in read_from_file:
                unread.setdefault(key)
            continue
        # Don't overwrite existing env vars (explicit env takes priority)
        if key and value and key not in os.environ:
            os.environ[key] = value
    if unread:
        _warn_unread_endpoints(env_file, list(unread))


def _warn_unread_endpoints(env_file: Path, keys: list[str]) -> None:
    if env_file in _warned_endpoint_files:
        return
    _warned_endpoint_files.add(env_file)
    import click

    names = ", ".join(k if k.isprintable() else repr(k) for k in keys)
    click.echo(
        f"repowise: ignoring {names} in {env_file}. Endpoints that receive your keys, "
        "and the config directory, are read from your shell environment only, so set "
        f"{'it' if len(keys) == 1 else 'them'} there instead.",
        err=True,
    )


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
