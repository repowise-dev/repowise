"""Amazon ECS: each container of a task definition is a program that runs.

A task is written three ways: the JSON that ``aws ecs register-task-definition`` takes
(a ``Dockerrun.aws.json`` has the same list), a CloudFormation ``AWS::ECS::TaskDefinition``
and a Terraform ``aws_ecs_task_definition``. A container whose image a deploy job fills in
has none here, so its name is all there is to place it by.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from functools import cache
from typing import Any

from .base import ServiceNameSource, SourceFile, Workload, config_hosts, port_numbers
from .terraform import ecs_containers

#: How the image of a Terraform ``aws_ecr_repository`` is written: ``ecr/<its name there>``.
_OWN_REGISTRY = "ecr/"
_PRIVATE_RE = re.compile(rf"^{_OWN_REGISTRY}|\.dkr\.ecr\.(?!.*/ecr-public/)")
#: A repository, and the key of one made with ``for_each``.
_ECR_REF_RE = re.compile(r"^(?:\$\{\"?)*aws_ecr_repository\.([\w-]+)(?:\[([^\]]*)\])?", re.ASCII)
_UNQUOTED_VARIABLE_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|\$\{[^}\n]*\}')
#: What the YAML file of a stack with a task in it is called.
_STACK_NAMES = (
    "cfn",
    "cloudformation",
    "cluster",
    "ecs",
    "fargate",
    "infra",
    "service",
    "stack",
    "task",
    "template",
)
#: Terraform labels that say nothing.
_NO_LABELS = frozenset({"default", "main", "this"})
#: A container, the list of a field, an entry of it.
_DEPTH = 3


def own_image(image: str) -> bool:
    """Whether *image* is one the workspace pushes itself, or one a deploy job fills in."""
    return not image or bool(_PRIVATE_RE.search(image))


def _strings(value: Any) -> list[str]:
    # A list in the list would be written out, however often its aliases repeat.
    return [str(v) for v in value if isinstance(v, str | int)] if isinstance(value, list) else []


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _waited_for(containers: list[dict[str, Any]]) -> set[str]:
    """The containers another one waits for to end."""
    waits = [on for c in containers for on in _dicts(c.get("dependsOn"))]
    return {
        _text(on.get("containerName"))
        for on in waits
        if on.get("condition") in ("SUCCESS", "COMPLETE")
    }


def _image(value: Any) -> str:
    image = _text(value)
    if found := _ECR_REF_RE.match(image):
        label, key = found[1], (found[2] or "0").strip()
        if not key.isdecimal():
            label = key.strip('"') if key.startswith('"') else ""
        name = _label(label)
        return _OWN_REGISTRY + name if name else ""
    # Of a name that is all variables nothing is known.
    return "" if image.startswith("$") and "/" not in image else image


def _workloads(task: str, containers: Any) -> Iterator[Workload]:
    """The programs of the task named *task*."""
    rows = _dicts(containers)
    ending = _waited_for(rows)
    for row in rows:
        name = _text(row.get("name"))
        settings = (
            (_text(e.get("name")), _text(e.get("value"))) for e in _dicts(row.get("environment"))
        )
        yield Workload(
            name=(task if not name or "$" in name or "{{" in name else name).lower(),
            image=_image(row.get("image")),
            command=" ".join(_strings(row.get("entryPoint")) + _strings(row.get("command"))),
            once=bool(name) and name in ending,
            ports=port_numbers(p.get("containerPort") for p in _dicts(row.get("portMappings"))),
            hosts=config_hosts(settings),
        )


def _known(name: Any) -> str:
    text = _text(name)
    return "" if "$" in text or "{{" in text else text


def _label(name: str) -> str:
    """What a Terraform label says of its resource, ``""`` for ``this``."""
    return "" if name in _NO_LABELS else name.replace("_", "-")


def _json(text: str) -> Any:
    for written in (
        text,
        _UNQUOTED_VARIABLE_RE.sub(lambda m: m[0] if m[0][0] == '"' else "null", text),
    ):
        try:
            return json.loads(written)
        except ValueError:
            continue
    return None


def _read_json(file: SourceFile) -> Iterable[Workload]:
    if '"containerDefinitions"' not in file.text and '"image"' not in file.text:
        return
    task = _json(file.text)
    if isinstance(task, dict):
        yield from _workloads(_known(task.get("family")), task.get("containerDefinitions"))
    else:  # the list alone, which a Terraform file reads in
        yield from _workloads("", [c for c in _dicts(task) if "image" in c and "name" in c])


@cache
def _loader() -> type:
    """A YAML loader that reads CloudFormation's tags: ``!Ref X`` is ``${X}``."""
    import yaml

    class Loader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):  # type: ignore[misc]
        pass

    def tag(loader: Any, suffix: str, node: Any) -> Any:
        if isinstance(node, yaml.ScalarNode):
            return node.value if suffix == "Sub" else f"${{{node.value}}}"
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node, deep=True)
        parts = loader.construct_sequence(node, deep=True)
        if suffix == "Join" and len(parts) == 2 and isinstance(parts[1], list):
            return str(parts[0]).join(p if isinstance(p, str) else "${}" for p in parts[1])
        if suffix == "Sub" and parts:
            return parts[0]
        return f"${{{suffix}}}"

    Loader.add_multi_constructor("!", tag)
    return Loader


def _defaults(stack: dict[str, Any]) -> dict[str, str]:
    """What ``${X}`` stands for when nobody sets the parameter ``X``, but for a secret one."""
    parameters = stack.get("Parameters")
    return {
        f"${{{key}}}": str(p["Default"])
        for key, p in (parameters.items() if isinstance(parameters, dict) else ())
        if isinstance(p, dict) and p.get("Default") and not p.get("NoEcho")
    }


def _tasks(stack: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """``(logical id, properties)`` of each task definition."""
    resources = stack.get("Resources")
    for logical_id, resource in resources.items() if isinstance(resources, dict) else ():
        if isinstance(resource, dict) and resource.get("Type") == "AWS::ECS::TaskDefinition":
            given = resource.get("Properties")
            yield str(logical_id), given if isinstance(given, dict) else {}


def _read_cloudformation(file: SourceFile) -> Iterable[Workload]:
    import yaml

    try:
        stack = yaml.load(file.text, Loader=_loader())
    except (yaml.YAMLError, ValueError):
        return
    if not isinstance(stack, dict):
        return
    defaults = _defaults(stack)
    for logical_id, given in _tasks(stack):
        rows = [_as_json(row, _DEPTH) for row in _dicts(given.get("ContainerDefinitions"))]
        for row in rows:  # any other value may be a secret
            for key in ("name", "image"):
                row[key] = defaults.get(_text(row.get(key)), row.get(key))
        yield from _workloads(_known(given.get("Family")) or logical_id, rows)


def _as_json(value: Any, depth: int) -> Any:
    """*value* with its keys as the task JSON spells them, down to *depth*."""
    if not depth:
        return value
    if isinstance(value, list):
        return [_as_json(v, depth - 1) for v in value]
    if isinstance(value, dict):
        return {
            f"{str(k)[:1].lower()}{str(k)[1:]}": _as_json(v, depth - 1) for k, v in value.items()
        }
    return value


def _read_terraform(file: SourceFile) -> Iterable[Workload]:
    for label, containers in ecs_containers(file.text):
        text = isinstance(containers, str)
        yield from _workloads(_label(label), _json(containers) if text else containers)


TASK = ServiceNameSource(
    name="ecs_task",
    filenames=(
        "*task*.json",
        "*task*.json.*",
        "*container*def*.json",
        "*container*def*.json.*",
        "dockerrun.aws.json",
    ),
    marker='"name"',
    read=_read_json,
)
CLOUDFORMATION = ServiceNameSource(
    name="ecs_cloudformation",
    filenames=("*.template", *(f"*{name}*.y*ml" for name in _STACK_NAMES), "cf.y*ml", "*.cf.y*ml"),
    marker="AWS::ECS::TaskDefinition",
    read=_read_cloudformation,
)
TERRAFORM = ServiceNameSource(
    name="ecs_terraform",
    filenames=("*.tf",),
    marker="aws_ecs_task_definition",
    read=_read_terraform,
)

#: The names of the sources above.
ECS_SOURCES = frozenset({TASK.name, CLOUDFORMATION.name, TERRAFORM.name})
