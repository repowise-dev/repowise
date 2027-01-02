"""Changing a setting: validate it through the registry, then hand it to its writer.

Every writer has one shape, ``writer(root, key, value) -> None``, where *value*
is already validated and ``None`` means "back to the default". A setting names
its area's writer in :attr:`Setting.writer` when the area owns one (decisions
re-resolve a whole policy, the LLM selection keeps provider and model together);
every other file setting is one key in its YAML file, written by
:func:`write_file_value`.

A file that does not parse is never written: the writer would start from an
empty mapping and replace every other key with nothing.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from repowise.core.config_text import load_yaml
from repowise.core.settings import registry
from repowise.core.settings.model import Resolved, Setting, SettingError, Source
from repowise.core.settings.plugins import is_plugin_secret, set_secret_command
from repowise.core.settings.resolve import MISSING, lookup, resolve, validate

__all__ = [
    "Change",
    "EnvOnlyError",
    "Moved",
    "current",
    "parse_text",
    "read_config",
    "reset_value",
    "set_value",
    "unchanged",
    "write_file_value",
]


class EnvOnlyError(SettingError):
    """The setting lives in an environment variable; no file holds it."""


@dataclass(frozen=True, slots=True)
class Moved:
    """One setting around a write: its effective value, and what its file says.

    ``written_before`` / ``written_after`` are the key as the file spells it,
    :data:`MISSING` when absent, so an undo restores the file itself even
    while an environment variable decides the value.
    """

    setting: Setting
    before: Resolved
    after: Resolved
    written_before: Any
    written_after: Any

    @property
    def moved(self) -> bool:
        """The value in use, or the file's own value, changed."""
        return self.before.value != self.after.value or self.written_before != self.written_after


@dataclass(frozen=True, slots=True)
class Change:
    """What one ``set`` or ``reset`` did to *setting*.

    ``also`` lists other settings in the same area the write moved with it
    (a decisions mode resets the switches under it; a new provider drops a
    model meant for the old one).
    """

    main: Moved
    also: tuple[Moved, ...] = field(default=())

    @property
    def setting(self) -> Setting:
        return self.main.setting

    @property
    def before(self) -> Resolved:
        return self.main.before

    @property
    def after(self) -> Resolved:
        return self.main.after

    @property
    def changed(self) -> bool:
        return self.main.moved or bool(self.also)


def _file_path(root: Path, setting: Setting) -> Path:
    path = setting.path
    assert path is not None
    if path.startswith("~/"):
        return Path.home() / path[2:]
    return Path(root) / path


def read_config(root: Path | str, setting: Setting) -> dict[str, Any]:
    """The mapping *setting*'s file holds, ``{}`` when it is absent.

    Raises :class:`~repowise.core.repo_config.RepoConfigError` for a repo
    config that does not parse.
    """
    if setting.path is None:
        return {}
    path = _file_path(Path(root), setting)
    if path.suffix == ".json":
        # The per-machine state file: its own reader treats a damaged file as
        # empty, so this does too.
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}
    from repowise.core.repo_config import load_repo_config

    return load_repo_config(root)


def current(
    root: Path | str, setting: Setting | str, *, config: dict[str, Any] | None = None
) -> Resolved:
    """*setting*'s effective value in *root*, reading its file unless given.

    A value that raises comes back with its problem, so a listing shows it.
    """
    s = registry.get(setting) if isinstance(setting, str) else setting
    data = read_config(root, s) if config is None else config
    return _unraised(s, data, lookup(data, s.key))


#: A whole value like ``<value>`` or ``<your org>``: a command's blank left unfilled.
_PLACEHOLDER = re.compile(r"<[^<>]+>")


def parse_text(setting: Setting, text: str) -> Any:
    """A command-line value as the setting's type, before validation.

    Text settings take the text as it is. Lists take ``a,b`` or a YAML list;
    numbers, switches and mappings are read as YAML (``true``, ``12``,
    ``{a: 1}``). The registry's check then decides. An unfilled placeholder
    (``<value>``, ``<org>``) copied from a printed command is refused, so it is
    never stored as the value.
    """
    if _PLACEHOLDER.fullmatch(text.strip()):
        raise ValueError(
            f"{text.strip()} is a placeholder from a printed command. Put the real value "
            "in its place."
        )
    if setting.type == "str":
        return text
    if setting.type == "list" and not text.lstrip().startswith("["):
        return [item.strip() for item in text.split(",") if item.strip()]
    try:
        return load_yaml(text, f"the value of {setting.key}")
    except yaml.YAMLError:
        return text


def _refuse_unwritable(setting: Setting) -> None:
    if setting.members is not None:
        members = ", ".join(registry.family_members(setting))
        raise ValueError(f"{setting.key} is a family: name one member in its place ({members})")
    if setting.scope != "env":
        return
    if is_plugin_secret(setting):
        raise EnvOnlyError(
            f"{setting.key} is a secret, so config.yaml never holds it. Save it in this "
            "repository's git-ignored .repowise/.env with "
            f"`{set_secret_command(setting.key)}`, which asks for the value without showing it."
        )
    raise EnvOnlyError(
        f"{setting.key} is read from the environment only; no file holds it. "
        f"Set it in the shell that starts repowise: `export {setting.key}=<value>` "
        f'(PowerShell: `$env:{setting.key} = "<value>"`), and unset it to go back '
        "to the default."
    )


def _writer(setting: Setting):
    if setting.writer is None:
        return write_file_value
    module_name, _, attr = setting.writer.partition(":")
    return getattr(import_module(module_name), attr)


def _unraised(s: Setting, config: dict[str, Any], written: Any) -> Resolved:
    """:func:`resolve`, with a value that raises reported as its problem.

    A setting read with ``on_invalid="error"`` raises on a bad value, and
    putting that value right (or changing a neighbour) must not stop on it.
    """
    try:
        return resolve(s, config)
    except SettingError as exc:
        if written is MISSING:
            return Resolved(None, Source.ENV, str(exc))
        return Resolved(written, Source.REPO_FILE, str(exc))


def _write(root: Path, setting: Setting, value: Any) -> Change:
    # A family member (openai.base_url) is not listed in its area by name.
    neighbours = [setting] + [
        s
        for s in registry.settings_in(setting.area)
        if s.scope != "env" and s.members is None and s.key != setting.key
    ]

    def snapshot() -> dict[str, tuple[Resolved, Any]]:
        files: dict[str | None, dict[str, Any]] = {}
        out = {}
        for s in neighbours:
            if s.path not in files:
                files[s.path] = read_config(root, s)
            written = lookup(files[s.path], s.key)
            out[s.key] = (_unraised(s, files[s.path], written), written)
        return out

    before = snapshot()
    _writer(setting)(root, setting.key, value)
    after = snapshot()
    moved = {
        s.key: Moved(s, before[s.key][0], after[s.key][0], before[s.key][1], after[s.key][1])
        for s in neighbours
    }
    also = tuple(m for k, m in moved.items() if k != setting.key and m.moved)
    return Change(moved[setting.key], also)


def set_value(root: Path | str, key: str, raw: Any) -> Change:
    """Validate *raw* for *key* and write it. ``ValueError`` says why not.

    Raises :class:`EnvOnlyError` for a setting only the environment sets,
    ``KeyError`` for an unknown key and ``RepoConfigError`` when the file it
    would change does not parse.
    """
    setting = registry.get(key)
    _refuse_unwritable(setting)
    if raw is None:
        raise ValueError(f"{key}: give a value, or use reset to go back to the default")
    try:
        value = validate(setting, raw)
    except ValueError as exc:
        raise ValueError(f"{key}: {exc}") from None
    return _write(Path(root), setting, value)


def reset_value(root: Path | str, key: str) -> Change:
    """Put *key* back to its default by removing what its file says."""
    setting = registry.get(key)
    _refuse_unwritable(setting)
    return _write(Path(root), setting, None)


def unchanged(root: Path | str, key: str) -> Change:
    """The report of a ``set`` that had nothing to write."""
    setting = registry.get(key)
    config = read_config(root, setting)
    written = lookup(config, key)
    now = _unraised(setting, config, written)
    return Change(Moved(setting, now, now, written, written))


def write_file_value(root: Path | str, key: str, value: Any) -> None:
    """Set dotted *key* to *value* in ``.repowise/config.yaml``, or remove it for ``None``.

    Every other key is kept. Removing the last key of a block drops the block,
    so a reset leaves the file as it was before the set. A file that does not
    parse raises and is left as it is.
    """
    from repowise.core.repo_config import load_repo_config, save_repo_config

    config = load_repo_config(root)
    updated = copy.deepcopy(config)
    parts = key.split(".")
    if value is None:
        _remove(updated, parts)
    else:
        node = updated
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = value
    if updated != config:
        save_repo_config(root, updated)


def _remove(node: dict[str, Any], parts: list[str]) -> None:
    head, *rest = parts
    if not rest:
        node.pop(head, None)
        return
    child = node.get(head)
    if isinstance(child, dict):
        _remove(child, rest)
        if not child:
            node.pop(head)
