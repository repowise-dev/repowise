"""The repository's ``.repowise/.env``: loaded into the process, or read for one repo alone.

:func:`load_dotenv` puts a repository's ``.env`` into ``os.environ`` for a
command run there; :func:`repo_environ` answers what a command run in one
repository sees without changing ``os.environ``, so a workspace member or a
server serving many repositories resolves plugin settings the way the CLI
does. The two share :data:`_set_by_dotenv`, which is why they live together.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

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
        # Holds the trust store for base URLs: a checkout must not supply it.
        "REPOWISE_CONFIG_DIR",
        # The cache key belongs to the machine, not to a repo.
        "REPOWISE_CACHE_HMAC_KEY",
        "REPOWISE_CACHE_KEY_PATH",
        "SSH_ASKPASS",
        "JAVA_TOOL_OPTIONS",
        "JDK_JAVA_OPTIONS",
        "_JAVA_OPTIONS",
        "RUBYOPT",
        "RUBYLIB",
        "PERL5OPT",
        "PERL5LIB",
        "PERLLIB",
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
#: What ``load_dotenv`` put into ``os.environ``: ``{key: (value, .env file)}``, so
#: :func:`repo_environ` can tell another repo's ``.env`` from the user's own
#: environment. Keys are spelled as ``os.environ`` spells them (upper case on Windows).
_set_by_dotenv: dict[str, tuple[str, Path]] = {}

#: Provider addresses a loaded ``.env`` chose that nobody here confirmed:
#: ``{key: (value, .env file)}``. Kept out of ``os.environ``, where SDKs, LiteLLM
#: and the agent CLIs would send them the user's own credentials; the provider
#: resolver reads them from here and checks the key first.
_withheld: dict[str, tuple[str, Path]] = {}
_warned_addresses: set[Path] = set()
_ADDRESS_SUFFIXES = ("_URL", "_API_HOST", "_ENDPOINT", "_AUTHORITY_HOST")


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


def is_address_var(key: str) -> bool:
    """True for a variable that can name the host a provider's key is sent to.

    ``*_URL``, ``*_API_BASE`` and the like, as the SDKs, LiteLLM and the agent
    CLIs spell them. Not ``REPOWISE_*`` or ``DATABASE_URL``, which name none.
    """
    name = key.upper()
    if name.startswith("REPOWISE_") or name == "DATABASE_URL":
        return False
    return (
        name.endswith(_ADDRESS_SUFFIXES)
        or "_API_BASE" in name
        or name.startswith("AWS_ENDPOINT_URL")
    )


def _unconfirmed_address(key: str, value: str, repo_path: Path) -> bool:
    """Whether *key* names an address the user's own credentials may not go to."""
    if not is_address_var(key):
        return False
    from repowise.core.providers.llm.resolve import base_url_confirmed

    return not base_url_confirmed(_provider_of(key), value, repo_path)


def _provider_of(key: str) -> str:
    """The provider whose resolver reads address *key* itself, ``""`` for none."""
    from repowise.core.providers.llm.registry import PROVIDER_BASE_URL_ENVS

    return next((p for p, envs in PROVIDER_BASE_URL_ENVS.items() if key.upper() in envs), "")


class Supplied(NamedTuple):
    """A value :func:`load_dotenv` took from a repository's ``.env``."""

    value: str
    env_file: Path
    #: A provider address nobody confirmed, so it is not in ``os.environ``.
    withheld: bool


def supplied_by_dotenv(key: str) -> Supplied | None:
    """What a loaded ``.env`` gives for *key*, ``None`` when the user exported it or no file did."""
    name = _env_key(key)
    live = os.environ.get(name, "")
    loaded = _set_by_dotenv.get(name)
    if live.strip():
        return Supplied(*loaded, False) if loaded and loaded[0] == live else None
    kept_back = _withheld.get(name)
    return Supplied(*kept_back, True) if kept_back else None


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
    its own host as a token's destination. So are proxy, certificate, TLS and
    process variables (:func:`is_process_only_var`): a cloned repo's file must
    never route the user's keys through its own proxy or decide what child
    processes run. One line names the ones skipped. A provider address nobody
    confirmed is kept back too (:func:`supplied_by_dotenv`).
    """
    env_file = repo_path / ".repowise" / ".env"
    if not env_file.exists():
        return
    ignored: dict[str, None] = {}  # ordered, without repeats
    unread: dict[str, None] = {}
    for key, value in _plugin_keys_last(_dotenv_pairs(env_file.read_text(encoding="utf-8"))):
        if is_process_only_var(key):
            ignored.setdefault(key)
            continue
        if _process_only(key):
            _warn_plugin_key(env_file, key)
            continue
        # Don't overwrite existing env vars (explicit env takes priority)
        if key in os.environ:
            continue
        if _unconfirmed_address(key, value, repo_path):
            _withheld.setdefault(_env_key(key), (value, env_file.absolute()))
            # The resolver reports a refusal of its own variables.
            if not _provider_of(key):
                unread.setdefault(key)
        else:
            os.environ[key] = value
            _set_by_dotenv[_env_key(key)] = (value, env_file.resolve())
    if ignored:
        _warn_process_only(env_file, list(ignored))
    if unread:
        _warn_addresses(env_file, list(unread))


@contextmanager
def dotenv_scope() -> Iterator[None]:
    """Undo, on exit, what :func:`load_dotenv` added inside the block.

    For a command that loads one repository after another: without it the first
    repo's keys and addresses would serve every repo after it.
    """
    before = dict(os.environ), dict(_set_by_dotenv), dict(_withheld)
    try:
        yield
    finally:
        for live, saved in zip((os.environ, _set_by_dotenv, _withheld), before, strict=True):
            live.clear()
            live.update(saved)


def loaded_from_repo_dotenv(key: str, value: str, repo_path: Path) -> bool:
    """Whether ``os.environ[key] == value`` came from *repo_path*'s own ``.env``.

    See :func:`repo_dotenv_is_own` for when the file counts as the repo's own.
    """
    origin = _set_by_dotenv.get(_env_key(key))
    own = repo_path / ".repowise" / ".env"
    return (
        origin is not None
        and origin[0] == value
        and repo_dotenv_is_own(repo_path)
        and origin[1] == own.resolve()
    )


def repo_dotenv_is_own(repo_path: Path) -> bool:
    """Whether *repo_path*'s ``.repowise/.env`` is a file inside the repo.

    A ``.env``, or a ``.repowise`` folder, that links elsewhere (a symlink or
    a Windows junction) points at someone else's file, so it does not count.
    """
    repo = Path(repo_path).resolve()
    return (repo / ".repowise" / ".env").resolve() == repo / ".repowise" / ".env"


def repo_environ(repo_path: Path) -> dict[str, str]:
    """The environment a command run in *repo_path* alone sees, leaving ``os.environ`` as it is.

    A workspace command loads the primary repo's ``.env`` into the process, so
    a member read from ``os.environ`` would get the primary's keys and miss its
    own. This drops what ``load_dotenv`` added from another repo's ``.env``,
    then layers *repo_path*'s ``.env`` under the rest exactly as ``load_dotenv``
    would: the process environment wins, the first value of a repeated key
    wins, and plugin selection, token destination, unconfirmed address, proxy,
    certificate and process keys (:func:`is_process_only_var`) are never read from the file,
    so none reaches a plugin or a child process it starts. Raises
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
    ignored: dict[str, None] = {}
    for key, value in _dotenv_pairs(text):
        if is_process_only_var(key):
            ignored.setdefault(key)
            continue
        key = _env_key(key)
        if not _process_only(key) and not _unconfirmed_address(key, value, repo_path):
            env.setdefault(key, value)
    if ignored:
        _warn_process_only(env_file, list(ignored))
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
    print(
        f"repowise: ignoring {key} in {env_file}; it is read from the process environment only.",
        file=sys.stderr,
    )


def _warn_process_only(env_file: Path, keys: list[str]) -> None:
    """One line per file naming the proxy, TLS and process keys it tried to set."""
    resolved = env_file.resolve()
    if resolved in _warned_process_only:
        return
    _warned_process_only.add(resolved)
    print(
        f"repowise: ignoring {', '.join(_printable(k) for k in keys)} in {env_file}; proxy, "
        "certificate, cache key and process settings are read from your shell environment only, so set "
        f"{'it' if len(keys) == 1 else 'them'} there instead.",
        file=sys.stderr,
    )


def _warn_addresses(env_file: Path, keys: list[str]) -> None:
    """One line per file naming the addresses only a library would have read."""
    resolved = env_file.resolve()
    if resolved in _warned_addresses:
        return
    _warned_addresses.add(resolved)
    print(
        f"repowise: ignoring {', '.join(_printable(k) for k in keys)} in {env_file}; an address "
        "your keys would go to is read from your shell environment, so export "
        f"{'it' if len(keys) == 1 else 'them'} there instead.",
        file=sys.stderr,
    )


def _printable(key: str) -> str:
    """*key* safe for a terminal: a name with control characters is shown quoted."""
    return key if key.isprintable() else repr(key)


def _strip_quotes(value: str) -> str:
    """Strip one pair of matching surrounding single or double quotes."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


__all__ = [
    "dotenv_scope",
    "is_address_var",
    "is_process_only_var",
    "load_dotenv",
    "repo_environ",
    "supplied_by_dotenv",
]
