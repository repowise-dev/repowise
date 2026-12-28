"""``repowise offline bundle``: stage what an air-gapped machine needs in one folder.

Runs on a machine with network access (or an internal mirror). The folder holds
the runtime grammars, the fastembed model, the web UI and optionally a
wheelhouse, plus a ``MANIFEST`` of sha256 sums (``sha256sum -c MANIFEST``).
Copy it across and set the variables the command prints.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import click
from rich.markup import escape

from repowise.cli.errors import failed_exit, reasoned_error
from repowise.cli.helpers import console
from repowise.core.fs_walk import walk_repo
from repowise.core.platform.offline import OFFLINE_ENV, is_offline

MANIFEST_NAME = "MANIFEST"


@dataclass
class _Step:
    name: str
    status: str  # OK, SKIP or FAIL
    detail: str
    env: dict[str, str] = field(default_factory=dict)


@click.group("offline")
def offline_group() -> None:
    """Prepare repowise for a machine with no network access."""


@offline_group.command("bundle")
@click.argument("directory", type=click.Path(file_okay=False, path_type=Path))
@click.option(
    "--embed-model",
    default=None,
    help="fastembed model to stage. Default: the default model, when local-embed is installed.",
)
@click.option("--wheels", is_flag=True, help="Also download a wheelhouse with pip.")
@click.option("--extras", default="", help="Extras for the wheelhouse, e.g. local-embed.")
@click.option(
    "--platform",
    "platform_tag",
    default=None,
    help="Target platform for the wheelhouse, e.g. manylinux_2_34_x86_64. Default: this machine.",
)
@click.option(
    "--python-version",
    default=None,
    help="pip --python-version for the wheelhouse, e.g. 3.12. Default: this Python.",
)
def bundle_command(
    directory: Path,
    embed_model: str | None,
    wheels: bool,
    extras: str,
    platform_tag: str | None,
    python_version: str | None,
) -> None:
    """Stage grammars, the embedding model, the web UI and wheels into DIRECTORY."""
    if is_offline():
        raise reasoned_error(
            f"offline bundle downloads what it stages, and {OFFLINE_ENV} is set.",
            reason="bundle_incomplete",
            next_step="unset it and run this on a machine with network access",
        )
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    steps = [
        _stage_grammars(directory / "grammars"),
        _stage_model(directory / "models", embed_model),
        _stage_web(directory / "web"),
    ]
    if wheels:
        steps.append(_stage_wheels(directory / "wheels", extras, platform_tag, python_version))

    colour = {"OK": "green", "SKIP": "dim", "FAIL": "red"}
    for step in steps:
        tag = f"[{colour[step.status]}]{step.status:<4}[/{colour[step.status]}]"
        console.print(f"  {tag} {step.name}: {escape(step.detail)}", highlight=False)

    count = write_manifest(directory)
    console.print(
        f"\nWrote {MANIFEST_NAME} ({count} files). Check it with: sha256sum -c {MANIFEST_NAME}"
    )
    console.print("\nOn the offline machine, with the bundle at the same path, set:")
    env = {"REPOWISE_OFFLINE": "1"}
    for step in steps:
        env.update(step.env)
    for key, value in env.items():
        console.print(escape(f"  {key}={value}"), soft_wrap=True, highlight=False)
    if any(step.status == "FAIL" for step in steps):
        raise failed_exit("bundle_incomplete")


def _stage_grammars(target: Path) -> _Step:
    """The grammars the language pack downloads on first use, if any are left."""
    try:
        from repowise.core.ingestion.parser.grammars import GRAMMAR_DIR_ENV, fetch_runtime_grammars

        results = fetch_runtime_grammars(str(target))
    except ImportError:
        return _Step("grammars", "SKIP", "no grammar downloads at runtime")
    if not results:
        return _Step("grammars", "SKIP", "every grammar ships in a wheel")
    failed = [f"{tag} ({error or 'not downloaded'})" for tag, ok, error in results if not ok]
    if failed:
        return _Step("grammars", "FAIL", ", ".join(failed))
    tags = ", ".join(tag for tag, _ok, _error in results)
    return _Step("grammars", "OK", tags, {GRAMMAR_DIR_ENV: str(target)})


def _stage_model(target: Path, model: str | None) -> _Step:
    """The fastembed model, when the local-embed extra is installed or one is named."""
    if importlib.util.find_spec("fastembed") is None:
        if model is None:
            return _Step("embedding model", "SKIP", "local-embed extra not installed")
        return _Step(
            "embedding model", "FAIL", 'needs fastembed: pip install "repowise[local-embed]"'
        )
    from repowise.core.providers.embedding.fastembed import fetch_model

    try:
        name = fetch_model(str(target), model)
    except Exception as exc:
        return _Step("embedding model", "FAIL", str(exc) or type(exc).__name__)
    return _Step("embedding model", "OK", name, {"FASTEMBED_CACHE_PATH": str(target)})


def _stage_web(target: Path) -> _Step:
    """The web UI tarball for this version, from GitHub or ``REPOWISE_WEB_BUNDLE``."""
    from repowise.cli import __version__
    from repowise.cli.commands.serve_cmd._web_assets import (
        WEB_BUNDLE_ENV,
        WEB_TARBALL,
        WEB_VERSION_FILE,
        fetch_web_tarball,
        shown_source,
        web_bundle_source,
    )

    target.mkdir(parents=True, exist_ok=True)
    dest = target / WEB_TARBALL
    source = web_bundle_source(__version__)
    # Through a temp name: a failed fetch keeps a tarball already in the bundle,
    # and a source that is the bundle itself never deletes its only copy.
    partial = dest.with_name(dest.name + ".part")
    error = fetch_web_tarball(source, partial, __version__)
    if error is not None:
        partial.unlink(missing_ok=True)
        return _Step("web UI", "FAIL", f"{shown_source(source)}: {error}")
    partial.replace(dest)
    (target / WEB_VERSION_FILE).write_text(__version__, encoding="utf-8")
    return _Step("web UI", "OK", f"{WEB_TARBALL} for {__version__}", {WEB_BUNDLE_ENV: str(target)})


def _stage_wheels(
    target: Path, extras: str, platform_tag: str | None, python_version: str | None
) -> _Step:
    """``pip download`` of this repowise version; pip reads ``PIP_INDEX_URL`` itself."""
    from repowise.cli import __version__

    if importlib.util.find_spec("pip") is None:
        # Environments made by uv leave pip out, and pip download is the only
        # wheelhouse builder that honours --platform and --python-version.
        return _Step(
            "wheels",
            "FAIL",
            "pip is not installed in this environment (uv leaves it out). "
            "Add it with `uv pip install --python "
            f'"{sys.executable}" pip` or `"{sys.executable}" -m ensurepip`, then run again',
        )
    spec = f"repowise[{extras}]=={__version__}" if extras else f"repowise=={__version__}"
    cmd = [sys.executable, "-P", "-m", "pip", "download", spec, "-d", str(target)]
    cmd.append("--only-binary=:all:")
    for tag in _pip_platforms(platform_tag):
        cmd += ["--platform", tag]
    if python_version:
        cmd += ["--python-version", python_version]
    # pip's own progress shows: a full resolve takes minutes.
    console.print(f"[dim]Downloading wheels for {escape(spec)} (pip download)...[/dim]")
    result = subprocess.run(cmd, check=False)
    if result.returncode != 0:
        return _Step("wheels", "FAIL", f"pip exited {result.returncode}, see its output above")
    count = len(list(target.glob("*.whl")))
    hint = f'pip install --no-index --find-links "{target}" "{spec}"'
    detail = f"{count} wheels. Install with: {hint}"
    host = f"{sys.version_info.major}{sys.version_info.minor}"
    if python_version and python_version.replace(".", "") != host:
        # pip evaluates dependency markers (python_version < ...) on this interpreter.
        detail += f". Dependency markers were read for this Python, so run with {python_version}"
    return _Step("wheels", "OK", detail)


def _pip_platforms(tag: str | None) -> list[str]:
    """*tag*, plus the older glibc tags a ``manylinux_2_N`` machine also installs.

    pip matches only the tags it is given, and the wheels repowise needs are
    built for different glibc versions, so one tag never resolves them all.
    """
    if not tag:
        return []
    match = re.fullmatch(r"manylinux_2_(\d+)_(\w+)", tag)
    if match is None:
        return [tag]
    newest, arch = int(match[1]), match[2]
    # x86 wheels go back to glibc 2.5, every other architecture starts at 2.17.
    oldest = 5 if arch in ("x86_64", "i686") else 17
    tags = [tag] + [f"manylinux_2_{n}_{arch}" for n in range(newest - 1, oldest - 1, -1)]
    if newest >= 17:
        tags.append(f"manylinux2014_{arch}")  # pip adds manylinux2010 and manylinux1 to it
    return tags


def write_manifest(directory: Path) -> int:
    """Write ``MANIFEST`` (``sha256  relative/path`` per file) and return the file count."""
    lines = []
    # Nothing pruned: every file in the bundle is listed.
    for root, dirs, files in walk_repo(directory, prune_dirs=frozenset(), prune_nested_git=False):
        dirs.sort()
        for name in sorted(files):
            path = Path(root) / name
            rel = path.relative_to(directory).as_posix()
            if rel == MANIFEST_NAME:
                continue
            with open(path, "rb") as fh:
                lines.append(f"{hashlib.file_digest(fh, 'sha256').hexdigest()}  {rel}")
    # LF endings on every OS, so sha256sum -c reads it anywhere.
    (directory / MANIFEST_NAME).write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    return len(lines)
