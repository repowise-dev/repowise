"""Node/npm detection and web UI bundle resolution (cache, download, local build)."""

from __future__ import annotations

import os
import posixpath
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import BinaryIO
from urllib.parse import urlsplit, urlunsplit

from rich.markup import escape

from repowise.cli.helpers import console
from repowise.core.forges.remote import strip_credentials
from repowise.core.fs_walk import PRUNED_DIRS, walk_repo
from repowise.core.fsutils import replace_with_retry
from repowise.core.platform.offline import OfflineError, is_offline, require_online
from repowise.core.procutils import try_lock_file, unlock_file
from repowise.core.programs import find_program

_GITHUB_REPO = "repowise-dev/repowise"
WEB_BUNDLE_ENV = "REPOWISE_WEB_BUNDLE"
WEB_TARBALL = "repowise-web.tar.gz"
WEB_VERSION_FILE = "VERSION"
_WEB_CACHE_DIR = Path.home() / ".repowise" / "web"
_MARKER_FILE = _WEB_CACHE_DIR / ".version"
_CACHE_LOCK_TIMEOUT = 2.0
_CACHE_LOCK_POLL = 0.05


_NODE_MIN_MAJOR = 20  # Next.js 15 (see packages/web/package.json engines.node)


def _node_available() -> str | None:
    """Return the path to node binary, or None."""
    return find_program("node")


def _node_major_version(node: str) -> int | None:
    """Return the major version of the *node* binary, or None if it can't be read.

    A failure to invoke or parse is treated as "unknown" rather than fatal — the
    caller decides whether to proceed or fall back.
    """
    try:
        result = subprocess.run(
            [node, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    raw = result.stdout.strip().lstrip("v")
    head = raw.split(".", 1)[0]
    try:
        return int(head)
    except ValueError:
        return None


def _npm_available() -> str | None:
    """Return the path to npm binary, or None."""
    return find_program("npm")


def _web_is_cached(version: str) -> bool:
    """Check if the web frontend is cached and matches the current version."""
    server_js = _WEB_CACHE_DIR / "server.js"
    if not server_js.exists():
        return False
    try:
        return _MARKER_FILE.read_text(encoding="utf-8").strip() == version
    except FileNotFoundError:
        return False


def _find_local_web() -> Path | None:
    """Check if running from the repo with packages/web available."""
    # Check from both __file__ (source installs) and cwd (pip-installed runs)
    roots = [Path(__file__).resolve(), Path.cwd().resolve()]
    for start in roots:
        candidate = start
        for _ in range(10):
            candidate = candidate.parent
            pkg_web = candidate / "packages" / "web"
            if (pkg_web / "package.json").exists():
                return pkg_web
    return None


def _local_build_is_stale(web_dir: Path) -> bool:
    """True if the local .next/standalone bundle is older than any input source.

    Compares the standalone server.js mtime against the newest mtime under the
    source roots that get compiled into the bundle (web/ui/types packages plus
    web's config files). Skips node_modules / .next / .turbo. Used so that a
    cloned monorepo with stale build artifacts falls back to the released
    tarball instead of serving a bundle behind the user's source tree.
    """
    standalone = web_dir / ".next" / "standalone" / "packages" / "web" / "server.js"
    if not standalone.exists():
        return True
    build_mtime = standalone.stat().st_mtime

    repo_root = web_dir.parent.parent  # packages/web → repo root
    # The never-source set plus web build output.
    skip_dirs = PRUNED_DIRS | {"dist"}

    file_inputs: list[Path] = [
        web_dir / "package.json",
        web_dir / "next.config.ts",
        web_dir / "next.config.js",
        web_dir / "tsconfig.json",
    ]
    dir_inputs: list[Path] = [
        web_dir / "src",
        web_dir / "app",
        web_dir / "components",
        web_dir / "lib",
        web_dir / "public",
        repo_root / "packages" / "ui" / "src",
        repo_root / "packages" / "types" / "src",
    ]

    for f in file_inputs:
        if f.exists() and f.is_file() and f.stat().st_mtime > build_mtime:
            return True

    for root in dir_inputs:
        if not root.exists():
            continue
        for dirpath, _dirnames, filenames in walk_repo(root, prune_dirs=skip_dirs):
            for name in filenames:
                try:
                    if os.stat(os.path.join(dirpath, name)).st_mtime > build_mtime:
                        return True
                except OSError:
                    continue
    return False


def _safe_extract_tar(archive: Path, dest: Path) -> None:
    """Extract a .tar.gz into ``dest``, refusing any member that would land outside it."""
    root = dest.resolve()

    def _inside(target: Path) -> bool:
        return target == root or target.is_relative_to(root)

    def _check_name(raw: str, member: str, what: str) -> str:
        name = raw.replace("\\", "/")
        # A colon covers drive-relative names (C:x) and NTFS alternate data streams.
        if (
            name.startswith("/")
            or Path(name).is_absolute()
            or PureWindowsPath(name).drive
            or ":" in name
        ):
            raise ValueError(f"archive {what} is absolute or drive-qualified: {member}")
        return name

    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        symlinks = {posixpath.normpath(m.name.replace("\\", "/")) for m in members if m.issym()}
        for m in members:
            name = _check_name(m.name, m.name, "member path")
            target = (root / name).resolve()
            if not _inside(target):
                raise ValueError(f"archive member escapes the destination: {m.name}")
            # Static resolution cannot follow links the archive itself creates, so no
            # path may pass through one (blocks chains like a -> . then a/b -> ..).
            parts = PurePosixPath(posixpath.normpath(name)).parts
            if any("/".join(parts[:i]) in symlinks for i in range(1, len(parts))):
                raise ValueError(f"archive member passes through a link: {m.name}")
            if m.issym() or m.islnk():
                link = _check_name(m.linkname, m.name, "link target")
                # Symlinks resolve from the member's directory, hardlinks from the root.
                base = target.parent if m.issym() else root
                if not _inside((base / link).resolve()):
                    raise ValueError(f"archive link escapes the destination: {m.name}")
                if m.islnk():
                    lparts = PurePosixPath(posixpath.normpath(link)).parts
                    if any("/".join(lparts[:i]) in symlinks for i in range(1, len(lparts) + 1)):
                        raise ValueError(f"archive link passes through a link: {m.name}")
            elif not (m.isfile() or m.isdir()):
                raise ValueError(f"archive member is not a file or directory: {m.name}")
        # The stdlib data filter (3.11.4+) re-checks the same rules at write time.
        if hasattr(tarfile, "data_filter"):
            tar.extractall(root, members=members, filter="data")
        else:
            tar.extractall(root, members=members)


def web_bundle_source(version: str) -> str:
    """Where the web UI tarball for *version* comes from: a URL or a local file path.

    ``REPOWISE_WEB_BUNDLE`` names the tarball, a folder holding it, or a mirror
    URL (a URL not ending in ``.tar.gz`` is a folder). Unset means the GitHub release.
    """
    override = os.environ.get(WEB_BUNDLE_ENV, "").strip()
    if not override:
        return f"https://github.com/{_GITHUB_REPO}/releases/download/v{version}/{WEB_TARBALL}"
    if "://" in override:
        parts = urlsplit(override)
        if parts.path.endswith(".tar.gz"):
            return override
        return urlunsplit(parts._replace(path=f"{parts.path.rstrip('/')}/{WEB_TARBALL}"))
    path = Path(override).expanduser()
    return str(path / WEB_TARBALL if path.is_dir() else path)


def shown_source(source: str) -> str:
    """*source* as it may be printed: a mirror URL can carry a token in its userinfo or query."""
    return strip_credentials(source) if "://" in source else source


def fetch_web_tarball(source: str, dest: Path, version: str) -> str | None:
    """Copy or download the web UI tarball for *version* to *dest*; the error, or None.

    Checks the result before the caller replaces anything: a mirror's error page
    is not a tarball, and a bundle's ``VERSION`` file must name *version*.
    """
    if "://" in source:
        error = _get_web_tarball(source, dest)
    else:
        error = _copy_web_tarball(source, dest, version)
    return error or _web_tarball_error(dest)


def _web_tarball_error(path: Path) -> str | None:
    """Why *path* is not a web UI tarball (a mirror's error page, say), or None."""
    try:
        with tarfile.open(path, "r:gz") as tar:
            names = {posixpath.normpath(name) for name in tar.getnames()}
    except (tarfile.TarError, OSError, EOFError) as exc:  # EOFError: a truncated gzip
        return f"not a web UI tarball: {exc}"
    return None if "server.js" in names else "not a web UI tarball: no server.js"


def _copy_web_tarball(source: str, dest: Path, version: str) -> str | None:
    # The tarball carries no version, so a bundle writes one beside it.
    staged = Path(source).with_name(WEB_VERSION_FILE)
    try:
        if staged.is_file() and (found := staged.read_text(encoding="utf-8").strip()) != version:
            return f"{source} is the web UI for {found}, not {version}"
        shutil.copyfile(source, dest)
    except (OSError, UnicodeError) as exc:
        return str(exc)
    return None


def _get_web_tarball(source: str, dest: Path) -> str | None:
    import httpx

    try:
        require_online(
            "The web UI download",
            f"Set {WEB_BUNDLE_ENV} to a local copy: the web folder 'repowise offline bundle' "
            "writes on a connected machine.",
        )
        with (
            open(dest, "wb") as out,
            httpx.stream("GET", source, follow_redirects=True, timeout=120) as resp,
        ):
            resp.raise_for_status()
            for chunk in resp.iter_bytes(chunk_size=65536):
                out.write(chunk)
    # These three quote the URL, or part of it, and it can hold a token (see
    # shown_source). So can the signed URL a mirror redirects to.
    except httpx.HTTPStatusError as exc:
        return f"the server answered HTTP {exc.response.status_code}"
    except httpx.InvalidURL:
        return "not a valid URL"
    except httpx.RemoteProtocolError:
        return "the server broke off, or sent an answer or redirect that is not valid HTTP"
    except (OfflineError, httpx.HTTPError, OSError) as exc:
        return str(exc)
    return None


def _wait_for_cache_lock(lock: BinaryIO) -> bool:
    deadline = time.monotonic() + _CACHE_LOCK_TIMEOUT
    while not try_lock_file(lock):
        if time.monotonic() >= deadline:
            return False
        time.sleep(_CACHE_LOCK_POLL)
    return True


def _restore_web_cache(backup: Path, cache: Path) -> None:
    if not backup.exists():
        return
    try:
        replace_with_retry(backup, cache)
    except OSError as exc:
        console.print(
            f"[yellow]Could not restore the previous web UI from {escape(str(backup))}: "
            f"{escape(str(exc))}[/yellow]"
        )


def _publish_web_cache(staged: Path) -> None:
    """Move a prepared bundle into place, restoring the previous one on failure."""
    cache = _WEB_CACHE_DIR
    backup = cache.with_name(f".{cache.name}.previous")
    if backup.exists():
        if cache.exists():
            shutil.rmtree(backup)
        else:
            replace_with_retry(backup, cache)
    if cache.exists():
        replace_with_retry(cache, backup)
    try:
        replace_with_retry(staged, cache)
    except OSError:
        _restore_web_cache(backup, cache)
        raise
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)


def _install_web_archive(archive: Path, version: str) -> None:
    cache = _WEB_CACHE_DIR
    cache.parent.mkdir(parents=True, exist_ok=True)
    with (cache.parent / f".{cache.name}.lock").open("a+b") as lock:
        if not _wait_for_cache_lock(lock):
            if _web_is_cached(version):
                return
            raise TimeoutError("another process is replacing the web UI cache")
        try:
            _stage_and_publish(archive, version)
        finally:
            unlock_file(lock)


def _stage_and_publish(archive: Path, version: str) -> None:
    """Stage a bundle and remove interrupted staging runs under the cache lock."""
    parent = _WEB_CACHE_DIR.parent
    prefix = f".{_WEB_CACHE_DIR.name}.new-"
    for leftover in parent.glob(f"{prefix}*"):
        if not leftover.is_symlink() and leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)
    with tempfile.TemporaryDirectory(prefix=prefix, dir=parent) as path:
        staged = Path(path)
        _safe_extract_tar(archive, staged)
        if not (staged / "server.js").is_file():
            raise ValueError("archive does not contain server.js")
        marker = staged / _MARKER_FILE.name
        marker.unlink(missing_ok=True)
        marker.write_text(version, encoding="utf-8")
        _publish_web_cache(staged)


def _download_web(version: str) -> bool:
    """Fetch the pre-built web frontend (GitHub release or ``REPOWISE_WEB_BUNDLE``) into the cache."""
    source = web_bundle_source(version)
    console.print(f"[dim]Fetching web UI ({escape(shown_source(source))})...[/dim]")
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        error = fetch_web_tarball(source, tmp_path, version)
        if error is not None:
            console.print(f"[yellow]Could not fetch web UI: {escape(error)}[/yellow]")
            return False
        _install_web_archive(tmp_path, version)
        console.print("[green]Web UI cached.[/green]")
        return True
    except Exception as exc:
        console.print(f"[yellow]Failed to extract web UI: {escape(str(exc))}[/yellow]")
        return False
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _build_local_web(web_dir: Path, npm: str) -> bool:
    """Build the Next.js frontend from source, one line per npm step and the time it took.

    npm's own output is captured (it only matters on failure), so each step
    says what runs and how long it usually takes rather than leaving a silent wait.
    Offline it does not run: npm install reaches the registry and the build
    fetches web fonts.
    """
    if is_offline():
        console.print("[yellow]REPOWISE_OFFLINE is set, so the web UI is not rebuilt.[/yellow]")
        return False
    start = time.monotonic()
    try:
        # Install deps if needed
        if not (web_dir / "node_modules").exists():
            console.print("[dim]Installing the web UI's packages (npm install)...[/dim]")
            subprocess.run(
                [npm, "install"],
                cwd=str(web_dir),
                check=True,
                capture_output=True,
            )
        console.print("[dim]Building the web UI (npm run build, usually 1 to 3 minutes)...[/dim]")
        subprocess.run(
            [npm, "run", "build"],
            cwd=str(web_dir),
            check=True,
            capture_output=True,
        )
        console.print(f"[dim]Built the web UI in {time.monotonic() - start:.0f}s.[/dim]")
        return True
    except subprocess.CalledProcessError as exc:
        console.print(f"[yellow]Web UI build failed: {exc}[/yellow]")
        return False
