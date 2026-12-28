"""docker-compose: a service is the repo its build context (or image) names.

``services.catalogue.build.context: ../catalogue`` puts the name ``catalogue``
in the repo at that path; a ``dockerfile`` narrows it to the Dockerfile's
directory. A service with no build names a repo only through its image's
basename (``org/cart:1.2`` -> ``cart``), as does a build context that is
missing or empty on disk (an uninitialised submodule, the service checked out
as its own repo). ``container_name``
and ``hostname`` are the same container under another name. Every
``environment`` value that reads as an address (``CATALOGUE_URL:
http://catalogue:8080``) makes its key a reference to that host. A
``${VAR-default}`` or ``${VAR:-default}`` reads as its default, the value
compose uses when nothing sets the variable.

Every service is also a :class:`.base.Workload`, filled from the ``.env`` file beside
the compose file as compose itself does: ``${KEY}``, or a key given with no value. What
it builds, its image and its ports take the file as it is on disk. Its ``environment``
takes the file as committed, so every checkout gives the same connections, and keeps only
hosts (:func:`.base.host_beside_secrets`), as the file may hold secrets. The claims above
are made from the compose file alone: :mod:`.env_file` makes those of ``.env``.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

from .base import (
    MAX_VALUE,
    Claim,
    ServiceNameSource,
    SourceFile,
    Workload,
    config_hosts,
    env_claims,
    host_beside_secrets,
    image_name,
    join_config_path,
    port_numbers,
    with_defaults,
)
from .env_file import env_values
from .yaml_docs import load_yaml_docs

# A default may hold a variable whose own default holds one: ``${A:-${B:-${C}}}``.
_DEFAULT = r"[^{}]*"
for _ in range(2):
    _DEFAULT = rf"(?:[^{{}}]|\$\{{{_DEFAULT}\}})*"
# ``$$`` is a literal dollar, so it is matched first and kept.
_VARIABLE_RE = re.compile(rf"\$\$|\$\{{(\w+)(?:(:?[-?])({_DEFAULT}))?\}}|\$(\w+)")
_NAME_RE = re.compile(r"\$\{?(\w+)")
#: The parts of a service filled in from ``.env``, besides its ``environment``.
_FROM_ENV = frozenset({"build", "image", "ports", "expose"})


def _build_dir(build: Any, base: Path) -> Path | None:
    if isinstance(build, str):
        context, dockerfile = build, None
    elif isinstance(build, dict):
        context, dockerfile = build.get("context", "."), build.get("dockerfile")
    else:
        return None
    if not isinstance(context, str) or "$" in context or "://" in context or context.startswith("git@"):
        return None
    root = join_config_path(base, context)
    if not _has_files(root):
        return None
    if isinstance(dockerfile, str) and "$" not in dockerfile and "/" in dockerfile.replace("\\", "/"):
        return join_config_path(root, dockerfile).parent
    return root


def _has_files(where: Path) -> bool:
    # A missing or empty context (an uninitialised git submodule) builds nothing here.
    try:
        return next(where.iterdir(), None) is not None
    except (OSError, ValueError):
        return False


def _environment(env: Any) -> Iterator[tuple[str, str]]:
    if isinstance(env, dict):
        for key, value in env.items():
            if isinstance(value, str):
                yield str(key), value
    elif isinstance(env, list):
        for item in env:
            if isinstance(item, str) and "=" in item:
                key, value = item.split("=", 1)
                yield key, value


def _unset(env: Any) -> Iterator[str]:
    """The keys *env* gives no value: compose takes them from its own environment."""
    if isinstance(env, dict):
        yield from (str(key) for key, value in env.items() if value is None)
    elif isinstance(env, list):
        yield from (item for item in env if isinstance(item, str) and "=" not in item)


def _hosts(env: Any, values: dict[str, str], services: frozenset[str]) -> Iterator[tuple[str, str]]:
    """``(key, host)`` of each address in *env*, *values* filled in."""
    for key, written in _environment(env):
        filled = _with_env(written, values, defaults=True)
        if filled == _with_env(written, {}, defaults=True):
            yield from config_hosts([(key, with_defaults(filled))])
        # A host the compose file spells itself is no secret, whatever its port is.
        elif host := host_beside_secrets(
            key, filled, services | {written.partition(":")[0].lower()}
        ):
            yield key, host
    for key in _unset(env):
        if host := host_beside_secrets(key, values.get(key, ""), services):
            yield key, host


def _service_claims(svc: str, conf: dict[str, Any], base: Path) -> Iterator[Claim]:
    names = {svc.lower()}
    for key in ("container_name", "hostname"):
        value = conf.get(key)
        # A dotted hostname is a public name the container answers to, not a service name.
        if isinstance(value, str) and "$" not in value and "." not in value:
            names.add(value.lower())
    at = _build_dir(conf["build"], base) if "build" in conf else None
    image = conf.get("image")
    aliases = () if at is not None or not isinstance(image, str) else (image_name(image),)
    aliases = tuple(a for a in aliases if a)
    if at is not None or aliases:
        for name in sorted(names):
            yield Claim(name=name, at=at, aliases=aliases)
    yield from env_claims((k, with_defaults(v)) for k, v in _environment(conf.get("environment")))


def _ports(conf: dict[str, Any]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """``(inside, on the machine)``: ``"8080:80/tcp"`` is 80 and 8080."""
    inside: list[Any] = list(conf.get("expose") or ()) if isinstance(conf.get("expose"), list) else []
    outside: list[Any] = []
    ports = conf.get("ports")
    for port in ports if isinstance(ports, list) else ():
        if isinstance(port, dict):
            inside.append(port.get("target"))
            outside.append(port.get("published"))
        else:
            parts = with_defaults(str(port)).split("/", 1)[0].split(":")
            inside.append(parts[-1])
            outside.extend(parts[-2:-1])
    return port_numbers(inside), port_numbers(outside)


def _with_env(value: Any, env: dict[str, str], *, defaults: bool = False, depth: int = 2) -> Any:
    """*value* with the ``${KEY}`` of *env* filled in, down to a port's own fields.

    Once, as compose does: a ``$`` in what is filled in is no variable. An unset key stays,
    and so does an empty one with a default for that (``:-``); with *defaults* its default
    is filled in.
    """

    def fill(m: re.Match[str]) -> str:
        found, rule = env.get(m.group(1) or m.group(4) or ""), m.group(2) or ""
        if found or (found is not None and not rule.startswith(":")):
            return found
        if not rule.endswith("-"):
            return m.group()
        default = _VARIABLE_RE.sub(fill, m.group(3))
        return default if defaults else f"${{{m.group(1)}{rule}{default}}}"

    if isinstance(value, str):
        size = len(value) + sum(len(env.get(name, "")) for name in _NAME_RE.findall(value))
        # Values made of each other can grow without end.
        return value if size > MAX_VALUE else _VARIABLE_RE.sub(fill, value)
    if depth and isinstance(value, dict):
        return {k: _with_env(v, env, depth=depth - 1) for k, v in value.items()}
    if depth and isinstance(value, list):
        return [_with_env(v, env, depth=depth - 1) for v in value]
    return value


def _dotenv(text: str, asked: set[str]) -> dict[str, str]:
    """What the ``.env`` holding *text* sets the names in *asked* to."""
    values: dict[str, str] = {}
    for key, value in env_values(text):
        value = value.strip()
        quote = value[:1] if value[:1] in ("'", '"') else ""
        if quote and (len(value) < 2 or value[-1] != quote):
            values.pop(key, None)  # ends on another line, or was cut at a ``#``
            continue
        value = value[len(quote) : len(value) - len(quote)]
        # A value may use the ones above it, but for one in single quotes.
        values[key] = value if quote == "'" else _with_env(value, values, defaults=True)
    return {key: values[key] for key in asked & values.keys()}


def _on_disk(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def _committed(path: Path) -> str:
    """The file at *path* as committed, there or not: as on disk with no git repo.

    An edit to a ``.env`` that is not committed starts no update.
    """
    from repowise.core.analysis.git_cli import run_git

    if not any((folder / ".git").exists() for folder in path.absolute().parents):
        return _on_disk(path)
    try:
        shown = run_git(["show", f"HEAD:./{path.name}"], path.parent)
    except (OSError, subprocess.SubprocessError):
        return ""
    return shown.stdout.removeprefix("\ufeff") if shown.returncode == 0 else ""


def _asked(services: list[dict[Any, Any]]) -> set[str]:
    """The names the environments of *services* take from a ``.env``."""
    names: set[str] = set()
    for conf in (c for group in services for c in group.values() if isinstance(c, dict)):
        env = conf.get("environment")
        names.update(_unset(env))
        names.update(name for _, value in _environment(env) for name in _NAME_RE.findall(value))
    return names


def _workload(
    svc: str, conf: dict[str, Any], base: Path, values: dict[str, str], services: frozenset[str]
) -> Workload | None:
    build, image = conf.get("build"), conf.get("image")
    at = _build_dir(build, base) if build is not None else None
    if at is None and not isinstance(image, str):
        return None
    dockerfile = build.get("dockerfile") if isinstance(build, dict) else None
    if isinstance(dockerfile, str) and "$" in dockerfile:
        at = None  # one of the folder's Dockerfiles, not known which
    named = at is not None and isinstance(dockerfile, str)
    command = conf.get("command")
    words = command if isinstance(command, list) else [command] if isinstance(command, str) else []
    ports, host_ports = _ports(conf)
    return Workload(
        name=svc.lower(),
        at=at,
        dockerfile=join_config_path(base, build.get("context", ".")).joinpath(dockerfile)
        if named
        else None,
        image=with_defaults(image) if isinstance(image, str) else "",
        command=" ".join(map(str, words)),
        ports=ports,
        host_ports=host_ports,
        hosts=tuple(_hosts(conf.get("environment"), values, services)),
    )


def _run_to_the_end(services: dict[Any, Any]) -> set[str]:
    """The services another one waits for to finish, such as a migration: they run once.

    Ceiling: a wait stated in another compose file (an override) is not seen.
    """
    waits = [conf.get("depends_on") for conf in services.values() if isinstance(conf, dict)]
    return {
        name
        for wait in waits
        if isinstance(wait, dict)
        for name, how in wait.items()
        if isinstance(how, dict) and how.get("condition") == "service_completed_successfully"
    }


def read(file: SourceFile) -> Iterable[Claim | Workload]:
    docs = [doc.get("services") for doc in load_yaml_docs(file.text) if isinstance(doc, dict)]
    stacks = [services for services in docs if isinstance(services, dict)]
    dotenv = file.path.parent / ".env"
    named, asked = set(_NAME_RE.findall(file.text)), _asked(stacks)
    env = _dotenv(_on_disk(dotenv), named) if named else {}
    shared = _dotenv(_committed(dotenv), asked) if asked else {}
    for services in stacks:
        called = frozenset(str(name).lower() for name in services)
        once = _run_to_the_end(services)
        for svc, conf in services.items():
            if isinstance(svc, str) and isinstance(conf, dict):
                yield from _service_claims(svc, conf, file.path.parent)
                filled = {k: _with_env(v, env) if k in _FROM_ENV else v for k, v in conf.items()}
                workload = _workload(svc, filled, file.path.parent, shared, called)
                if workload is not None:
                    yield replace(workload, once=svc in once)


SOURCE = ServiceNameSource(
    name="compose",
    filenames=("docker-compose*.yml", "docker-compose*.yaml", "compose*.yml", "compose*.yaml"),
    marker="services",
    read=read,
)
