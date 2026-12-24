"""The names a user starts the repository's programs by, from its manifests."""

from __future__ import annotations

import configparser
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from repowise.core.ingestion.workspace_members import read_toml

_PROGRAM = re.compile(r"[\w.-]+")


def script_for(path: str, scripts: Mapping[str, str], default: str) -> str:
    """The console script whose entry module's package holds *path*, deepest first.

    Scripts sharing that package (a main CLI and its hook launchers) resolve to
    *default*, the project-named script, else to the shortest name.
    """
    hits = [
        (-pkg.count("/"), name != default, len(name), name)
        for name, pkg in scripts.items()
        if f"/{pkg}/" in f"/{path}"
    ]
    return min(hits)[3] if hits else default


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _pyproject(root: Path) -> dict[str, Any]:
    project = read_toml(root / "pyproject.toml").get("project")
    return project if isinstance(project, dict) else {}


# ``module.path:function`` as ``[project.scripts]`` spells a target. The text
# reaches printed commands, so anything else is dropped.
_SCRIPT_TARGET = re.compile(r"[A-Za-z_][\w.]*(?::[A-Za-z_][\w.]*)?")


def _declared_scripts(root: Path) -> dict[str, Any]:
    """``name -> target`` from ``[project.scripts]``, else setup.cfg's ``console_scripts``.

    Ceiling: scripts declared only in ``setup.py`` code are not read.
    """
    scripts = _pyproject(root).get("scripts")
    if scripts:
        return scripts if isinstance(scripts, dict) else {}
    text = _read_text(root / "setup.cfg")
    if not text:
        return {}
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return {}
    block = parser.get("options.entry_points", "console_scripts", fallback="")
    pairs = (line.partition("=") for line in block.splitlines())
    return {name.strip(): target.strip() for name, sep, target in pairs if sep}


def console_scripts(project_dir: Path | str) -> dict[str, tuple[str, str | None]]:
    """``console script -> (module, function)`` *project_dir* declares.

    Read from ``[project.scripts]`` in ``pyproject.toml``, else from
    ``[options.entry_points] console_scripts`` in ``setup.cfg``. ``function``
    is ``None`` for a bare module target. Entries whose name or target is not
    a plain identifier path are left out.
    """
    scripts = _declared_scripts(Path(project_dir))
    out: dict[str, tuple[str, str | None]] = {}
    for name, target in scripts.items():
        target = str(target).strip()
        if not (_PROGRAM.fullmatch(str(name)) and _SCRIPT_TARGET.fullmatch(target)):
            continue
        module, _, function = target.partition(":")
        out[str(name)] = (module, function or None)
    return out


def python_scripts(repo_root: Path | str | None) -> dict[str, str]:
    """``console script -> package path`` of its entry module (``a.cli.main:run`` -> ``a/cli``)."""
    if not repo_root:
        return {}
    out = {}
    for name, (module, _) in console_scripts(repo_root).items():
        parts = module.split(".")
        out[name] = "/".join(parts[:-1] or parts)
    return out


def _python_script(root: Path) -> str:
    """The script named after the project, else the first by name."""
    scripts = sorted(_pyproject(root).get("scripts") or console_scripts(root))
    project = str(_pyproject(root).get("name") or "")
    return project if project in scripts else (scripts[0] if scripts else "")


def _npm_bin(root: Path) -> str:
    try:
        data = json.loads(_read_text(root / "package.json") or "{}")
    except ValueError:
        return ""
    binaries = data.get("bin") if isinstance(data, dict) else None
    names: list[str] = []
    if isinstance(binaries, dict):
        names = sorted(str(k) for k in binaries)
    elif isinstance(binaries, str) and data.get("name"):
        names = [str(data["name"]).split("/")[-1]]
    # Manifest keys are untrusted text that reaches prompts: names only.
    return next((n for n in names if _PROGRAM.fullmatch(n)), "")


def _go_program(root: Path, graph: Any) -> str:
    m = re.search(r"^module\s+(\S+)", _read_text(root / "go.mod"), re.M)
    if not m or "main.go" not in graph:
        return ""
    # A major-version suffix (``.../hugo/v2``) is not the program's name.
    segments = [s for s in m.group(1).rstrip("/").split("/") if not re.fullmatch(r"v\d+", s)]
    return segments[-1] if segments and _PROGRAM.fullmatch(segments[-1]) else ""


def program_name(repo_root: Path | str | None, graph: Any) -> str:
    """What a user types to start the program, from the root manifest.

    Read from the checkout rather than the ingestion's launcher list, which a
    graph rebuilt from the database does not carry: generation, the update
    cascade and cost estimation must name a command the same way.
    """
    if not repo_root:
        return ""
    root = Path(repo_root)
    return _python_script(root) or _npm_bin(root) or _go_program(root, graph)
