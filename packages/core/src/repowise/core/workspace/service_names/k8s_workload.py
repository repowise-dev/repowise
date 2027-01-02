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
_KIND_RE = re.compile(rf"^[^\S\n]*(?:- )?kind:\s*(?:{'|'.join(sorted(_KINDS))})\b", re.MULTILINE)
_CONTROL_RE = re.compile(r"^[^\S\n]*\{\{.*?\}\}\s*$", re.MULTILINE)
# One not closed on its line takes the rest of it, so no line is scanned again from each opening.
_EXPRESSION_RE = re.compile(r"\{\{.*?(?:\}\}|$)", re.MULTILINE)
_UNKNOWN = "$value"
_DOCUMENT_RE = re.compile(r"^---.*$", re.MULTILINE)


def _filled(expression: re.Match[str]) -> str:
    return _UNKNOWN if expression.group().endswith("}}") else expression.group()


def _docs(text: str) -> Iterator[Any]:
    if "{{" not in text:
        yield from load_yaml_docs(text)
        return
    # One document at a time: a template that still does not parse loses only itself.
    for part in _DOCUMENT_RE.split(_EXPRESSION_RE.sub(_filled, _CONTROL_RE.sub("", text))):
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


def _main_container(spec: dict[str, Any]) -> dict[str, Any]:
    """The first container of the pod *spec* starts, ``{}`` without one."""
    pod = _dict(_dict(spec.get("template")).get("spec"))
    return next(map(_dict, _list(pod.get("containers"))), {})


def _settings(container: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """The ``env`` entries with a value written in the manifest."""
    for entry in map(_dict, _list(container.get("env"))):
        if isinstance(value := entry.get("value"), str):
            yield str(entry.get("name")), value


def _names(doc: dict[str, Any], container: dict[str, Any]) -> tuple[str, str]:
    """The workload's name and image, either ``""`` when a template fills it in.

    A container's name (``main``) says nothing without an image.
    """
    image = _known_image(str(container.get("image") or ""))
    name = _known(str(_dict(doc.get("metadata")).get("name") or ""))
    if image and not name:
        name = _known(str(container.get("name") or "")) or known_image_name(image)
    return name, image


def _workload(doc: dict[str, Any]) -> Workload | None:
    spec = _dict(doc.get("spec"))
    schedule = ""
    if doc["kind"] == "CronJob":
        schedule = str(spec.get("schedule") or "")
        spec = _dict(_dict(spec.get("jobTemplate")).get("spec"))
    main = _main_container(spec)
    name, image = _names(doc, main)
    if not main:
        return None
    return Workload(
        name=name,
        image=image,
        command=" ".join(map(str, _list(main.get("command")) + _list(main.get("args")))),
        schedule=schedule,
        once=doc["kind"] == "Job",
        ports=port_numbers(p.get("containerPort") for p in map(_dict, _list(main.get("ports")))),
        hosts=config_hosts(_settings(main)),
    )


def read(file: SourceFile) -> Iterable[Workload]:
    if not _KIND_RE.search(file.text):
        return
    for doc in _docs(file.text):
        items = _list(doc.get("items")) if _dict(doc).get("kind") == "List" else [doc]
        for item in items:
            workload = _workload(item) if str(_dict(item).get("kind")) in _KINDS else None
            if workload is not None:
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
