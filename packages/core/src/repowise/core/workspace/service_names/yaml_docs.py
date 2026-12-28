"""Every YAML document in a file, or none when it does not parse."""

from __future__ import annotations

import re
from typing import Any

#: Real files stay under 30.
_MAX_DEPTH = 100
#: A value Maven fills in when it builds, anywhere in a text.
MAVEN_RE = re.compile(r"@[\w.-]+@")
#: A bare ``@project.artifactId@``, which is not YAML yet.
_MAVEN_VALUE_RE = re.compile(
    r"^([ \t]*(?:-[ \t]+)?(?:[\w.-]+:[ \t]+)?)(@[\w.-]+@)[ \t]*(?:[ \t]#.*)?$", re.MULTILINE
)


def load_yaml_docs(text: str) -> list[Any]:
    """The file's documents; ``[]`` for a template or anything else that does not parse.

    Raises RecursionError for one nested deeper than :data:`_MAX_DEPTH`.
    """
    import yaml

    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    try:
        _check_depth(yaml, text, loader)
        return [d for d in yaml.load_all(text, Loader=loader) if d is not None]
    except (yaml.YAMLError, ValueError):  # a ValueError is an impossible date
        return []


def _check_depth(yaml: Any, text: str, loader: Any) -> None:
    # The C loader calls itself per level, and on some Pythons a deep file ends the
    # process with no error to catch. Its events are read without recursion.
    depth = 0
    for event in yaml.parse(text, Loader=loader):
        if isinstance(event, yaml.CollectionStartEvent):
            depth += 1
            if depth > _MAX_DEPTH:
                raise RecursionError(f"nested deeper than {_MAX_DEPTH} levels")
        elif isinstance(event, yaml.CollectionEndEvent):
            depth -= 1


def load_maven_docs(text: str) -> list[Any]:
    """:func:`load_yaml_docs` for a file Maven fills in when it builds.

    ``name: @project.artifactId@`` reads as the placeholder ``${@project.artifactId@}``,
    which nothing sets.
    """
    docs = load_yaml_docs(text)
    return docs or load_yaml_docs(_MAVEN_VALUE_RE.sub(r'\1"${\2}"', text) if "@" in text else "")
