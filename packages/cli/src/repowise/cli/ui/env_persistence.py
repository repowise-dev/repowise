""".env persistence — save/load API keys in .repowise/.env."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

_warned_plugin_keys = False
#: What ``load_dotenv`` put into ``os.environ``: ``{key: (value, .env file)}``, so
#: :func:`repo_environ` can tell another repo's ``.env`` from the user's own
#: environment. Keys are spelled as ``os.environ`` spells them (upper case on Windows).
_set_by_dotenv: dict[str, tuple[str, Path]] = {}


def _env_key(key: str) -> str:
    """*key* as ``os.environ`` stores it: Windows keeps variable names in upper case."""
    return key.upper() if os.name == "nt" else key


def load_dotenv(repo_path: Path) -> None:
    """Load ``<repo>/.repowise/.env`` into ``os.environ`` (without overwriting).

    Supports ``export KEY=value``, quoted values (``KEY="value"``, ``KEY='value'``),
    and inline comments (``KEY=value  # comment``).

    Keys that choose code to run (``REPOWISE_PLUGINS``, ``REPOWISE_SEAM_*``)
    are skipped: a cloned repo's file must never pick what repowise imports.
    So are the keys that decide where a token goes (``REPOWISE_FORGE_HOSTS``
    and every plugin destination setting, such as
    ``REPOWISE_PLUGIN_FORGE_API_URL``): a cloned repo's file must never name
    its own host as a token's destination.
    """
    env_file = repo_path / ".repowise" / ".env"
    if not env_file.exists():
        return
    for key, value in _plugin_keys_last(_dotenv_pairs(env_file.read_text(encoding="utf-8"))):
        if _process_only(key):
            _warn_plugin_key(env_file, key)
            continue
        # Don't overwrite existing env vars (explicit env takes priority)
        if key not in os.environ:
            os.environ[key] = value
            _set_by_dotenv[_env_key(key)] = (value, env_file.resolve())


def repo_environ(repo_path: Path) -> dict[str, str]:
    """The environment a command run in *repo_path* alone sees, leaving ``os.environ`` as it is.

    A workspace command loads the primary repo's ``.env`` into the process, so
    a member read from ``os.environ`` would get the primary's keys and miss its
    own. This drops what ``load_dotenv`` added from another repo's ``.env``,
    then layers *repo_path*'s ``.env`` under the rest exactly as ``load_dotenv``
    would: the process environment wins, the first value of a repeated key
    wins, and plugin selection and token destination keys are never read
    from the file. Raises
    :class:`~repowise.core.repo_config.RepoConfigError` for a ``.env`` that
    cannot be read.
    """
    from repowise.core.repo_config import RepoConfigError

    env_file = repo_path / ".repowise" / ".env"
    own = env_file.resolve()

    def from_elsewhere(key: str, value: str) -> bool:
        origin = _set_by_dotenv.get(key)
        return origin is not None and origin[0] == value and origin[1] != own

    env = {k: v for k, v in os.environ.items() if not from_elsewhere(k, v)}
    if not env_file.exists():
        return env
    try:
        text = env_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RepoConfigError(f"Could not read {env_file}: {exc}") from exc
    for key, value in _dotenv_pairs(text):
        key = _env_key(key)
        if not _process_only(key):
            env.setdefault(key, value)
    return env


def _process_only(key: str) -> bool:
    """True for a key a ``.env`` file never sets: plugin selection, or where a token goes."""
    from repowise.core.forges.registry import HOSTS_ENV_VAR
    from repowise.core.registry.plugins import is_plugin_control_var
    from repowise.core.settings.plugins import is_destination_var

    # Windows folds variable names to upper case, so compare that way.
    return (
        is_plugin_control_var(_env_key(key))
        or key.upper() == HOSTS_ENV_VAR
        or is_destination_var(key)
    )


def _plugin_keys_last(pairs: Iterator[tuple[str, str]]) -> list[tuple[str, str]]:
    """*pairs* with plugin variables after the rest, in file order otherwise.

    Checking a plugin variable loads the installed plugins, so every other
    key is already in place when a plugin's ``register()`` runs.
    """
    from repowise.core.settings.plugins import ENV_PREFIX

    return sorted(pairs, key=lambda pair: pair[0].upper().startswith(ENV_PREFIX))


def _dotenv_pairs(text: str) -> Iterator[tuple[str, str]]:
    """Each ``(key, value)`` a ``.env`` file's *text* sets, in file order, skipping empty values."""
    for line in text.splitlines():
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
        if key and value:
            yield key, value


def _warn_plugin_key(env_file: Path, key: str) -> None:
    global _warned_plugin_keys
    if _warned_plugin_keys:
        return
    _warned_plugin_keys = True
    import click

    click.echo(
        f"repowise: ignoring {key} in {env_file}; it is read from the process environment only.",
        err=True,
    )


def _strip_quotes(value: str) -> str:
    """Strip one pair of matching surrounding single or double quotes."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def _save_key_to_dotenv(repo_path: Path, env_var: str, value: str) -> bool:
    """Append or update a key in ``<repo>/.repowise/.env``; ``True`` when it replaced one.

    Thin wrapper over the shared core writer so the CLI and the server persist
    keys through one implementation (see ``core.repo_config.save_repo_env_key``).
    """
    from repowise.core.repo_config import save_repo_env_key

    return save_repo_env_key(repo_path, env_var, value)
