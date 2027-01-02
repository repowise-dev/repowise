"""Parse the JSON, TOML, YAML and XML files of an analysed repo.

Each loader fails in one way only: its library's own parse error. The libraries
also raise ``RecursionError`` for a deeply nested file and a plain ``ValueError``
for a 5,000-digit number or an impossible date, which callers that catch the
parse error let through, so one file ended the run. For repowise's own stored
rows use the library itself.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import yaml

#: Containers inside one another. Real files stay under 40, and readers that walk
#: a value recursively run out of stack at a few hundred.
MAX_DEPTH = 100

#: Windows editors save it in front of the text; PyYAML and expat skip it themselves.
_BOM = "\ufeff"

#: What was refused and already named in the log: ten readers of one file name it once.
_named: dict[tuple[str, int], None] = {}
_MAX_NAMED = 256


def load_json(text: str | bytes, source: str | Path) -> Any:
    """*text* as JSON, or :class:`json.JSONDecodeError`. *source* names the file in the log."""
    if isinstance(text, str):
        text = text.removeprefix(_BOM)
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        raise
    except (ValueError, RecursionError) as exc:
        raise json.JSONDecodeError(_refused(source, text, exc), "", 0) from exc
    if _too_deep(value):
        raise json.JSONDecodeError(_refused(source, text), "", 0)
    return value


def load_toml(text: str, source: str | Path) -> dict[str, Any]:
    """*text* as TOML, or :class:`tomllib.TOMLDecodeError`."""
    try:
        value = tomllib.loads(text.removeprefix(_BOM))
    except tomllib.TOMLDecodeError:
        raise
    except (ValueError, RecursionError) as exc:
        raise tomllib.TOMLDecodeError(_refused(source, text, exc)) from exc
    if _too_deep(value):
        raise tomllib.TOMLDecodeError(_refused(source, text))
    return value


def load_yaml(text: str, source: str | Path, loader: Any = yaml.SafeLoader) -> Any:
    """The one YAML document in *text*, or :class:`yaml.YAMLError`."""
    return _yaml(lambda: [yaml.load(text, Loader=loader)], source, text)[0]


def load_yaml_all(text: str, source: str | Path) -> list[Any]:
    """Every YAML document in *text*, or :class:`yaml.YAMLError`."""
    return _yaml(lambda: list(yaml.safe_load_all(text)), source, text)


def _yaml(load: Callable[[], list[Any]], source: str | Path, text: str) -> list[Any]:
    try:
        documents = load()
    except yaml.YAMLError:
        raise
    except Exception as exc:  # PyYAML lets a bad tagged value raise whatever its constructor did
        raise yaml.YAMLError(_refused(source, text, exc)) from exc
    if any(_too_deep(document) for document in documents):
        raise yaml.YAMLError(_refused(source, text))
    return documents


def load_xml(text: str | bytes, source: str | Path) -> ET.Element:
    """The root element of *text*, or :class:`~xml.etree.ElementTree.ParseError`.

    Of any depth: our readers search elements with ``iter`` and ``find``.
    """
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        raise
    except (ValueError, LookupError, RecursionError) as exc:  # an encoding nobody knows
        raise ET.ParseError(_refused(source, text, exc)) from exc


def _too_deep(value: Any) -> bool:
    # Level by level, a container once per level: a YAML alias can hold itself.
    level: list[Any] = [[value]]
    for _ in range(MAX_DEPTH + 1):
        inside = {
            id(child): child
            for item in level
            for child in (item.values() if isinstance(item, dict) else item)
            if isinstance(child, dict | list | tuple)  # a tuple holds each pair of an ``!!omap``
        }
        if not inside:
            return False
        level = [*inside.values()]
    return True


def _same_file(one: str, other: str) -> bool:
    """Whether both name one file: one reader has the absolute path, another the path in the repo."""
    if Path(one).is_absolute() == Path(other).is_absolute():
        return one == other
    return one.endswith(f"/{other}") or other.endswith(f"/{one}")


def _refused(source: str | Path, text: str | bytes, exc: Exception | None = None) -> str:
    """Why *text* is not read, said once per file in the log."""
    if exc is None or isinstance(exc, RecursionError):
        reason = f"nested deeper than {MAX_DEPTH} levels"
    else:
        # Not its message, which can quote the value: an owner's address, a secret.
        reason = f"a value the parser cannot build ({type(exc).__name__})"
    name, key = Path(source).as_posix(), hash(text)
    if not any(key == seen_key and _same_file(name, seen) for seen, seen_key in _named):
        if len(_named) >= _MAX_NAMED:
            _named.pop(next(iter(_named)))
        _named[name, key] = None
        import structlog  # here, as hooks that start a process per call read through this module

        structlog.get_logger(__name__).warning("config_file_skipped", path=name, reason=reason)
    return reason


__all__ = ["MAX_DEPTH", "load_json", "load_toml", "load_xml", "load_yaml", "load_yaml_all"]
