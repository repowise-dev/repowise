"""Where a repo's LLM provider, model and endpoint come from, decided once.

Every entry point (CLI init/update, ``repowise serve`` chat and jobs, the MCP
server's ``get_answer``) asks :func:`resolve_llm`, so one repo resolves the
same way from all of them. Precedence, highest first:

1. an explicit choice: a CLI flag, or a per-request override from the web UI
2. the repo's ``.repowise/config.yaml`` (``provider``, ``model``, and
   ``<provider>: {base_url: ...}``)
3. the global default in ``provider_config.json`` (``active_provider``,
   ``active_model``, ``active_base_url``)
4. ``REPOWISE_PROVIDER`` / ``REPOWISE_MODEL`` and the provider's own
   ``*_BASE_URL`` variable, from the process env or the repo's ``.env``
5. the spec's default model, or auto-detection from the credentials present

API keys resolve on their own chain (:func:`resolve_api_key`): process env,
then the repo's ``.repowise/.env``, then keys stored in ``provider_config.json``.

Chat resolves on every request, so the three files are parsed once per
version: reads are cached by path and a digest of the bytes. Nothing in this
module touches the network.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import logging
import os
import re
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlparse

from repowise.core.fsutils import replace_with_retry
from repowise.core.providers.llm.base import LOCAL_SERVER_API_KEY
from repowise.core.providers.llm.registry import (
    PROVIDER_API_KEY_ENVS,
    PROVIDER_AUTODETECT_ORDER,
    PROVIDER_BASE_URL_ENVS,
    EnvLookup,
    provider_credentials_present,
    provider_is_usable,
    provider_kwargs,
)
from repowise.core.providers.llm.specs import PROVIDER_SPECS
from repowise.core.redaction import redact_secrets

logger = logging.getLogger(__name__)

GLOBAL_CONFIG_FILENAME = "provider_config.json"

#: How :func:`resolve_api_key` names a key read from the repo's ``.env``.
REPO_ENV_SOURCE = ".repowise/.env"

# ---------------------------------------------------------------------------
# Cached reads
# ---------------------------------------------------------------------------

_cache: dict[Path, tuple[bytes, Any]] = {}
_cache_lock = threading.Lock()


def cached_read(path: Path, parse: Callable[[Path], Any]) -> Any:
    """``parse(path)``, reused while the file's bytes are unchanged.

    Keyed on a digest of the content, not mtime: these files are a few hundred
    bytes, so reading them is cheap and parsing is the cost, and a same-size
    rewrite by another process inside one timestamp tick is still seen. The
    value is shared between callers, so it is read-only by contract. A missing
    file is ``{}``. ``parse`` handles its own errors, which lets a broken file
    warn once per version instead of on every request.
    """
    try:
        digest = hashlib.blake2b(path.read_bytes(), digest_size=16).digest()
    except OSError:
        return {}
    with _cache_lock:
        hit = _cache.get(path)
    if hit is not None and hit[0] == digest:
        return hit[1]
    value = parse(path)
    with _cache_lock:
        _cache[path] = (digest, value)
    return value


def forget_cached(path: Path | str) -> None:
    """Drop *path* from the read cache, for a writer that wants it gone now."""
    with _cache_lock:
        _cache.pop(Path(path), None)


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def global_config_path() -> Path:
    """``$REPOWISE_CONFIG_DIR/provider_config.json``, else ``~/.repowise/``."""
    config_dir = os.environ.get("REPOWISE_CONFIG_DIR", "")
    base = Path(config_dir) if config_dir else Path.home() / ".repowise"
    return base / GLOBAL_CONFIG_FILENAME


def _parse_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        logger.warning("Could not read %s; using no stored provider settings", path)
        return {}
    return data if isinstance(data, dict) else {}


def _parse_repo_config(path: Path) -> dict[str, Any]:
    from repowise.core.repo_config import RepoConfigError, load_repo_config

    try:
        return load_repo_config(path.parent.parent)
    except RepoConfigError as exc:
        # A broken config must surface, not resolve as defaults silently.
        logger.warning("%s; using no repo provider settings", exc)
    except Exception:
        logger.warning("Could not read %s; using no repo provider settings", path)
    return {}


def _parse_repo_env(path: Path) -> dict[str, str]:
    from repowise.core.repo_config import RepoConfigError, load_repo_env

    try:
        return load_repo_env(path.parent.parent)
    except RepoConfigError as exc:
        logger.warning("%s; using the process environment only", exc)
    except Exception:
        logger.warning("Could not read %s; using the process environment only", path)
    return {}


def read_global_config() -> Mapping[str, Any]:
    """The parsed ``provider_config.json``. Read-only: copy before editing."""
    return cached_read(global_config_path(), _parse_json)


_global_write_lock = threading.RLock()


def update_global_config(change: Callable[[dict[str, Any]], Any]) -> None:
    """Apply *change* to ``provider_config.json`` under one lock, atomically.

    Every writer (keys, the global default, migration, trusted URLs) goes
    through here, so two requests' read-modify-writes cannot interleave and
    lose one another's edit. The lock is per process; a second server process
    writing the same file at the same instant is the remaining ceiling.
    """
    with _global_write_lock:
        path = global_config_path()
        config = json.loads(json.dumps(dict(read_global_config())))
        change(config)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f"{path.suffix}.tmp.{os.getpid()}.{threading.get_ident()}")
        tmp.write_text(json.dumps(config, indent=2), encoding="utf-8")
        # Keys are sensitive: owner read/write only where the OS honours it.
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        replace_with_retry(tmp, path)
        forget_cached(path)


def _repo_key(repo_path: Path | str) -> str:
    return str(Path(repo_path).resolve())


def base_url_trusted(repo_path: Path | str | None, url: str) -> bool:
    """Whether the user confirmed *url* for this repo (Settings, ``config set`` or a prompt)."""
    if repo_path is None:
        return False
    trusted = read_global_config().get("trusted_base_urls")
    if not isinstance(trusted, Mapping):
        return False
    urls = trusted.get(_repo_key(repo_path))
    return isinstance(urls, list) and url in urls


def base_url_confirmed(provider: str, url: str, repo_path: Path | str | None) -> bool:
    """Whether a key may go to *url*, whoever chose it.

    A loopback host, *provider*'s own API over https, a URL the user confirmed
    for this repo, or the one they export for *provider*.
    """
    if base_url_trusted(repo_path, url):
        return True
    try:
        return (
            # The form a refusal prints, so the command it gives confirms this URL.
            base_url_trusted(repo_path, _printed_url(url))
            or _is_loopback(url)
            or _is_public_host(provider, url)
            or _is_exported(provider, url)
        )
    except ValueError:  # not a URL at all
        return False


def same_url(a: str | None, b: str | None) -> bool:
    """Whether two base URLs are one address: a slash at the end makes no difference."""
    return (a or "").rstrip("/") == (b or "").rstrip("/")


def _is_exported(provider: str, url: str) -> bool:
    """Whether the user's own environment names *url* for *provider*.

    How a CI job, which has nobody to ask, confirms an address in ``config.yaml``.
    """
    hit = first_env(PROVIDER_BASE_URL_ENVS.get(provider, ()))
    return hit is not None and hit.env_file is None and same_url(hit.value, url)


def trust_base_url(repo_path: Path | str, url: str) -> None:
    """Record that the user chose *url* for this repo, so keys may go there."""
    if base_url_trusted(repo_path, url):
        return

    def change(config: dict[str, Any]) -> None:
        trusted = config.get("trusted_base_urls")
        if not isinstance(trusted, dict):
            trusted = config["trusted_base_urls"] = {}
        urls = trusted.setdefault(_repo_key(repo_path), [])
        if url not in urls:
            urls.append(url)

    update_global_config(change)


def server_base_url(repo_path: Path | str | None, provider: str) -> str | None:
    """The address a server-wide credential set for *provider* in this repo, if any."""
    if repo_path is None:
        return None
    recorded = read_global_config().get("server_base_urls")
    urls = recorded.get(_repo_key(repo_path)) if isinstance(recorded, Mapping) else None
    return _clean(urls.get(provider)) if isinstance(urls, Mapping) else None


def record_server_base_url(repo_path: Path | str, provider: str, url: str | None) -> None:
    """Remember *url* as set over the server's API; ``None`` forgets it.

    Weaker than :func:`trust_base_url`: it covers *provider* alone, and only
    the keys :func:`guard_base_url` lets follow it.
    """
    if server_base_url(repo_path, provider) == url:
        return

    def change(config: dict[str, Any]) -> None:
        recorded = config.get("server_base_urls")
        if not isinstance(recorded, dict):
            recorded = config["server_base_urls"] = {}
        urls = recorded.setdefault(_repo_key(repo_path), {})
        if url:
            urls[provider] = url
        else:
            urls.pop(provider, None)

    update_global_config(change)


def read_repo_config(repo_path: Path | str | None) -> Mapping[str, Any]:
    """The parsed ``.repowise/config.yaml``, ``{}`` when absent or broken."""
    if repo_path is None:
        return {}
    return cached_read(Path(repo_path) / ".repowise" / "config.yaml", _parse_repo_config)


def read_repo_env(repo_path: Path | str | None) -> Mapping[str, str]:
    """The parsed ``.repowise/.env``, never merged into ``os.environ``."""
    if repo_path is None:
        return {}
    return cached_read(Path(repo_path) / ".repowise" / ".env", _parse_repo_env)


class EnvHit(NamedTuple):
    """One variable's value for a repo, and where it came from."""

    value: str
    var: str
    #: The ``.env`` that holds it, ``None`` when the user exported it.
    env_file: Path | None
    #: Whether ``os.environ`` has it: exported, or put there by ``load_dotenv``.
    live: bool


def first_env(names: Iterable[str], *repos: Path | str | None) -> EnvHit | None:
    """The first of the aliases *names* that is set for *repos*; blanks are unset.

    What the user exported, then the ``.repowise/.env`` of each of *repos*, then
    what any other repo's ``.env`` supplied: a workspace command loads the
    primary repo's file, which serves a member that has no value of its own.
    Each source is asked for every alias, in order, before the next.
    """
    from repowise.core.repo_env import supplied_by_dotenv

    names = tuple(names)
    supplied = {name: supplied_by_dotenv(name) for name in names}
    for name in names:
        value = _clean(os.environ.get(name))
        if value and supplied[name] is None:
            return EnvHit(value, name, None, True)
    loaded = {
        name: EnvHit(hit.value.strip(), name, hit.env_file, not hit.withheld)
        for name, hit in supplied.items()
        if hit
    }
    for repo in filter(None, repos):
        env_file = Path(repo) / ".repowise" / ".env"
        overlay = read_repo_env(repo)
        for name in names:
            hit = loaded.get(name)
            if hit and hit.env_file.resolve() == env_file.resolve():
                return hit
            value = _clean(overlay.get(name))
            if value:
                return EnvHit(value, name, env_file, False)
    return next(iter(loaded.values()), None)


def repo_getenv(repo_path: Path | str | None) -> EnvLookup:
    """One variable for *repo_path*, in the order :func:`first_env` states."""

    def getenv(name: str) -> str | None:
        hit = first_env((name,), repo_path)
        return hit.value if hit else None

    return getenv


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LLMSelection:
    """The resolved provider, model and endpoint, and where each came from.

    Sources: the override label (``"flag"``, ``"request"``, or an env name for
    an override variable), ``"config.yaml"``, ``"global"``,
    ``"env:<VAR>"``, ``"default"``, ``"autodetect"``. ``None`` when unset.
    """

    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    provider_source: str | None = None
    model_source: str | None = None
    base_url_source: str | None = None

    @property
    def provenance(self) -> dict[str, str | None]:
        return {
            "provider": self.provider_source,
            "model": self.model_source,
            "base_url": self.base_url_source,
        }

    @property
    def display_base_url(self) -> str | None:
        """``base_url`` safe to show: any user name or password removed."""
        return without_credentials(self.base_url) if self.base_url else None

    def describe(self) -> str:
        """One line for a CLI summary, e.g. ``openai (config.yaml), model x (default)``."""
        if not self.provider:
            return "no provider"
        text = f"{self.provider} ({self.provider_source})"
        if self.model:
            text += f", model {self.model} ({self.model_source})"
        if self.base_url:
            text += f", base URL {self.display_base_url} ({self.base_url_source})"
        return text


#: ``(value, source)`` from one precedence step, or ``None`` when it has nothing.
Found = tuple[str, str] | None
Step = Callable[[], Found]


def first_found(steps: Iterable[Step]) -> tuple[str | None, str | None]:
    """The first step's ``(value, source)``, walking *steps* in precedence order."""
    for step in steps:
        found = step()
        if found:
            return found
    return None, None


def found(value: Any, source: str) -> Found:
    """``(value, source)`` for a non-blank *value*, else ``None``."""
    text = _clean(value)
    return (text, source) if text else None


@dataclass(frozen=True, slots=True)
class _Layer:
    """One configured layer: what it names, and the label each field reports."""

    source: str
    provider: str | None
    model: str | None
    base_url: str | None = None
    provider_source: str | None = None
    model_source: str | None = None

    def names(self, chosen: str) -> bool:
        """Whether this layer's model and URL belong to *chosen*."""
        return self.provider is None or self.provider == chosen


@dataclass(frozen=True, slots=True)
class _Context:
    """Everything one resolution reads, gathered once."""

    override: _Layer
    repo: _Layer
    glob: _Layer
    env: _Layer
    repo_path: Path | str | None
    repo_config: Mapping[str, Any]
    global_config: Mapping[str, Any]
    getenv: EnvLookup
    known: Collection[str] | None

    @property
    def layers(self) -> tuple[_Layer, ...]:
        return (self.override, self.repo, self.glob, self.env)

    def counts(self, name: str | None) -> bool:
        return bool(name) and (self.known is None or name in self.known)


def _context(
    repo_path: Path | str | None,
    override: _Layer,
    known: Collection[str] | None,
    repo_layer: Mapping[str, Any] | None,
    ignore_repo_choice: bool = False,
) -> _Context:
    getenv = repo_getenv(repo_path)
    if repo_layer is not None and repo_path is None:
        cfg, repo_source = repo_layer, GLOBAL_CONFIG_FILENAME
    else:
        cfg, repo_source = read_repo_config(repo_path), "config.yaml"
    glob = read_global_config()
    own = {} if ignore_repo_choice else cfg
    return _Context(
        override=override,
        repo=_Layer(repo_source, _clean(own.get("provider")), _clean(own.get("model"))),
        glob=_Layer(
            "global",
            _clean(glob.get("active_provider")),
            _clean(glob.get("active_model")),
            _clean(glob.get("active_base_url")),
        ),
        env=_Layer(
            "env",
            getenv("REPOWISE_PROVIDER"),
            getenv("REPOWISE_MODEL"),
            provider_source="env:REPOWISE_PROVIDER",
            model_source="env:REPOWISE_MODEL",
        ),
        repo_path=repo_path,
        repo_config=cfg,
        global_config=glob,
        getenv=getenv,
        known=known,
    )


def resolve_llm(
    repo_path: Path | str | None = None,
    *,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    override_source: str = "flag",
    known: Collection[str] | None = None,
    autodetect: bool = True,
    repo_layer: Mapping[str, Any] | None = None,
    ignore_repo_choice: bool = False,
) -> LLMSelection:
    """Resolve the provider, model and base URL for *repo_path*.

    ``provider`` / ``model`` / ``base_url`` are the explicit choice, labelled
    ``override_source``. A model only applies to the provider it was chosen
    with: a layer naming a different provider contributes nothing, so a flag
    switching provider never inherits the repo's model for another provider.
    ``known`` limits which provider names count (the server's catalog), and
    ``autodetect=False`` stops at the configured layers. ``repo_layer`` stands
    in for ``config.yaml`` for a repo with no checkout to hold one (the
    server's stored choice for it), labelled ``provider_config.json``.
    ``ignore_repo_choice`` skips the repo's own ``provider`` / ``model``: what
    the repo would use if it named none.
    """
    override = _Layer(override_source, _clean(provider), _clean(model), _clean(base_url))
    ctx = _context(repo_path, override, known, repo_layer, ignore_repo_choice)
    chosen, chosen_source = first_found(_provider_steps(ctx, autodetect))
    if chosen is None:
        return LLMSelection()
    resolved_model, model_source = first_found(_model_steps(ctx, chosen))
    resolved_url, url_source = first_found(_base_url_steps(ctx, chosen))
    return LLMSelection(
        provider=chosen,
        model=resolved_model,
        base_url=resolved_url,
        provider_source=chosen_source,
        model_source=model_source,
        base_url_source=url_source,
    )


def _provider_steps(ctx: _Context, autodetect: bool) -> list[Step]:
    steps: list[Step] = [
        lambda layer=layer: (
            found(layer.provider, layer.provider_source or layer.source)
            if ctx.counts(layer.provider)
            else None
        )
        for layer in ctx.layers
    ]
    if autodetect:
        steps.append(lambda: found(_autodetect(ctx), "autodetect"))
    return steps


def _model_steps(ctx: _Context, chosen: str) -> list[Step]:
    steps: list[Step] = [
        lambda layer=layer: (
            found(layer.model, layer.model_source or layer.source) if layer.names(chosen) else None
        )
        for layer in ctx.layers
    ]
    spec = PROVIDER_SPECS.get(chosen)
    steps.append(lambda: found(spec.default_model, "default") if spec else None)
    return steps


def _base_url_steps(ctx: _Context, chosen: str) -> list[Step]:
    section = ctx.repo_config.get(chosen)
    repo_url = section.get("base_url") if isinstance(section, Mapping) else None
    return [
        lambda: (
            found(ctx.override.base_url, ctx.override.source)
            if ctx.override.names(chosen)
            else None
        ),
        lambda: found(repo_url, ctx.repo.source),
        lambda: found(ctx.glob.base_url, "global") if ctx.glob.provider == chosen else None,
        lambda: env_base_url(chosen, ctx.repo_path),
    ]


def env_base_url(provider: str, repo_path: Path | str | None) -> Found:
    """*provider*'s address from its variables, as an LLM and an embedder both read it."""
    hit = first_env(PROVIDER_BASE_URL_ENVS.get(provider, ()), repo_path)
    return (hit.value, f"env:{hit.var}") if hit else None


def _credentialed(ctx: _Context) -> Iterable[str]:
    keys = ctx.global_config.get("keys")
    stored = keys if isinstance(keys, Mapping) else {}
    for name in PROVIDER_AUTODETECT_ORDER:
        if not ctx.counts(name):
            continue
        if provider_credentials_present(name, ctx.getenv) or _clean(stored.get(name)):
            yield name


def _autodetect(ctx: _Context) -> str | None:
    return next(iter(_credentialed(ctx)), None)


def credentialed_providers(repo_path: Path | str | None = None) -> tuple[str, ...]:
    """Every provider auto-detection could pick for *repo_path*, in its order.

    The same keys and order :func:`resolve_llm` reads (process env, the repo's
    ``.env``, stored keys), so a picker that defaults to the first of these
    agrees with what ``--yes`` would run.
    """
    return tuple(_credentialed(_context(repo_path, _Layer("flag", None, None), None, None)))


def resolve_api_key(
    provider: str,
    repo_path: Path | str | None = None,
    *,
    base_url_source: str | None = None,
) -> tuple[str | None, str | None]:
    """``(key, source)``: the environment (:func:`first_env`), then the stored key.

    With *base_url_source*, the ``.env`` that chose the address comes ahead of
    the repo's own, so a gateway keeps the key saved beside it.
    """
    env_vars = PROVIDER_API_KEY_ENVS.get(provider, ())
    hit = first_env(env_vars, address_repo(base_url_source, repo_path), repo_path)
    if hit:
        return hit.value, f"env:{hit.var}" if hit.live else REPO_ENV_SOURCE
    value = stored_key(provider)
    return (value, GLOBAL_CONFIG_FILENAME) if value else (None, None)


def stored_key(provider: str) -> str | None:
    """The key ``provider_config.json`` holds for *provider*."""
    keys = read_global_config().get("keys")
    return _clean(keys.get(provider)) if isinstance(keys, Mapping) else None


def sdk_credential_var(provider: str) -> str | None:
    """The exported variable *provider*'s SDK sends beside the key, if one is set."""
    spec = PROVIDER_SPECS.get(provider)
    names = spec.extra_credential_envs if spec else ()
    return next((name for name in names if _clean(os.environ.get(name))), None)


def provider_ready(provider: str, repo_path: Path | str | None = None) -> bool:
    """Whether *provider* has what it needs, counting stored keys too."""
    return provider_is_usable(provider, repo_getenv(repo_path)) or bool(
        resolve_api_key(provider, repo_path)[0]
    )


def llm_provider_kwargs(
    selection: LLMSelection, repo_path: Path | str | None = None
) -> dict[str, Any]:
    """Constructor kwargs for *selection*: model, key, base URL, repo path."""
    if not selection.provider:
        raise ValueError("No provider to build")
    # The registry still owns the name -> repo_path mapping; key and URL come
    # from the chains above, so its env reads are switched off.
    kwargs = provider_kwargs(
        selection.provider,
        model=selection.model,
        repo_path=repo_path,
        getenv=lambda _name: None,
    )
    api_key, _source = resolve_api_key(
        selection.provider, repo_path, base_url_source=selection.base_url_source
    )
    if selection.base_url:
        api_key = guard_base_url(
            selection.provider,
            selection.base_url,
            selection.base_url_source,
            repo_path,
            api_key,
        )
        kwargs["base_url"] = selection.base_url
    if api_key:
        kwargs["api_key"] = api_key
    return kwargs


def unconfirmed_address(
    selection: LLMSelection, repo_path: Path | str | None = None
) -> UntrustedBaseUrlError | None:
    """The refusal a run with *selection* would stop on, else ``None``. No network."""
    if not selection.provider or not selection.base_url:
        return None
    try:
        llm_provider_kwargs(selection, repo_path)
    except UntrustedBaseUrlError as refusal:
        return refusal
    except ValueError:
        return None
    return None


def checkout_file(base_url_source: str | None, repo_path: Path | str | None) -> Path | None:
    """The checkout file that chose a base URL, ``None`` when the user did.

    *base_url_source* is :attr:`LLMSelection.base_url_source`. A variable in
    ``os.environ`` needs no check: the user exported it, or ``load_dotenv``
    found it confirmed.
    """
    source = base_url_source or ""
    folder = Path(repo_path) / ".repowise" if repo_path is not None else None
    if source == "config.yaml":
        return folder / "config.yaml" if folder else None
    hit = _address_hit(source, repo_path)
    return hit.env_file if hit and not hit.live else None


def _address_hit(base_url_source: str | None, repo_path: Path | str | None) -> EnvHit | None:
    """The variable behind an ``env:VAR`` base URL source."""
    kind, _, var = (base_url_source or "").partition(":")
    return first_env((var,), repo_path) if kind == "env" else None


def address_repo(base_url_source: str | None, repo_path: Path | str | None) -> Path | None:
    """The repo whose ``.env`` chose a base URL, ``None`` when no ``.env`` did."""
    hit = _address_hit(base_url_source, repo_path)
    return hit.env_file.parent.parent if hit and hit.env_file else None


def guard_base_url(
    provider: str,
    url: str,
    source: str | None,
    repo_path: Path | str | None,
    key: str | None,
) -> str | None:
    """The key to send to *url*; refuses it when *key* may not go there.

    The one check for LLM providers and embedders. Raises
    :class:`UntrustedBaseUrlError`; see :func:`check_repo_base_url` for an
    address a checkout chose and :func:`_server_address_key` for one set over
    the server's API.
    """
    chosen_in = checkout_file(source, repo_path)
    if chosen_in is None:
        return key
    # A workspace command loads the primary repo's .env for every member, so
    # the repo that chose the URL is not always the one being resolved.
    repo = chosen_in.parent.parent
    if server_base_url(repo, provider) == url and not base_url_confirmed(provider, url, repo):
        return _server_address_key(provider, url, repo, key)
    var = (source or "").removeprefix("env:") if chosen_in.name == ".env" else None
    has_key = bool(key or sdk_credential_var(provider))
    check_repo_base_url(provider, url, repo, has_key=has_key, env_var=var)
    return key


def _server_address_key(provider: str, url: str, repo: Path, key: str | None) -> str | None:
    """The key for an address set over the server's API: one stored there, or none.

    A key from the environment or a ``.env`` needs the address confirmed on
    this machine, whichever of the two was there first.
    """
    if key in (None, stored_key(provider)) and sdk_credential_var(provider) is None:
        spec = PROVIDER_SPECS.get(provider)
        # Given no key, such an SDK would look one up in the environment.
        return key or (LOCAL_SERVER_API_KEY if spec and spec.finds_vendor_keys else None)
    shown = _printed_url(url)
    word, note = _pasteable(shown)
    raise UntrustedBaseUrlError(
        provider,
        shown,
        repo,
        f"The {provider} address {displayed_url(shown)} was set "
        "over the server's API, so only a key saved in Settings goes there, and your API "
        f"key was not sent. To use it with this key, run `repowise config set "
        f"{provider}.base_url {word}` yourself in a terminal in {repo}{note}.",
    )


class UntrustedBaseUrlError(ValueError):
    """A checkout's own settings point requests at a host nobody here confirmed.

    ``trust_base_url(error.repo_path, error.url)`` is the confirmation it asks for.
    """

    def __init__(self, provider: str, url: str, repo_path: Path | str | None, message: str) -> None:
        super().__init__(message)
        self.provider = provider
        self.url = url
        self.repo_path = repo_path


def check_repo_base_url(
    provider: str,
    url: str,
    repo_path: Path | str | None,
    *,
    has_key: bool,
    env_var: str | None = None,
) -> None:
    """Refuse a base URL from *repo_path*'s settings nobody on this machine confirmed.

    ``config.yaml`` and ``.repowise/.env`` (*env_var* names its variable) can
    both come with a clone, so the address is the user's choice only once
    :func:`base_url_confirmed` says so. Where the key is kept makes no
    difference, and with no key (*has_key*) the request still carries code.
    """
    if env_var is None:
        try:
            validate_base_url(url)
        except ValueError as exc:
            raise ValueError(f"{provider} base_url in .repowise/config.yaml: {exc}") from None
    if base_url_confirmed(provider, url, repo_path):
        return
    shown = _printed_url(url)
    where, here = "This repo's .repowise/config.yaml", "in this repo"
    if env_var:
        where, here = f"{env_var} in {repo_path}'s .repowise/.env", f"in {repo_path}"
    word, note = _pasteable(shown)
    unsent = "your API key was not sent there" if has_key else "nothing was sent there"
    raise UntrustedBaseUrlError(
        provider,
        shown,
        repo_path,
        f"{where} sends {provider} requests to {displayed_url(shown)}, which has not been confirmed on "
        f"this machine, so {unsent}. To confirm it, run `repowise config set "
        f"{provider}.base_url {word}` yourself in a terminal {here}{note}.",
    )


#: An address made only of characters that cmd.exe, PowerShell and POSIX shells
#: all take literally. ``~`` is special only where a word starts.
_SHELL_SAFE = re.compile(r"https?://[A-Za-z0-9._~:/-]+")


def _pasteable(shown: str) -> tuple[str, str]:
    """``(word, note)`` that put *shown* into a command to paste.

    The address comes from a checkout, so it joins the command only when no
    shell gives any of it a meaning; quoting differs from shell to shell.
    """
    if _SHELL_SAFE.fullmatch(shown) and displayed_url(shown) == shown:
        return shown, ""
    return "<url>", ", with that address as <url>"


def _with_scheme(url: str) -> str:
    """*url*, or ``http://`` before a bare ``host:port`` such as OLLAMA_BASE_URL may hold."""
    return url if "://" in url else f"http://{url}"


def displayed_url(url: str) -> str:
    """*url* safe to show: no key in it, and control characters quoted."""
    text = redact_secrets(url)
    return text if text.isprintable() else repr(text)


def _printed_url(url: str) -> str:
    """*url* as a refusal prints it and ``repowise config set`` then records it."""
    return without_credentials(_with_scheme(url))


def _is_public_host(provider: str, url: str) -> bool:
    """Whether *url* is *provider*'s own API, over https on its usual port."""
    spec = PROVIDER_SPECS.get(provider)
    parsed = urlparse(url)
    return (
        spec is not None
        and parsed.scheme == "https"
        and parsed.netloc.lower().removesuffix(":443") in spec.public_hosts
    )


def _is_loopback(url: str) -> bool:
    host = (urlparse(_with_scheme(url)).hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def without_credentials(url: str) -> str:
    """*url* with any ``user:password@`` removed, for display and errors."""
    parsed = urlparse(url)
    if not (parsed.username or parsed.password):
        return url
    host = parsed.hostname or ""
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    return parsed._replace(netloc=netloc).geturl()


# ---------------------------------------------------------------------------
# Writing a repo's selection
# ---------------------------------------------------------------------------

#: "Leave this field as it is", distinct from ``None`` (clear it).
UNSET: Any = object()


def validate_base_url(value: str | None) -> str | None:
    """A trimmed ``http(s)://host...`` URL without credentials, or ``None`` for empty."""
    text = _clean(value)
    if text is None:
        return None
    try:
        parsed = urlparse(text)
    except ValueError as exc:
        # urlparse can quote the address, a password or key included.
        reason = "Base URL could not be read" if "@" in text else redact_secrets(str(exc))
        raise ValueError(reason) from None
    if parsed.username or parsed.password:
        raise ValueError(
            "Base URL must not contain a user name or password. "
            "Save the API key in Settings or .repowise/.env instead."
        )
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        # With no "//", urlparse finds no user name, so one can still be in here.
        got = "" if "@" in text else f", got {redact_secrets(text)!r}"
        raise ValueError(f"Base URL must start with http:// or https:// and name a host{got}")
    return text


def apply_llm_selection(
    config: dict[str, Any],
    provider: str,
    model: str | None,
    base_url: Any = UNSET,
) -> dict[str, Any]:
    """Set provider/model (and optionally ``<provider>.base_url``) in *config*.

    ``model=None`` removes the key so the provider's default applies. Leaving
    ``base_url`` out keeps the section as it is; ``None`` or ``""`` clears it.
    """
    config["provider"] = provider
    if model:
        config["model"] = model
    else:
        config.pop("model", None)
    if base_url is not UNSET:
        current = config.get(provider)
        section = dict(current) if isinstance(current, Mapping) else {}
        if base_url:
            section["base_url"] = base_url
        else:
            section.pop("base_url", None)
        if section:
            config[provider] = section
        else:
            config.pop(provider, None)
    return config


def inherits_default(repo_path: Path | str | None, provider: str, model: str | None) -> bool:
    """Whether *provider* / *model* are what *repo_path* uses with no choice of its own.

    The default is the configured one every repo shares: ``provider_config.json``
    or ``REPOWISE_PROVIDER``. Auto-detection is not one: it follows whichever
    keys are present, so a provider it picked is not something to keep following.
    """
    shared = resolve_llm(repo_path, autodetect=False, ignore_repo_choice=True)
    return shared.provider is not None and (shared.provider, shared.model) == (
        _clean(provider),
        _clean(model),
    )


def found_key_provider(repo_path: Path | str | None) -> str | None:
    """The provider *repo_path* resolves to only because its key was found, else ``None``.

    A key is not a choice: the repo's config.yaml, the global default and
    ``REPOWISE_PROVIDER`` each name a provider, a key exported for another tool does not.
    """
    selection = resolve_llm(repo_path)
    return selection.provider if selection.provider_source == "autodetect" else None


def background_model_allowed(repo_path: Path | str) -> bool:
    """Whether work nobody started by hand may call the model *repo_path* resolves to.

    Not with a key that was only found, unless that provider already wrote this wiki.
    """
    found = found_key_provider(repo_path)
    return found is None or _wrote_the_wiki(found, repo_path)


def answers_allowed(provider: str, repo_path: Path | str | None) -> bool:
    """Whether a question may be answered with *provider*, which no setting names.

    Yes when its key is kept where only repowise reads it (``.repowise/.env``, the
    key store) or when it already wrote this wiki. A key exported for another tool is
    neither, so asking leaves it alone.
    """
    from repowise.core.repo_env import supplied_by_dotenv

    saved = read_repo_env(repo_path)

    def getenv(name: str) -> str | None:
        hit = supplied_by_dotenv(name)
        return _clean(saved.get(name)) or (hit.value if hit else None)

    keys = read_global_config().get("keys")
    stored = _clean(keys.get(provider)) if isinstance(keys, Mapping) else None
    return bool(
        stored
        or provider_credentials_present(provider, getenv)
        or (repo_path is not None and _wrote_the_wiki(provider, repo_path))
    )


def _wrote_the_wiki(provider: str, repo_path: Path | str) -> bool:
    from repowise.core.docs_mode import resolve_docs_mode
    from repowise.core.workspace.state import read_repo_state

    state = read_repo_state(Path(repo_path))
    return resolve_docs_mode(state) == "llm" and state.get("provider") in (None, provider)


def unused_key_line(provider: str, repo_path: Path | str | None, command: str) -> str:
    """One line: the key that was found, why it was not used, and *command*, which uses it."""
    _key, source = resolve_api_key(provider, repo_path)
    if source is None:
        # No key to name (Ollama is found by its URL).
        spec = PROVIDER_SPECS.get(provider)
        named = next(iter(spec.required_envs), provider) if spec else provider
    elif source.startswith("env:"):
        named = source.removeprefix("env:")
    else:
        named = f"a key for {provider} in {source}"
    chosen = resolve_llm(repo_path, autodetect=False).provider
    why = f"{chosen} is the chosen provider and is not ready to use" if chosen else "no model was chosen"
    return f"Found {named}. Not used, because {why}. To use it: `{command}`"


def record_index_selection(
    config: dict[str, Any], repo_path: Path | str, provider: str, model: str | None
) -> dict[str, Any]:
    """Record in *config* the provider/model an index run used, if the repo chose them.

    A run that used the shared default records nothing, so the repo keeps
    following that default when it changes (#5709). A choice *config* already
    names is kept when the run used it, and removed when the run used the
    default instead: only a flag naming the default gets a run past it.
    """
    if not inherits_default(repo_path, provider, model):
        return apply_llm_selection(config, provider, model)
    if config.get("provider") != provider or config.get("model") not in (None, model):
        config.pop("provider", None)
        config.pop("model", None)
    return config


def save_repo_llm_selection(
    repo_path: Path | str,
    provider: str,
    model: str | None,
    base_url: Any = UNSET,
) -> None:
    """Persist a selection into ``.repowise/config.yaml``, keeping other keys.

    A broken file raises :class:`~repowise.core.repo_config.RepoConfigError`
    and is left untouched, never overwritten with only these keys.
    """
    from repowise.core.repo_config import load_repo_config, save_repo_config

    config = load_repo_config(repo_path)
    save_repo_config(repo_path, apply_llm_selection(config, provider, model, base_url))


def write_provider_setting(repo_path: Path | str, key: str, value: str | None) -> None:
    """Write ``provider``; ``None`` removes it. The settings-registry writer.

    A model id belongs to one provider, so a new provider drops a model saved
    for the old one and the new provider's default applies; picking the same
    provider again keeps it.
    """
    from repowise.core.providers.llm.registry import list_providers
    from repowise.core.repo_config import load_repo_config, save_repo_config

    config = load_repo_config(repo_path)
    if value is None:
        config.pop("provider", None)
        config.pop("model", None)
    else:
        known = list_providers()
        if value not in known:
            raise ValueError(f"provider: unknown {value!r}; known: {', '.join(known)}")
        keep = config.get("model") if config.get("provider") == value else None
        apply_llm_selection(config, value, keep)
    save_repo_config(repo_path, config)


__all__ = [
    "REPO_ENV_SOURCE",
    "UNSET",
    "LLMSelection",
    "UntrustedBaseUrlError",
    "apply_llm_selection",
    "background_model_allowed",
    "base_url_trusted",
    "cached_read",
    "check_repo_base_url",
    "clear_cache",
    "credentialed_providers",
    "displayed_url",
    "first_found",
    "forget_cached",
    "found",
    "found_key_provider",
    "global_config_path",
    "inherits_default",
    "llm_provider_kwargs",
    "provider_ready",
    "read_global_config",
    "read_repo_config",
    "read_repo_env",
    "record_index_selection",
    "record_server_base_url",
    "repo_getenv",
    "resolve_api_key",
    "resolve_llm",
    "same_url",
    "save_repo_llm_selection",
    "sdk_credential_var",
    "server_base_url",
    "stored_key",
    "trust_base_url",
    "unconfirmed_address",
    "update_global_config",
    "validate_base_url",
    "without_credentials",
    "write_provider_setting",
]
