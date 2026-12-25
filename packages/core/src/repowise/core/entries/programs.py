"""The names a user starts the repository's programs by, from its manifests."""

from __future__ import annotations

import configparser
import json
import posixpath
import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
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
    """``[project]``, else Poetry's own table, which has the same two keys read here."""
    data = read_toml(root / "pyproject.toml")
    tool = data.get("tool")
    for project in (data.get("project"), tool.get("poetry") if isinstance(tool, dict) else None):
        if isinstance(project, dict) and project.get("scripts"):
            return project
    project = data.get("project")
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
    scripts = sorted(console_scripts(root))
    project = str(_pyproject(root).get("name") or "")
    return project if project in scripts else (scripts[0] if scripts else "")


def _package_json(root: Path) -> dict[str, Any]:
    try:
        data = json.loads(_read_text(root / "package.json") or "{}")
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def is_imported(repo_root: Path | str, manifest: str) -> bool:
    """Whether *manifest*, a ``package.json``, says which file others import the package by."""
    folder, name = posixpath.split(manifest)
    data = _package_json(Path(repo_root) / folder) if name == "package.json" else {}
    return not data.keys().isdisjoint(("main", "module", "exports"))


def is_plugin(repo_root: Path | str, manifest: str) -> bool:
    """Whether *manifest* says another program loads the package: a VS Code extension, or
    a Python package that registers entry points with a host and installs no command."""
    folder, name = posixpath.split(manifest)
    root = Path(repo_root) / folder
    if name == "package.json":
        engines = _package_json(root).get("engines")
        return isinstance(engines, dict) and "vscode" in engines
    if name != "pyproject.toml":
        return False
    return bool(_pyproject(root).get("entry-points")) and not _declared_scripts(root)


def _npm_bins(root: Path) -> dict[str, str]:
    """``command -> file`` from ``bin`` in ``package.json``, names a shell accepts only."""
    data = _package_json(root)
    binaries = data.get("bin")
    if isinstance(binaries, str) and data.get("name"):
        binaries = {str(data["name"]).split("/")[-1]: binaries}
    if not isinstance(binaries, dict):
        return {}
    # Manifest keys are untrusted text that reaches prompts: names only.
    return {
        str(k): str(binaries[k]) for k in sorted(binaries, key=str) if _PROGRAM.fullmatch(str(k))
    }


def _cargo_bins(root: Path) -> Iterator[tuple[str, tuple[str, ...]]]:
    """``(command, files it may be in)`` of each ``[[bin]]`` in ``Cargo.toml``."""
    bins = read_toml(root / "Cargo.toml").get("bin")
    for target in bins if isinstance(bins, list) else ():
        name, path = (
            (target.get(k) for k in ("name", "path")) if isinstance(target, dict) else ("", "")
        )
        if isinstance(name, str) and _PROGRAM.fullmatch(name):
            usual = (f"src/bin/{name}.rs", f"src/bin/{name}/main.rs", "src/main.rs")
            yield name, (path,) if isinstance(path, str) else usual


@dataclass(frozen=True)
class ManifestProgram:
    """A command a manifest installs: its name, the file it runs and the function, if named."""

    name: str
    path: str
    function: str | None
    manifest: str


def manifest_programs(
    repo_root: Path | str, folders: Iterable[str], paths: Collection[str]
) -> list[ManifestProgram]:
    """The commands installed by the manifests in *folders* whose file is one of *paths*.

    Ceiling: an npm ``bin`` naming a build output (``dist/cli.js``) has no file here.
    """
    out: list[ManifestProgram] = []
    for folder in folders:
        root = Path(repo_root) / folder
        python_manifest = "pyproject.toml" if _pyproject(root).get("scripts") else "setup.cfg"
        for name, (module, function) in console_scripts(root).items():
            tail = module.replace(".", "/")
            for path in (
                f"{src}{tail}{end}" for src in ("", "src/") for end in (".py", "/__init__.py")
            ):
                if (path := posixpath.join(folder, path)) in paths:
                    manifest = posixpath.join(folder, python_manifest)
                    out.append(ManifestProgram(name, path, function, manifest))
                    break
        for name, target in _npm_bins(root).items():
            if (path := posixpath.normpath(posixpath.join(folder, target))) in paths:
                out.append(
                    ManifestProgram(name, path, None, posixpath.join(folder, "package.json"))
                )
        for name, targets in _cargo_bins(root):
            files = (posixpath.normpath(posixpath.join(folder, t)) for t in targets)
            if (path := next((f for f in files if f in paths), None)) is not None:
                manifest = posixpath.join(folder, "Cargo.toml")
                out.append(ManifestProgram(name, path, None, manifest))
    return out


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
    return _python_script(root) or next(iter(_npm_bins(root)), "") or _go_program(root, graph)
