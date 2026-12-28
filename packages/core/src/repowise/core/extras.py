"""Optional extras: whether one is installed here, and the one command that adds it.

An extra is a group of packages left out of the default install and named
after the bracket that brings them in (``repowise[litellm]``). Every surface
that needs one (the provider picker, ``repowise config set``, doctor, the
provider registry, the server) asks this module, so the install command a user
sees is always the one that matches how *this* copy of repowise was installed:

* ``uv tool``: the environment holds ``uv-receipt.toml``; ``uv pip install
  --python <this interpreter>`` adds the packages without reinstalling the
  tool (whose running ``repowise.exe`` Windows keeps locked).
* ``pipx``: the environment holds ``pipx_metadata.json``; its own pip adds
  the package to exactly this venv, and ``pipx upgrade`` keeps it.
  ``pipx inject`` is the fallback when the venv has no pip.
* conda, a virtualenv, or a writable system Python: ``<python> -m pip install``
  (``uv pip install --python`` when the environment has no pip, as ``uv venv``
  makes them).
* An editable source checkout, an externally managed Python, or a
  site-packages this user cannot write: the command is printed, never run.

:func:`install` runs the command and then imports the extra's modules, so
success means the import works in this process, not that the installer
exited 0. A first-party plugin goes in the same way (:func:`plan_plugin`,
:func:`install_plugin`), proven by its entry point instead of an import.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import re
import subprocess
import sys
import sysconfig
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from repowise.core.programs import find_program

__all__ = [
    "EXTRAS",
    "Extra",
    "ExtraInstallError",
    "InstallPlan",
    "MissingExtraError",
    "detect_install_method",
    "install",
    "install_plugin",
    "is_distribution",
    "is_installed",
    "missing_message",
    "plan_install",
    "plan_packages",
    "plan_plugin",
    "require",
]


@dataclass(frozen=True, slots=True)
class Extra:
    """One optional extra of the ``repowise`` distribution."""

    name: str
    #: Importable exactly when the extra is installed.
    modules: tuple[str, ...]
    #: Used only when the installed metadata cannot be read (a source run).
    #: The pins themselves live in pyproject.toml.
    fallback_requirements: tuple[str, ...]
    #: Download size, shown before asking.
    size: str


EXTRAS: dict[str, Extra] = {
    "litellm": Extra(
        name="litellm",
        modules=("litellm",),
        fallback_requirements=("litellm>=1.101.3,<2",),
        size="about 215 MB",
    ),
}


class MissingExtraError(ImportError):
    """An extra this code path needs is not installed; the message names the fix."""

    def __init__(self, message: str, *, extra: str, command: str) -> None:
        super().__init__(message)
        self.extra = extra
        self.command = command


class ExtraInstallError(RuntimeError):
    """The install command failed, or ran and the extra still does not import."""


# Methods. Plain strings, so they read as-is in JSON and messages.
UV_TOOL = "uv tool"
PIPX = "pipx"
CONDA = "conda"
VENV = "venv"
SYSTEM = "system"
EDITABLE = "editable"


@dataclass(frozen=True, slots=True)
class InstallPlan:
    """How to add one extra (or a package, :func:`plan_packages`) to the running environment."""

    #: The extra's name, or the package's.
    extra: str
    method: str
    argv: tuple[str, ...]
    #: False: print :attr:`command` for the user, never run it.
    runnable: bool
    #: Why the command is print-only, for the message.
    reason: str = ""
    #: For a uv tool: the line that keeps the packages across ``uv tool
    #: upgrade``, which drops what :attr:`command` adds in place. Empty when
    #: nothing more is needed, or the tool's receipt cannot be written back.
    keep: str = ""
    #: A command to run before :attr:`command`: the plugin's own dependencies, when
    #: :attr:`command` installs a source checkout's copy with ``--no-deps``.
    first: str = ""

    @property
    def command(self) -> str:
        return _display(self.argv)


def _get(extra: str) -> Extra:
    try:
        return EXTRAS[extra]
    except KeyError:
        raise ValueError(f"Unknown extra {extra!r}; known: {', '.join(EXTRAS)}") from None


def is_installed(extra: str) -> bool:
    """Whether every module of *extra* can be found, importing none of them."""
    for module in _get(extra).modules:
        try:
            if importlib.util.find_spec(module) is None:
                return False
        except (ImportError, ValueError):
            return False
    return True


def requirements(extra: str) -> tuple[str, ...]:
    """The extra's requirement strings, read from the installed ``repowise`` metadata.

    Reading them keeps pyproject.toml the one place the pins are written.
    """
    from importlib.metadata import PackageNotFoundError, requires

    from packaging.requirements import InvalidRequirement, Requirement

    try:
        declared = requires("repowise") or []
    except PackageNotFoundError:
        declared = []
    found: list[str] = []
    for line in declared:
        try:
            req = Requirement(line)
        except InvalidRequirement:
            continue
        if req.marker is None or not req.marker.evaluate({"extra": extra}):
            continue
        if not req.marker.evaluate({"extra": ""}):  # only under this extra
            req.marker = None
            found.append(str(req))
    return tuple(found) or _get(extra).fallback_requirements


def _editable() -> bool:
    """Whether ``repowise`` runs from a source checkout rather than an installed wheel.

    Read from where the code lives, the rule ``repowise doctor``'s update
    check uses: a wheel always lands under ``site-packages``/``dist-packages``.
    """
    import repowise.core

    parts = {part.lower() for part in Path(repowise.core.__file__).resolve().parts}
    return not parts & {"site-packages", "dist-packages"}


def detect_install_method(
    *,
    prefix: str | os.PathLike[str] | None = None,
    base_prefix: str | os.PathLike[str] | None = None,
    editable: bool | None = None,
) -> str:
    """How this copy of repowise was installed: one of the method constants."""
    root = Path(prefix if prefix is not None else sys.prefix)
    base = Path(base_prefix if base_prefix is not None else sys.base_prefix)
    if editable if editable is not None else _editable():
        return EDITABLE
    if (root / "uv-receipt.toml").is_file():
        return UV_TOOL
    if (root / "pipx_metadata.json").is_file():
        return PIPX
    if (root / "conda-meta").is_dir():
        return CONDA
    if root.resolve() != base.resolve():
        return VENV
    return SYSTEM


def _externally_managed() -> bool:
    stdlib = sysconfig.get_path("stdlib")
    return bool(stdlib) and (Path(stdlib) / "EXTERNALLY-MANAGED").is_file()


def _site_writable() -> bool:
    purelib = sysconfig.get_path("purelib")
    return bool(purelib) and os.access(purelib, os.W_OK)


def _has_pip() -> bool:
    try:
        return importlib.util.find_spec("pip") is not None
    except (ImportError, ValueError):
        return False


def plan_install(extra: str, **overrides: Any) -> InstallPlan:
    """The command that adds *extra* here, and whether it is safe to run.

    *overrides* are :func:`plan_packages`'s keyword arguments, for tests;
    callers pass only *extra*.
    """
    _get(extra)
    return plan_packages(extra, requirements(extra), **overrides)


def plan_packages(
    name: str,
    reqs: tuple[str, ...],
    *,
    method: str | None = None,
    python: str | None = None,
    which=find_program,
    has_pip: bool | None = None,
    writable: bool | None = None,
    externally_managed: bool | None = None,
) -> InstallPlan:
    """The command that adds the requirement strings *reqs* here, named *name* in the plan.

    The keyword arguments exist for tests; callers pass only *name* and *reqs*.

    :func:`plan_install` for an extra. A package of its own (a first-party
    plugin such as ``repowise-sentry``) goes into this environment the same way.
    """
    method = method or detect_install_method()
    python = python or sys.executable or "python"
    pip_ok = _has_pip() if has_pip is None else has_pip
    argv, blocker = _command(method, python, reqs, which, pip_ok)
    if blocker is None and method != UV_TOOL and argv[0] != "pipx":
        blocker = _environment_blocker(method, writable, externally_managed)
    return InstallPlan(name, method, argv, blocker is None, blocker or "")


def _command(
    method: str, python: str, reqs: tuple[str, ...], which, pip_ok: bool
) -> tuple[tuple[str, ...], str | None]:
    """The command for *method*, and why it must not run here (None: it may)."""
    # Bare names: the process resolves them on PATH, and the printed command
    # stays short. The interpreter is a full path, since it is the target.
    uv_pip = ("uv", "pip", "install", "--python", python, *reqs)
    pip = (python, "-P", "-m", "pip", "install", *reqs)
    has_uv = which("uv") is not None
    if method == UV_TOOL:
        return uv_pip, None if has_uv else "uv is not on PATH"
    if method == PIPX and not pip_ok and which("pipx") is not None:
        # pip in the venv targets exactly this interpreter and survives
        # `pipx upgrade`; `pipx inject` resolves the venv by name in pipx's
        # own home, which may not be this one, so it is the fallback.
        return ("pipx", "inject", Path(python).parent.parent.name, *reqs), None
    argv = pip if pip_ok or not has_uv else uv_pip
    if method == EDITABLE:
        return argv, "this is a source checkout"
    if not pip_ok and not has_uv:
        return pip, "pipx is not on PATH" if method == PIPX else "this environment has no pip"
    return argv, None


def _environment_blocker(
    method: str, writable: bool | None, externally_managed: bool | None
) -> str | None:
    """Why pip must not write to this environment, or None."""
    managed = _externally_managed() if externally_managed is None else externally_managed
    if method == SYSTEM and managed:
        return "this Python is managed by the system"
    if not (_site_writable() if writable is None else writable):
        return "this user cannot write to the Python environment"
    return None


def missing_message(extra: str, what: str) -> str:
    """One line: *what* needs *extra*, and the exact command that installs it here."""
    return (
        f"{what} needs the repowise[{extra}] extra, which is not installed. "
        f"Install it with: {plan_install(extra).command}"
    )


def require(extra: str, what: str) -> None:
    """Raise :class:`MissingExtraError` naming the fix when *extra* is missing."""
    if not is_installed(extra):
        plan = plan_install(extra)
        raise MissingExtraError(missing_message(extra, what), extra=extra, command=plan.command)


def install(extra: str, *, run=subprocess.run, plan: InstallPlan | None = None) -> InstallPlan:
    """Install *extra* into this environment, then import it to prove it worked.

    Callers confirm with the user first; this never asks. Raises
    :class:`ExtraInstallError` for a print-only plan, a failed command, or an
    extra that still does not import.
    """
    plan = plan or plan_install(extra)
    _run(plan, run)
    for module in _get(extra).modules:
        try:
            importlib.import_module(module)
        except Exception as exc:  # a broken package can fail its import any way
            raise ExtraInstallError(
                f"{plan.command} finished, but {module} still does not import: {exc}"
            ) from exc
    return plan


def _run(plan: InstallPlan, run) -> None:
    """Run *plan*'s command; raise :class:`ExtraInstallError` unless it exits 0."""
    if not plan.runnable:
        raise ExtraInstallError(f"Not run here ({plan.reason}). Run it yourself: {plan.command}")
    try:
        result = run(list(plan.argv), capture_output=True, text=True, check=False)
    except OSError as exc:
        raise ExtraInstallError(f"Could not run {plan.command}: {exc}") from exc
    if result.returncode != 0:
        tail = "\n".join((result.stderr or result.stdout or "").strip().splitlines()[-5:])
        raise ExtraInstallError(
            f"{plan.command} exited with {result.returncode}" + (f":\n{tail}" if tail else "")
        )
    importlib.invalidate_caches()


def plan_plugin(
    package: str,
    *,
    prefix: str | os.PathLike[str] | None = None,
    installed: tuple[str, ...] | None = None,
    **overrides: Any,
) -> InstallPlan:
    """The command that adds the plugin *package* here, as :func:`plan_packages` adds any package.

    pipx keeps its own pip (``pipx upgrade`` keeps the plugin): ``pipx inject``
    finds the venv by name in pipx's home, which may not be this one. A uv tool
    gets it in place too, with ``uv pip install``. ``uv tool install`` run from
    inside a running repowise fails on Windows, which locks the tool's
    interpreter, and leaves the tool's environment half removed.
    :attr:`InstallPlan.keep` then holds the ``uv tool install`` line, rebuilt
    from the tool's receipt plus every plugin already added in place
    (*installed*, default every installed plugin's package), that keeps them
    across ``uv tool upgrade``.

    *prefix* (the environment, default ``sys.prefix``), *installed* and
    *overrides* (:func:`plan_packages`'s keyword arguments) exist for tests.
    """
    plan = plan_packages(package, (package,), **overrides)
    if plan.method == EDITABLE and (local := _checkout_plugin(package)) is not None:
        # A source checkout runs code that may not be on PyPI yet, so it installs
        # the checkout's copy. Before a release the checkout's own version is
        # older than the plugin's repowise pin, which no resolver can meet: then
        # the plugin goes in with --no-deps, after its other dependencies.
        others, pin_met = _checkout_requirements(local)
        if pin_met:
            return plan_packages(package, ("-e", str(local)), **overrides)
        edit = plan_packages(package, ("--no-deps", "-e", str(local)), **overrides)
        first = plan_packages(package, others, **overrides).command if others else ""
        return replace(edit, first=first)
    if plan.method != UV_TOOL:
        return plan
    if installed is None:
        from repowise.core.registry.plugins import plugin_distributions

        installed = tuple(_dist_name(d) for d in plugin_distributions().values())
    receipt = Path(prefix if prefix is not None else sys.prefix) / "uv-receipt.toml"
    return replace(plan, keep=_uv_tool_keep(receipt, (*installed, package)))


def _checkout_plugin(package: str, start: Path | None = None) -> Path | None:
    """``plugins/<package>`` in the source checkout repowise runs from, None when absent.

    Looked for in every directory above *start* (default this module's file),
    so it is found from wherever the checkout sits.
    """
    here = (start or Path(__file__)).resolve()
    for parent in here.parents:
        candidate = parent / "plugins" / package
        if (candidate / "pyproject.toml").is_file():
            return candidate
    return None


def _checkout_requirements(local: Path) -> tuple[tuple[str, ...], bool]:
    """The plugin at *local*'s requirements other than repowise, and whether the
    running repowise meets its repowise pin (False when either cannot be read)."""
    import tomllib
    from importlib.metadata import PackageNotFoundError, version

    from packaging.requirements import InvalidRequirement, Requirement

    try:
        project = tomllib.loads((local / "pyproject.toml").read_text(encoding="utf-8"))
        reqs = [Requirement(r) for r in project.get("project", {}).get("dependencies", [])]
        running = version("repowise")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, InvalidRequirement):
        return (), False
    except PackageNotFoundError:
        running = None
    others = tuple(str(r) for r in reqs if _canonical(r.name) != "repowise")
    pins = [r.specifier for r in reqs if _canonical(r.name) == "repowise"]
    met = running is not None and all(p.contains(running, prereleases=True) for p in pins)
    return others, met


#: Receipt fields :func:`_uv_tool_keep` writes back; a requirement with any
#: other (a path, a URL, a git source, a marker) is not rebuilt.
_RECEIPT_REQUIREMENT = frozenset({"name", "specifier", "extras"})
_RECEIPT_TOOL = frozenset({"requirements", "entrypoints", "python"})


def _uv_tool_keep(receipt: Path, packages: tuple[str, ...]) -> str:
    """``uv tool install`` with every requirement *receipt* holds, plus *packages*.

    Every ``--with`` is repeated, since the command replaces the tool's list.
    Empty when the receipt cannot be read or holds what this does not write back
    (constraints, an index, a requirement from a path or a URL).
    """
    import tomllib

    try:
        tool = tomllib.loads(receipt.read_text(encoding="utf-8")).get("tool") or {}
        reqs = tool.get("requirements") or []
        if not reqs or set(tool) - _RECEIPT_TOOL:
            return ""
        specs = [_receipt_spec(r) for r in reqs]
    except (
        OSError,
        UnicodeDecodeError,
        tomllib.TOMLDecodeError,
        AttributeError,
        TypeError,
        ValueError,
    ):
        return ""
    names = {_canonical(r["name"]) for r in reqs}
    for package in packages:
        if package and _canonical(package) not in names:
            names.add(_canonical(package))
            specs.append(package)
    argv = ["uv", "tool", "install", specs[0]]
    for spec in specs[1:]:
        argv += ["--with", spec]
    if tool.get("python"):
        argv += ["--python", str(tool["python"])]
    return _display(tuple(argv))


def _receipt_spec(req: dict[str, Any]) -> str:
    """One receipt requirement as a requirement string; ValueError for one it cannot be."""
    if set(req) - _RECEIPT_REQUIREMENT:
        raise ValueError(f"receipt requirement {req.get('name')!r} is not a plain one")
    extras = ",".join(req.get("extras") or ())
    return f"{req['name']}{f'[{extras}]' if extras else ''}{req.get('specifier') or ''}"


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _dist_name(dist: Any) -> str:
    """A distribution's project name, as its metadata spells it; empty when it has none."""
    try:
        return str(dist.metadata.get("Name") or "")
    except Exception:  # unreadable metadata
        return ""


def is_distribution(dist: Any, package: str) -> bool:
    """Whether *dist* is the project *package* (names compared as PyPI compares them)."""
    return _canonical(_dist_name(dist)) == _canonical(package)


def install_plugin(entry_point: str, package: str, *, plan: InstallPlan, run=subprocess.run) -> str:
    """Run *plan*, then find the ``repowise.plugins`` entry point *entry_point*
    of the project *package* in this environment; returns the installed version.

    Proven by the entry point the plugin loads from, not by importing it: an
    import would run its code in this process before ``repowise plugins`` loads
    it. Raises :class:`ExtraInstallError` as :func:`install` does, and when the
    command finished but no such entry point is installed here.
    """
    from repowise.core.registry.plugins import plugin_distributions

    _run(plan, run)
    dist = plugin_distributions().get(entry_point)
    if dist is None or not is_distribution(dist, package):
        raise ExtraInstallError(
            f"{plan.command} finished, but no repowise plugin named {entry_point} "
            f"from {package} is installed where this repowise runs."
        )
    return dist.version


_PLAIN = re.compile(r"[\w@%+=:./\\-]+")


def _display(argv: tuple[str, ...]) -> str:
    """A command a user can paste into cmd, PowerShell or a POSIX shell.

    Requirement strings carry ``<`` and ``>``, which every shell reads as a
    redirect, so anything outside a plain word is double-quoted.
    """
    return " ".join(arg if _PLAIN.fullmatch(arg) else f'"{arg}"' for arg in argv)
