"""Every YAML document in a file, or none when it does not parse."""

from __future__ import annotations

from typing import Any

#: Real files stay under 30.
_MAX_DEPTH = 100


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
