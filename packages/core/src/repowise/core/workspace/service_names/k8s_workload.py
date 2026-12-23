"""Kubernetes workloads: each Deployment, StatefulSet, DaemonSet, CronJob and Job is a program that runs.

Its first container is the program: the image places it on code, and the command,
ports and environment are what it runs with. A Helm template does not parse as
YAML, so its control lines are dropped and each expression becomes a variable
nothing sets first.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any

from .base import (
    ServiceNameSource,
    SourceFile,
    Workload,
    config_hosts,
    known_image_name,
    port_numbers,
)
from .k8s_service import MANIFEST_FOLDERS
from .yaml_docs import load_yaml_docs

_KINDS = frozenset({"Deployment", "StatefulSet", "DaemonSet", "CronJob", "Job"})
_KIND_RE = re.compile(rf"^\s*(?:- )?kind:\s*(?:{'|'.join(sorted(_KINDS))})\b", re.MULTILINE)
_CONTROL_RE = re.compile(r"^\s*\{\{.*?\}\}\s*$", re.MULTILINE)
_EXPRESSION_RE = re.compile(r"\{\{.*?\}\}")
_UNKNOWN = "$value"
_DOCUMENT_RE = re.compile(r"^---.*$", re.MULTILINE)


def _docs(text: str) -> Iterator[Any]:
    if "{{" not in text:
        yield from load_yaml_docs(text)
        return
    # One document at a time: a template that still does not parse loses only itself.
    for part in _DOCUMENT_RE.split(_EXPRESSION_RE.sub(_UNKNOWN, _CONTROL_RE.sub("", text))):
        yield from load_yaml_docs(part)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _known(name: str) -> str:
    """What is written of *name*: ``$value-worker`` is ``worker``."""
    return name.replace(_UNKNOWN, "").strip("-").lower()


def _known_image(image: str) -> str:
    """*image* without its templated registry and tag, ``""`` when its name is templated."""
    if not known_image_name(image):
        return ""
    return "/".join(p for p in image.replace(_UNKNOWN, "").rstrip(":@").split("/") if p)


def _workload(doc: dict[str, Any]) -> Workload | None:
    spec = _dict(doc.get("spec"))
    schedule = spec.get("schedule") if doc["kind"] == "CronJob" else None
    if doc["kind"] == "CronJob":
        spec = _dict(_dict(spec.get("jobTemplate")).get("spec"))
    containers = _list(_dict(_dict(spec.get("template")).get("spec")).get("containers"))
    if not containers or not isinstance(containers[0], dict):
        return None
    main = containers[0]
    env = [e for e in _list(main.get("env")) if isinstance(e, dict)]
    ports = [p.get("containerPort") for p in _list(main.get("ports")) if isinstance(p, dict)]
    image = _known_image(str(main.get("image") or ""))
    name = _known(str(_dict(doc.get("metadata")).get("name") or ""))
    if not name and not image:
        return None  # its container's name (``main``, ``server``) says nothing by itself
    return Workload(
        name=name or _known(str(main.get("name") or "")),
        image=image,
        command=" ".join(map(str, _list(main.get("command")) + _list(main.get("args")))),
        schedule=str(schedule or ""),
        once=doc["kind"] == "Job",
        ports=port_numbers(ports),
        hosts=config_hosts(
            (str(e.get("name")), e["value"]) for e in env if isinstance(e.get("value"), str)
        ),
    )


def read(file: SourceFile) -> Iterable[Workload]:
    if not _KIND_RE.search(file.text):
        return
    for doc in _docs(file.text):
        items = _list(doc.get("items")) if _dict(doc).get("kind") == "List" else [doc]
        for item in items:
            if isinstance(item, dict) and str(item.get("kind")) in _KINDS:
                workload = _workload(item)
                if workload is not None and workload.name:
                    yield workload


SOURCE = ServiceNameSource(
    name="k8s_workload",
    filenames=("*.yaml", "*.yml"),
    # Charts, and an operator's own ``config/``, state workloads but few services of ours.
    under=MANIFEST_FOLDERS
    | {"chart", "charts", "config", "helm", "helm-chart", "kubernetes-manifests"},
    marker="containers:",
    read=read,
)
