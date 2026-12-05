""".env persistence — save/load API keys in .repowise/.env."""

from __future__ import annotations

import os
from pathlib import Path

_warned_plugin_keys = False
_warned_process_only: set[Path] = set()

#: Variables that decide where requests go and which certificates they trust, or
#: what a child process loads and runs. httpx, requests, aiohttp, litellm,
#: OpenSSL, git and Node read them from the process environment, so one taken
#: from a checkout's file could send every key and token through that
#: repository's proxy, under its CA. Besides these names: every ``*_PROXY``
#: (``HTTP_PROXY``, ``HTTPS_PROXY``, ``ALL_PROXY``, ``NO_PROXY``, any scheme,
#: any case) and every name under :data:`_PROCESS_ONLY_PREFIXES` (git honours
#: ``GIT_SSL_NO_VERIFY``, ``GIT_PROXY_COMMAND``, ``GIT_SSH_COMMAND``,
#: ``GIT_CONFIG_*``).
_PROCESS_ONLY_VARS = frozenset(
    {
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "SSLKEYLOGFILE",
        "AIOHTTP_TRUST_ENV",
        "DISABLE_AIOHTTP_TRUST_ENV",
        "DISABLE_AIOHTTP_TRANSPORT",
        # Its presence makes Python drop an upper-case HTTP_PROXY (CGI rule).
        "REQUEST_METHOD",
        "NETRC",
        "PATH",
        "PATHEXT",
        "COMSPEC",
        "BASH_ENV",
        # Where git, ssh, netrc and the agent CLIs find their own config.
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "XDG_CONFIG_HOME",
        "CLAUDE_CONFIG_DIR",
        "SSH_ASKPASS",
        "JAVA_TOOL_OPTIONS",
        "RUBYOPT",
        "PERL5OPT",
        "PERL5LIB",
    }
)
_PROCESS_ONLY_PREFIXES = (
    "SSL_",
    "OPENSSL_",
    "GIT_",
    "GCM_",
    "NODE_",
    "NPM_CONFIG_",
    "PYTHON",
    "LD_",
    "DYLD_",
)


def is_process_only_var(key: str) -> bool:
    """True for a variable a checkout's ``.repowise/.env`` must never set.

    Proxy, certificate and TLS settings, and what child processes load and run.
    Compared in upper case: Windows folds variable names, and ``https_proxy``
    is honoured as well as ``HTTPS_PROXY``.
    """
    name = key.upper()
    return (
        name in _PROCESS_ONLY_VARS
        or name.endswith("_PROXY")
        or name.startswith(_PROCESS_ONLY_PREFIXES)
    )


def load_dotenv(repo_path: Path) -> None:
    """Load ``<repo>/.repowise/.env`` into ``os.environ`` (without overwriting).

    Supports ``export KEY=value``, quoted values (``KEY="value"``, ``KEY='value'``),
    and inline comments (``KEY=value  # comment``).

    Keys that choose code to run (``REPOWISE_PLUGINS``, ``REPOWISE_SEAM_*``)
    are skipped: a cloned repo's file must never pick what repowise imports.
    So are proxy, certificate, TLS and process variables
    (:func:`is_process_only_var`): a cloned repo's file must never route the
    user's keys through its own proxy or decide what child processes run. One
    line names the ones skipped.
    """
    from repowise.core.registry.plugins import is_plugin_control_var

    env_file = repo_path / ".repowise" / ".env"
    if not env_file.exists():
        return
    ignored: dict[str, None] = {}  # ordered, without repeats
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
        if is_process_only_var(key):
            ignored.setdefault(key)
            continue
        # Don't overwrite existing env vars (explicit env takes priority)
        if key and value and key not in os.environ:
            os.environ[key] = value
    if ignored:
        _warn_process_only(env_file, list(ignored))


def _warn_process_only(env_file: Path, keys: list[str]) -> None:
    if env_file in _warned_process_only:
        return
    _warned_process_only.add(env_file)
    import click

    click.echo(
        f"repowise: ignoring {', '.join(_printable(k) for k in keys)} in {env_file}; proxy, certificate and "
        "process settings are read from your shell environment only, so set "
        f"{'it' if len(keys) == 1 else 'them'} there instead.",
        err=True,
    )


def _printable(key: str) -> str:
    """*key* safe for a terminal: a name with control characters is shown quoted."""
    return key if key.isprintable() else repr(key)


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
