"""Where git looks for this repository's hooks, and whether the sync hook is there.

Read-only: ``repowise.cli.hooks`` writes the hooks and imports these, so the
CLI, the server and the MCP server answer "is sync on" from the same reads.
"""

from __future__ import annotations

from pathlib import Path

#: The opening marker of the post-commit block ``repowise hook install`` writes.
SYNC_HOOK_MARKER = "# repowise-hook-start"


def git_root(path: Path) -> Path | None:
    """Walk up to find .git directory."""
    current = path.resolve()
    for parent in [current, *current.parents]:
        if (parent / ".git").exists():
            return parent
    return None


def hooks_dir(repo_path: Path) -> Path | None:
    """Resolve the real hooks directory for *repo_path*.

    A normal repo keeps ``.git/hooks`` under ``.git``, but a git **worktree**
    stores ``.git`` as a *file* (``gitdir: <path>``) pointing at the shared
    metadata dir — so ``root / ".git" / "hooks"`` is ``NotADirectoryError``
    territory. Ask git for the real hooks path so both layouts work, and fall
    back to the ``.git/hooks`` heuristic when git is unavailable or not a repo.

    ``git rev-parse --git-path hooks`` also honours ``core.hooksPath``, which
    husky and lefthook both set. A *global* ``core.hooksPath`` (say
    ``~/.githooks``) resolves outside any repo, so the hook is shared:
    ``status`` then reports installed from every repo, and ``uninstall`` run
    in one repo removes it for all of them. Following the config is still
    correct, because that directory is genuinely where git looks, and the
    hook body is repo-scoped at runtime -- it resolves its own ``$ROOT`` and
    returns early unless ``$ROOT/.repowise`` exists -- so a shared hook is
    inert in repos with no index rather than wrong.
    """
    from .analysis.git_cli import run_git

    try:
        # run_git, not a bare subprocess: under the stdio MCP server a git that
        # inherits the protocol pipe as stdin waits there until the timeout.
        result = run_git(["rev-parse", "--git-path", "hooks"], repo_path, timeout=10)
        if result.returncode == 0:
            p = Path(result.stdout.strip())
            if not p.is_absolute():
                p = repo_path / p
            return husky_user_hook_dir(p)
    except Exception:
        pass
    root = git_root(repo_path)
    if root is None:
        return None
    return root / ".git" / "hooks"


def husky_user_hook_dir(hooks_dir: Path) -> Path:
    """Redirect husky's generated shim directory to its user-hook directory.

    husky points ``core.hooksPath`` at ``.husky/_``, which it regenerates on
    every install and gitignores wholesale (``.husky/_/.gitignore`` is ``*``), so
    a hook written there is deleted by the next ``npm install``. husky's shim
    dispatches to ``.husky/<hook-name>`` one level up, which is the committed,
    durable location.

    Dispatch does not depend on which user hooks already exist. husky writes a
    shim for a fixed list of all 14 git hook names on every install, regardless
    of what is in ``.husky/`` (husky 9.1.7 ``index.js``: the ``l`` array includes
    ``post-commit``, and ``l.forEach`` writes each one unconditionally), and each
    shim sources ``_/h``, which execs ``.husky/<name>`` when that file exists and
    exits 0 when it does not. So a hook written here is picked up immediately
    rather than waiting for the next ``npm install``.

    The exception is a checkout where husky has never run: ``.husky/_`` does not
    exist, ``core.hooksPath`` points at a missing directory, and git therefore
    runs no hooks at all -- husky's own included. Writing to ``.husky/`` is still
    the right destination, since it survives, but nothing fires until husky is
    installed. :func:`husky_pending_reason` reports that so it is visible at
    install time instead of looking like a working hook.
    """
    if hooks_dir.name != "_":
        return hooks_dir
    # Only remap a directory that really is husky's, not any directory named
    # "_". The generated helpers are the strongest signal, but they are absent
    # in a fresh worktree where husky has not been installed yet; there the
    # parent being a ``.husky`` directory is what identifies the layout.
    is_husky = any((hooks_dir / marker).exists() for marker in ("h", "husky.sh"))
    if not (is_husky or hooks_dir.parent.name == ".husky"):
        return hooks_dir
    return hooks_dir.parent


def sync_hook_installed(repo_path: Path) -> bool | None:
    """Whether the post-commit hook carries the sync block; ``None`` outside a git repo.

    One git call and one file read. Says nothing about whether the hook can
    run (``repowise hook status`` and doctor say that).
    """
    if git_root(repo_path) is None:
        return None
    found = hooks_dir(repo_path)
    if found is None:
        return None
    try:
        return SYNC_HOOK_MARKER in (found / "post-commit").read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError):
        return None


def _default_hooks_dir(repo_path: Path, root: Path) -> Path | None:
    """Locate git's unconfigured ``.git/hooks`` (resolving linked worktree common dir)."""
    from .analysis.git_cli import run_git

    candidate: Path | None = None
    try:
        result = run_git(["rev-parse", "--git-common-dir"], repo_path, timeout=10)
        if result.returncode == 0:
            common = Path(result.stdout.strip())
            if not common.is_absolute():
                common = (repo_path / common).resolve()
            candidate = common / "hooks"
    except (OSError, ValueError):
        candidate = None
    if candidate is not None and candidate.is_dir():
        return candidate
    fallback = root / ".git" / "hooks"
    return fallback if fallback.is_dir() else None


def is_git_private_hooks_dir(repo_path: Path, hooks: Path) -> bool:
    """Whether *hooks* is git's own ``.git/hooks``: not committed, not shared.

    False for a ``core.hooksPath`` directory (husky's ``.husky``, a team's
    ``.githooks``, a global dotfile directory), where a new hook file is a
    change other people or other repos see.
    """
    root = git_root(repo_path)
    default = _default_hooks_dir(repo_path, root) if root is not None else None
    return default is not None and _same_path(default, hooks)


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.resolve() == right.resolve()
    except OSError:
        return left == right


def _contains_marker(path: Path, marker: str) -> bool:
    if not path.exists():
        return False
    try:
        return marker in path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False


def shadowed_sync_hook_reason(
    repo_path: Path,
    hook_name: str = "post-commit",
    marker: str = SYNC_HOOK_MARKER,
    *,
    install_command: str | None = None,
) -> str | None:
    """Explain if the sync hook is stranded in .git/hooks while core.hooksPath points elsewhere.

    When a project sets ``core.hooksPath`` after ``repowise init`` has already
    written the hook to ``.git/hooks/post-commit``, git stops executing the
    hook under ``.git/hooks`` and looks only in the configured directory.
    """
    root = git_root(repo_path)
    configured = hooks_dir(repo_path) if root is not None else None
    if root is None or configured is None:
        return None

    default_dir = _default_hooks_dir(repo_path, root)
    if default_dir is None or _same_path(default_dir, configured):
        return None
    if _contains_marker(configured / hook_name, marker):
        return None
    if not _contains_marker(default_dir / hook_name, marker):
        return None

    try:
        display_path = str(configured.relative_to(root))
    except ValueError:
        display_path = str(configured)
    cmd = install_command or (
        "repowise hook install --security" if hook_name == "pre-commit" else "repowise hook install"
    )
    return f"{hook_name} hook is in .git/hooks but core.hooksPath is {display_path}; run '{cmd}'"
