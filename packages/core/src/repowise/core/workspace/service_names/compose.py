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

Every service is also a :class:`.base.Workload`. What it builds, its image and its
ports may use the ``.env`` file beside the compose file, as compose itself does; no
other value of that file is read into a workload, as it may be a secret.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

from .base import (
    Claim,
    ServiceNameSource,
    SourceFile,
    Workload,
    config_hosts,
    env_claims,
    image_name,
    join_config_path,
    port_numbers,
    with_defaults,
)
from .env_file import env_values
from .yaml_docs import load_yaml_docs

# ``$$`` is a literal dollar, so it is matched first and kept.
_VARIABLE_RE = re.compile(r"\$\$|\$\{(\w+)(:?[-?][^{}]*)?\}|\$(\w+)")
#: The parts of a service filled in from ``.env``.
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


def _with_env(value: Any, env: dict[str, str], depth: int = 2) -> Any:
    """*value* with the ``${KEY}`` of *env* filled in, down to a port's own fields.

    An unset key stays, and so does an empty one with a default for that (``:-``).
    """

    def fill(m: re.Match[str]) -> str:
        found = env.get(m.group(1) or m.group(3) or "")
        return m.group() if found is None or (not found and ":" in (m.group(2) or "")[:1]) else found

    if isinstance(value, str):
        return _VARIABLE_RE.sub(fill, value)
    if depth and isinstance(value, dict):
        return {k: _with_env(v, env, depth - 1) for k, v in value.items()}
    if depth and isinstance(value, list):
        return [_with_env(v, env, depth - 1) for v in value]
    return value


def _dotenv(folder: Path) -> dict[str, str]:
    try:
        text = (folder / ".env").read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return {}
    return {key: value.strip().strip("'\"") for key, value in env_values(text)}


def _command(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value] if isinstance(value, str) else []


def _ending(services: dict[Any, Any]) -> set[str]:
    """The services another one waits for to end: a migration, a seed."""
    waits = [conf.get("depends_on") for conf in services.values() if isinstance(conf, dict)]
    return {
        str(name)
        for on in waits
        if isinstance(on, dict)
        for name, how in on.items()
        if isinstance(how, dict) and how.get("condition") == "service_completed_successfully"
    }


def _workload(svc: str, conf: dict[str, Any], base: Path) -> Workload | None:
    build, image = conf.get("build"), conf.get("image")
    at = _build_dir(build, base) if build is not None else None
    if at is None and not isinstance(image, str):
        return None
    dockerfile = build.get("dockerfile") if isinstance(build, dict) else None
    if isinstance(dockerfile, str) and "$" in dockerfile:
        at = None  # one of the folder's Dockerfiles, not known which
    named = at is not None and isinstance(dockerfile, str)
    words = [*_command(conf.get("entrypoint")), *_command(conf.get("command"))]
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
        hosts=config_hosts((k, with_defaults(v)) for k, v in _environment(conf.get("environment"))),
    )


def read(file: SourceFile) -> Iterable[Claim | Workload]:
    env = _dotenv(file.path.parent) if "$" in file.text else {}
    for doc in load_yaml_docs(file.text):
        services = doc.get("services") if isinstance(doc, dict) else None
        if not isinstance(services, dict):
            continue
        ending = _ending(services)
        for svc, conf in services.items():
            if isinstance(svc, str) and isinstance(conf, dict):
                yield from _service_claims(svc, conf, file.path.parent)
                filled = {k: _with_env(v, env) if k in _FROM_ENV else v for k, v in conf.items()}
                if (workload := _workload(svc, filled, file.path.parent)) is not None:
                    yield replace(workload, once=svc in ending)


SOURCE = ServiceNameSource(
    name="compose",
    filenames=("docker-compose*.yml", "docker-compose*.yaml", "compose*.yml", "compose*.yaml"),
    marker="services",
    read=read,
)
