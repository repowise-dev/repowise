"""Git hook management for repowise auto-sync and the opt-in security check.

Installs/uninstalls the sync block that runs ``repowise update`` in the
background whenever HEAD moves (post-commit, post-merge and post-rewrite),
keeping the wiki in sync automatically, and on request a pre-commit block that
runs ``repowise security check --staged``.

Each block uses start/end markers so it can safely coexist with other hooks
in the same file (a lint hook, another tool's index hook).
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
from pathlib import Path

from repowise.core.git_hooks import SYNC_HOOK_MARKER as _HOOK_MARKER
from repowise.core.git_hooks import git_root as _git_root
from repowise.core.git_hooks import hooks_dir as _hooks_dir
from repowise.core.git_hooks import (
    husky_user_hook_dir as _husky_user_hook_dir,  # noqa: F401 (tests import it here)
)
from repowise.core.git_hooks import is_git_private_hooks_dir
from repowise.core.git_hooks import shadowed_sync_hook_reason as _shadowed_sync_hook_reason

_HOOK_MARKER_END = "# repowise-hook-end"

#: Every hook that carries the sync block. post-commit covers a commit made in
#: this checkout; post-merge covers ``git pull`` and merges (fast-forward too,
#: which run no post-commit); post-rewrite covers rebase and ``--amend``. A
#: commit that fires two of them runs one update: the block's guard coalesces
#: them. post-checkout is left out on purpose: a branch switch is a deliberate
#: move to another commit, and reindexing on every switch costs more than the
#: stale-index notice it would save. ``post-commit`` comes first: it is the
#: hook every other read (doctor, setup, uninstall inventory) anchors on.
SYNC_HOOK_NAMES = ("post-commit", "post-merge", "post-rewrite")
_SIBLING_HOOK_NAMES = SYNC_HOOK_NAMES[1:]
SECURITY_HOOK_NAME = "pre-commit"

# Fingerprints of pre-marker legacy hook bodies. When ``install`` is called
# over the top of a file containing these, we strip the legacy block rather
# than appending a second copy. The legacy block was unreachable due to a
# trailing ``exit 0`` and on Windows would fail every commit because
# ``uv run repowise update`` rebuilt the venv from a fresh resolve.
#
# DO NOT add fingerprints from *marker-bracketed* old hook bodies here —
# those are handled by ``_replace_marker_block`` instead. The strip path
# below walks until it finds ``exit 0``, which marker-bracketed bodies
# don't have, so a fingerprint match against them would over-delete and
# clobber unrelated hook content past the marker.
_LEGACY_HOOK_FINGERPRINTS = (
    "[repowise] Triggering incremental wiki update",
    "/tmp/repowise-update.log",
)

# Post-commit hook contract. Works cross-platform because git always runs
# hooks under a POSIX shell (``/bin/sh`` on Linux/macOS, git-bash on
# Windows), so the same script body is correct everywhere — no platform
# detection needed.
#
# Two responsibilities:
#
#   1. Drop a ``.update.queued`` marker *before* backgrounding the update.
#      Closes the race window where the agent-side augment hook would
#      otherwise warn "wiki is stale" during the ~1–5 second start-up of
#      ``repowise update`` (Python import, DB open) before the real lock
#      file lands on disk. The marker is read by ``augment_cmd`` and
#      treated identically to a held lock.
#
#   2. Capture the update's output to ``.repowise/.update.log``. Previously
#      the hook piped to ``/dev/null``, which made silent failures
#      impossible to diagnose — the symptom was just "state never moves".
#      The log is appended; ``update_cmd`` truncates it on its next run
#      via ``rotate_update_log_if_needed`` so it can't grow without bound.
#
# The outer ``( ... )`` runs synchronously, so the queued marker is written
# (and the augment hook sees it on the *next* tool call after the commit)
# before the heavy update spawns into the background. It is a subshell, not a
# brace group, because the block shares a file with the user's own hook: its
# early ``exit 0`` must end the block, not the script, or the user's lines
# after it never run in a repo without ``.repowise/state.json``.
#
# Two gates keep a default-on hook boring. It fires only when
# ``.repowise/state.json`` exists, which is the precondition ``repowise
# update`` itself checks, so a dry-run directory or a deleted store does not
# fail on every commit forever. And when ``repowise`` is not on PATH it looks
# only in the repo's own ``.venv``; the old ``uv run`` fallback resolved
# whatever project ``uv`` found above the repo, on every commit, in repos
# that were not Python projects at all.
#
# This is the unpinned body. :func:`_hook_script` puts the install that wrote
# the hook in front of the PATH lookup, as the agent hooks do, so a commit
# made where that install is not on PATH (an IDE, a venv not activated) still
# syncs.
_HOOK_SCRIPT = """\
# repowise-hook-start
# Auto-syncs repowise wiki after each commit (background, non-blocking).
# Installed by: repowise hook install
(
  NL='
'
  INFO=$(git rev-parse --show-toplevel HEAD 2>/dev/null) || :
  ROOT="${INFO%%$NL*}"
  [ -n "$ROOT" ] || exit 0
  [ -f "$ROOT/.repowise/state.json" ] || exit 0
  HEAD="${INFO#*$NL}"
  case "$HEAD" in
    "$ROOT"|HEAD) HEAD="" ;;
  esac
  NOW=$(date '+%s%n%a %b %e %H:%M:%S %Z %Y' 2>/dev/null) || NOW=""
  TS="${NOW%%$NL*}"
  AT="${NOW#*$NL}"
  [ "$AT" != "$NOW" ] || AT=""
  if [ -n "$TS" ]; then
    printf '{"target_commit":"%s","queued_at":%s}\\n' "$HEAD" "$TS" \\
      > "$ROOT/.repowise/.update.queued" 2>/dev/null || true
  fi
  LOG="$ROOT/.repowise/.update.log"
  {
    printf '\\n--- %s hook fired at %s for HEAD %s ---\\n' \\
      "$(basename "$0" 2>/dev/null)" "$AT" "$HEAD"
  } >> "$LOG" 2>/dev/null || true
  # Coalesce a burst of commits into one update (#5353). The directory is the
  # guard, and it is taken inside the backgrounded subshell so the trap that
  # releases it fires when the update exits — a trap on the outer block never
  # does, because that block exits as soon as it has backgrounded the work.
  #
  # The age escape is the part that matters: a run killed mid-flight leaves the
  # directory, and without it every later commit is silently skipped. A hook
  # that does nothing looks exactly like one that is working.
  #
  # A hook that finds the guard held leaves .update.hook-pending so the holder
  # runs again for its commit. It writes the marker before it tries the guard,
  # and the holder releases the guard before it looks for the marker, so every
  # commit is either seen through the marker or takes the guard itself.
  GUARD="$ROOT/.repowise/.update.lock.d"
  PENDING="$ROOT/.repowise/.update.hook-pending"
  : > "$PENDING" 2>/dev/null || true
  find "$GUARD" -maxdepth 0 -mmin +120 -exec rmdir {} \\; 2>/dev/null
  (
    if ! mkdir "$GUARD" 2>/dev/null; then
      exit 0
    fi
    trap 'rmdir "$GUARD" 2>/dev/null' EXIT
    cd "$ROOT" || exit 1
    run_update() {
      if command -v repowise >/dev/null 2>&1; then
        repowise update >> "$LOG" 2>&1
      elif [ -x "$ROOT/.venv/bin/repowise" ]; then
        "$ROOT/.venv/bin/repowise" update >> "$LOG" 2>&1
      elif [ -x "$ROOT/.venv/Scripts/repowise.exe" ]; then
        "$ROOT/.venv/Scripts/repowise.exe" update >> "$LOG" 2>&1
      fi
    }
    # A commit that lands while a run is in flight cannot take the guard, and
    # the run has already read HEAD, so it would leave that commit unindexed
    # and, because it also clears .update.queued, silence the stale warning that
    # would have said so. Run again until HEAD holds still (#5518). No cap on
    # passes: a capped loop drops the commit that lands during the last one.
    while :; do
      rm -f "$PENDING"
      # Refresh the guard's age so a long burst is not taken for a killed run.
      touch "$GUARD" 2>/dev/null || :
      before=$(git rev-parse HEAD 2>/dev/null) || before=""
      run_update
      after=$(git rev-parse HEAD 2>/dev/null) || after=""
      [ "$after" != "$before" ] && continue
      trap - EXIT
      rmdir "$GUARD" 2>/dev/null || :
      # A commit after the HEAD check above found the guard still held and left
      # only the marker. Take the guard back and run for it; if that commit's
      # own hook took the guard first, that hook runs instead.
      [ -f "$PENDING" ] || break
      after=$(git rev-parse HEAD 2>/dev/null) || after=""
      [ "$after" != "$before" ] || break
      mkdir "$GUARD" 2>/dev/null || break
      trap 'rmdir "$GUARD" 2>/dev/null' EXIT
    done
  ) &
) >/dev/null 2>&1
# repowise-hook-end
"""

_PATH_LOOKUP = "      if command -v repowise >/dev/null 2>&1; then\n"
_PINNED_RE = re.compile(r"^      if \[ -x '((?:[^']|'\"'\"')*)' \]; then$", re.MULTILINE)


def _pinned_repowise() -> str:
    """The running install's ``repowise`` script, or the bare name when it cannot be pinned."""
    from repowise.cli.mcp_config import resolve_repowise_command

    return resolve_repowise_command()


def _hook_script() -> str:
    """The post-commit block, running this install's ``repowise`` before the PATH lookup.

    The pinned path is per-machine, which is fine here: git hooks are never
    committed. A bare name (``python -m``, a uvx cache) gives the unpinned body.
    """
    pinned = _pinned_repowise()
    if "/" not in pinned and "\\" not in pinned:
        return _HOOK_SCRIPT
    quoted = "'" + pinned.replace("'", "'\"'\"'") + "'"
    run = f'      if [ -x {quoted} ]; then\n        {quoted} update >> "$LOG" 2>&1\n      el'
    return _HOOK_SCRIPT.replace(_PATH_LOOKUP, run + _PATH_LOOKUP.lstrip(), 1)


def _block_pin(block: str) -> str | None:
    """The install path a post-commit block pins, or None when it has none."""
    match = _PINNED_RE.search(block)
    return match.group(1).replace("'\"'\"'", "'") if match else None


_SECURITY_MARKER = "# repowise-security-hook-start"
_SECURITY_MARKER_END = "# repowise-security-hook-end"

# Pre-commit contract: only exit 1 (the gate failed) blocks the commit. Exit 2
# (the check could not run) and a missing ``repowise`` let it through, because
# a broken tool must not stop anyone committing. ``|| RW_STATUS=$?`` keeps a
# ``sh -e`` hook alive to read the code, and there is no ``exit 0`` at the end,
# so the user's own pre-commit lines after the block still run.
_SECURITY_HOOK_SCRIPT = """\
# repowise-security-hook-start
# Blocks a commit whose staged lines add a security finding.
# Installed by: repowise hook install --security (skip once: git commit --no-verify)
RW_ROOT=$(git rev-parse --show-toplevel 2>/dev/null) || RW_ROOT=""
RW_BIN=""
if command -v repowise >/dev/null 2>&1; then
  RW_BIN=repowise
elif [ -x "$RW_ROOT/.venv/bin/repowise" ]; then
  RW_BIN="$RW_ROOT/.venv/bin/repowise"
elif [ -x "$RW_ROOT/.venv/Scripts/repowise.exe" ]; then
  RW_BIN="$RW_ROOT/.venv/Scripts/repowise.exe"
fi
if [ -n "$RW_BIN" ]; then
  RW_STATUS=0
  "$RW_BIN" security check --staged || RW_STATUS=$?
  if [ "$RW_STATUS" -eq 1 ]; then
    echo "repowise: commit blocked by the security check (git commit --no-verify skips it)." >&2
    exit 1
  elif [ "$RW_STATUS" -ne 0 ]; then
    echo "repowise: the security check could not run (exit $RW_STATUS); commit allowed." >&2
  fi
else
  echo "repowise: repowise not found; security check skipped, commit allowed." >&2
fi
# repowise-security-hook-end
"""


def _write_hook(hook_path: Path, content: str) -> None:
    """Write a hook script with LF endings and make it executable.

    sh reads ``then\\r`` as a syntax error, and a pre-commit hook that errors
    blocks every commit.
    """
    hook_path.write_text(content, encoding="utf-8", newline="\n")
    # Make executable (no-op on Windows but harmless)
    with contextlib.suppress(OSError):
        hook_path.chmod(hook_path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def removal_blocked_reason(repo_path: Path, hooks_dir: Path) -> str | None:
    """Why the hook at *hooks_dir* must not be removed from *repo_path*, or ``None``.

    Two shapes, both about a hooks directory that outlives this one repo.

    A linked git worktree stores no hooks of its own: ``_hooks_dir`` follows
    ``--git-path``, which resolves through the worktree's common dir straight
    to the main checkout's ``.git/hooks``. Removing the hook from a worktree
    would remove the one hook every other worktree (including the main
    checkout) also runs on their own commits.

    A global ``core.hooksPath`` (husky, lefthook, a user dotfile) is the same
    problem at machine scope: the directory is shared across every repo that
    points at it, and ``uninstall`` is deliberately scoped to one repo (unlike
    ``repowise hook uninstall``, whose whole job is the hooks command).
    """
    from repowise.cli.worktree import detect_worktree_base

    base = detect_worktree_base(repo_path)
    if base is not None:
        return f"this is a worktree; the hook lives in the main checkout at {base}"

    root = _git_root(repo_path)
    if root is not None:
        try:
            hooks_dir.resolve().relative_to(root.resolve())
            return None
        except (OSError, ValueError):
            pass
    return (
        "core.hooksPath points outside this repo; removing the hook here "
        "would remove it for every repo that shares it"
    )


def _is_shell_hook(content: str) -> bool:
    """Whether an existing hook file can take an appended POSIX sh block.

    A hook with no shebang, or a sh, bash, dash, zsh or ksh one, can. A hook
    written for node or python cannot, and appending shell to it would break
    the user's own hook on every commit after this one.
    """
    first = content.split("\n", 1)[0].strip()
    if not first.startswith("#!"):
        return True
    return re.search(r"\b(sh|bash|dash|zsh|ksh)\b", first) is not None


def husky_pending_reason(hooks_dir: Path) -> str | None:
    """Why a hook in *hooks_dir* will not run yet, or None if it will.

    Only one case: the husky user-hook directory in a checkout where husky has
    not been installed, so ``core.hooksPath`` points at a ``_`` that is not there
    and git runs nothing. Silent in every other layout.
    """
    if hooks_dir.name != ".husky":
        return None
    if (hooks_dir / "_" / "h").exists():
        return None
    return (
        "husky is not set up in this checkout (no .husky/_), so git runs no hooks "
        "here yet -- run your package manager's install to activate it"
    )


def _strip_legacy_block(content: str) -> tuple[str, bool]:
    """Remove a pre-marker repowise hook body from *content*.

    Older versions of repowise wrote a hook body without start/end markers
    that ended in ``exit 0``, which made the marker block (when later
    appended) unreachable. We detect those by fingerprint and excise the
    surrounding shell block. Returns the cleaned content and whether
    anything was stripped.
    """
    if not any(fp in content for fp in _LEGACY_HOOK_FINGERPRINTS):
        return content, False

    lines = content.splitlines()
    # The legacy block always starts with a shell comment that mentions the
    # hook's purpose and ends at the explicit ``exit 0`` line below the
    # backgrounded subshell. Walk forward until we see ``exit 0`` and drop
    # everything from the first fingerprint line up to and including it.
    start = None
    for i, line in enumerate(lines):
        if any(fp in line for fp in _LEGACY_HOOK_FINGERPRINTS):
            # Walk back to the nearest comment header so we drop the whole
            # block, not just the inner echo line.
            start = i
            for j in range(i - 1, -1, -1):
                stripped = lines[j].strip()
                if stripped.startswith("# post-commit hook") or stripped.startswith("# Auto-syncs"):
                    start = j
                    break
                if not stripped or stripped.startswith("#!"):
                    break
            break

    if start is None:
        return content, False

    end = start
    for k in range(start, len(lines)):
        if lines[k].strip() == "exit 0":
            end = k
            break
        end = k

    cleaned = "\n".join(lines[:start] + lines[end + 1 :]).rstrip() + "\n"
    return cleaned, True


def _marker_block_re(start: str, end: str) -> re.Pattern[str]:
    return re.compile(rf"{re.escape(start)}.*?{re.escape(end)}\n?", flags=re.DOTALL)


def _replace_marker_block(
    content: str,
    new_block: str,
    start: str = _HOOK_MARKER,
    end: str = _HOOK_MARKER_END,
) -> tuple[str, bool]:
    """Replace an existing repowise marker block in place. Returns (content, replaced).

    Used when the hook is being upgraded: the marker is present but the
    body differs from the current ``_HOOK_SCRIPT``. We must not just bail
    with "already installed" — the user expects ``repowise hook install``
    to ship the latest hook script after a repowise upgrade.

    Only edits the marker-bracketed region; everything before ``_HOOK_MARKER``
    and after ``_HOOK_MARKER_END`` (other tools' hooks) is preserved.

    Implementation note: we use a *callable* repl with ``re.sub`` rather than
    passing the new block as a string. ``re.sub`` processes backslash
    escapes in string repls — so a literal ``\\n`` inside the hook script
    (e.g. a ``printf '%s\\n'`` format) would silently become a real newline,
    breaking the shell quoting of the printf format string. A callable
    bypasses escape processing entirely.
    """
    pattern = _marker_block_re(start, end)
    if not pattern.search(content):
        return content, False
    replacement_text = new_block.rstrip() + "\n"
    new_content = pattern.sub(lambda _m: replacement_text, content, count=1)
    return new_content, new_content != content


def install(repo_path: Path) -> str:
    """Install the repowise sync block in every hook of :data:`SYNC_HOOK_NAMES`.

    Behaves correctly under upgrades: when the marker block exists but its
    body is older than ``_HOOK_SCRIPT``, the block is replaced in place
    (preserving any unrelated hook content around it), and a repo that has
    only the post-commit block from an older release gains the others.
    Pre-marker legacy bodies are stripped before the new block is installed.
    Returns a human-readable status message describing what changed; the
    post-commit hook decides it, and a sibling that could not take the block
    is named in it.
    """
    root = _git_root(repo_path)
    if root is None:
        return "not a git repository"

    hooks_dir = _hooks_dir(repo_path)
    if hooks_dir is None:
        return "not a git repository"
    hooks_dir.mkdir(parents=True, exist_ok=True)

    pending = husky_pending_reason(hooks_dir)
    script = _hook_script()

    try:
        state = _write_sync_block(hooks_dir / "post-commit", script)
    except UnicodeDecodeError:
        return "not installed: the existing post-commit hook could not be read"
    except OSError:
        # The read and the write both raise OSError; only the read can raise
        # UnicodeDecodeError. Name both causes instead of blaming the read.
        return "not installed: the existing post-commit hook could not be read or updated"
    if state.startswith("not installed"):
        return state
    notes = [pending] if pending else []
    for name in _SIBLING_HOOK_NAMES:
        try:
            sibling = _write_sync_block(hooks_dir / name, script)
        except (OSError, UnicodeDecodeError):
            sibling = f"not installed: the existing {name} hook could not be read"
        if sibling.startswith("not installed"):
            notes.append(f"{name} {sibling}")
            continue
        if sibling.startswith(("installed", "upgraded")) and state.startswith("already installed"):
            # The post-commit block was current but this hook was missing or
            # old: something did change, and "already installed" would hide it.
            state = state.replace("already installed", "upgraded", 1)
        if sibling.endswith("but not executable") and not state.endswith("but not executable"):
            state = f"{state} but not executable"
    return f"{state} ({'; '.join(notes)})" if notes else state


def _write_sync_block(hook_path: Path, block: str) -> str:
    """Put the sync *block* in *hook_path*, keeping everything else in the file.

    Returns ``installed``, ``upgraded``, ``migrated legacy hook`` or ``already
    installed`` (each with ``but not executable`` when the file cannot run), or
    ``not installed: ...`` when the existing hook is not a shell script.
    """
    migrated_legacy = False
    if hook_path.exists():
        content = hook_path.read_text(encoding="utf-8")
        if not _is_shell_hook(content):
            return f"not installed: the existing {hook_path.name} hook is not a shell script"
        content, migrated_legacy = _strip_legacy_block(content)
        if migrated_legacy:
            _write_hook(hook_path, content)

        if _HOOK_MARKER in content:
            # Marker block present. Decide whether to leave alone or upgrade.
            current_block = block.rstrip() + "\n"
            if current_block in content:
                state = "migrated legacy hook" if migrated_legacy else "already installed"
                return _with_hook_execution_state(hook_path, state)
            content, replaced = _replace_marker_block(content, block)
            if replaced:
                _write_hook(hook_path, content)
                return _with_hook_execution_state(hook_path, "upgraded")
            return "already installed"
        # Append to existing hook
        _write_hook(hook_path, content.rstrip() + "\n\n" + block)
    else:
        _write_hook(hook_path, "#!/bin/sh\n" + block)

    return _with_hook_execution_state(hook_path, "installed")


def heal(repo_path: Path) -> bool:
    """Bring an installed sync block up to date when no live install owns it.

    Rewrites a post-commit block that pins nothing (older releases), pins this
    install, or pins an install that is gone. A block pinned to another install
    that still exists is left, so two installs on one machine do not take turns
    rewriting it; ``install`` repins unconditionally. The post-merge and
    post-rewrite hooks then carry the same block as post-commit, which is how a
    repo set up by an older release gains them, in git's own ``.git/hooks``
    only. Nothing is added where there is no post-commit block: no block there
    means sync was declined or removed.
    Returns whether a hook changed. Runs only where editor setup is on, as
    ``install`` does.
    """
    found = _installed_post_commit(repo_path)
    if found is None:
        return False
    hook_path, content, block = found
    script = _hook_script()
    changed = False
    pin = _block_pin(block)
    owned_elsewhere = pin is not None and pin != _pinned_repowise() and Path(pin).is_file()
    if block.rstrip() != script.rstrip() and not owned_elsewhere:
        content, replaced = _replace_marker_block(content, script)
        if replaced:
            _write_hook(hook_path, content)
            block = script
            changed = True
    return _mirror_siblings(repo_path, hook_path.parent, block) or changed


def _mirror_siblings(repo_path: Path, hooks_dir: Path, block: str) -> bool:
    """Give the post-merge and post-rewrite hooks *block*. Returns whether one changed.

    Unasked, a new hook file goes only where nobody else sees it. In a
    committed (husky) or shared (global core.hooksPath) directory only a
    sibling that already holds the block is upgraded; status and doctor name
    the missing ones, and ``repowise hook install`` adds them.
    """
    may_add = is_git_private_hooks_dir(repo_path, hooks_dir)
    changed = False
    for name in _SIBLING_HOOK_NAMES:
        sibling = hooks_dir / name
        if not may_add and not _has_sync_block(sibling):
            continue
        try:
            state = _write_sync_block(sibling, block)
        except (OSError, UnicodeDecodeError):
            continue
        changed = changed or state.startswith(("installed", "upgraded", "migrated"))
    return changed


def _installed_post_commit(repo_path: Path) -> tuple[Path, str, str] | None:
    """``(hook path, file content, repowise block)``, or None without a readable block."""
    hooks_dir = _hooks_dir(repo_path)
    hook_path = hooks_dir / "post-commit" if hooks_dir is not None else None
    if hook_path is None or not hook_path.is_file():
        return None
    try:
        content = hook_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    match = _marker_block_re(_HOOK_MARKER, _HOOK_MARKER_END).search(content)
    return (hook_path, content, match.group(0)) if match else None


def _is_executable(path: Path) -> bool:
    if os.name == "nt":
        return True
    try:
        return bool(path.stat().st_mode & stat.S_IXUSR)
    except OSError:
        return False


def _with_hook_execution_state(path: Path, state: str) -> str:
    if os.name != "nt":
        with contextlib.suppress(OSError):
            path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return state if _is_executable(path) else f"{state} but not executable"


def install_security(repo_path: Path) -> str:
    """Install the opt-in pre-commit block running ``repowise security check --staged``.

    The block goes first, right after the shebang, so a user script that ends
    in ``exit 0`` cannot make it unreachable. An older block is replaced in
    place. Returns a human-readable status message.
    """
    if _git_root(repo_path) is None or (hooks_dir := _hooks_dir(repo_path)) is None:
        return "not a git repository"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / SECURITY_HOOK_NAME
    pending = husky_pending_reason(hooks_dir)
    try:
        content = hook_path.read_text(encoding="utf-8") if hook_path.exists() else None
    except (OSError, UnicodeDecodeError):
        return "not installed: the existing pre-commit hook could not be read"
    if content is not None and not _is_shell_hook(content):
        return "not installed: the existing pre-commit hook is not a shell script"
    content, state = _with_security_block(content)
    if state != "already installed":
        _write_hook(hook_path, content)
    return f"{state} ({pending})" if pending else state


def _with_security_block(content: str | None) -> tuple[str, str]:
    """*content* (``None`` for no hook yet) holding the current block, and what changed."""
    block = _SECURITY_HOOK_SCRIPT.rstrip() + "\n"
    if content is None:
        return "#!/bin/sh\n" + block, "installed"
    if block in content:
        return content, "already installed"
    if _SECURITY_MARKER in content:
        content, replaced = _replace_marker_block(
            content, block, _SECURITY_MARKER, _SECURITY_MARKER_END
        )
        return content, "upgraded" if replaced else "already installed"
    if content.startswith("#!"):
        shebang, _, rest = content.partition("\n")
        return f"{shebang}\n{block}{rest}", "installed"
    return f"{block}{content}", "installed"


def uninstall(repo_path: Path) -> str:
    """Remove the repowise sync block from every hook in :data:`SYNC_HOOK_NAMES`.

    Preserves other tools' hook content. Deletes a file entirely if repowise
    was the only content. Reports ``removed`` when any hook held the block,
    otherwise what the post-commit hook said.
    """
    outcomes = [
        _remove_block(repo_path, name, _HOOK_MARKER, _HOOK_MARKER_END) for name in SYNC_HOOK_NAMES
    ]
    removed = [o for o in outcomes if o.startswith("removed")]
    if not removed:
        return outcomes[0]
    state = "removed"
    if any("preserved" in o for o in removed):
        state = "removed (other hook content preserved)"
    # A sibling that could not be read may still hold the block: say so.
    unread = [o for o in outcomes[1:] if o.startswith("could not read")]
    return f"{state}; {'; '.join(unread)}" if unread else state


def uninstall_security(repo_path: Path) -> str:
    """Remove the repowise security block from the pre-commit hook, as :func:`uninstall`."""
    return _remove_block(repo_path, SECURITY_HOOK_NAME, _SECURITY_MARKER, _SECURITY_MARKER_END)


def _remove_block(repo_path: Path, hook_name: str, start: str, end: str) -> str:
    root = _git_root(repo_path)
    if root is None:
        return "not a git repository"

    hooks_dir = _hooks_dir(repo_path)
    if hooks_dir is None:
        return "not a git repository"
    hook_path = hooks_dir / hook_name
    if not hook_path.exists():
        return f"no {hook_name} hook found"

    try:
        content = hook_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return f"could not read {hook_name} hook: {exc}"
    if start not in content:
        return f"repowise hook not found in {hook_name}"

    new_content = _marker_block_re(start, end).sub("", content).strip()

    if not new_content or new_content in ("#!/bin/bash", "#!/bin/sh"):
        hook_path.unlink()
        return "removed"
    else:
        _write_hook(hook_path, new_content + "\n")
        return "removed (other hook content preserved)"


def status(repo_path: Path) -> str:
    """Check if the repowise sync hooks are installed.

    The post-commit hook decides the state. When it is installed but a sibling
    hook lacks the block (a repo set up by an older release), the state stays
    ``installed`` and names the missing hooks and the command that adds them.
    """
    state = _block_status(repo_path, "post-commit", _HOOK_MARKER)
    if not state.startswith("installed"):
        return state
    hooks_dir = _hooks_dir(repo_path)
    if hooks_dir is None:
        return state
    missing = [name for name in _SIBLING_HOOK_NAMES if not _has_sync_block(hooks_dir / name)]
    if not missing:
        return state
    return f"{state} ({' and '.join(missing)} not set up; run 'repowise hook install')"


def sync_hook_files(repo_path: Path) -> list[Path]:
    """The git hook files that carry the repowise sync block."""
    hooks_dir = _hooks_dir(repo_path)
    if hooks_dir is None:
        return []
    return [hooks_dir / name for name in SYNC_HOOK_NAMES if _has_sync_block(hooks_dir / name)]


def _has_sync_block(hook_path: Path) -> bool:
    try:
        return _HOOK_MARKER in hook_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False


def security_status(repo_path: Path) -> str:
    """Check if the repowise security pre-commit block is installed."""
    return _block_status(repo_path, SECURITY_HOOK_NAME, _SECURITY_MARKER)


_SHADOWED_INSTALL_COMMANDS = {
    "post-commit": "repowise hook install",
    "pre-commit": "repowise hook install --security",
}


def _not_installed_status(repo_path: Path, hook_name: str, start: str) -> str:
    install_cmd = _SHADOWED_INSTALL_COMMANDS.get(hook_name, "repowise hook install")
    shadowed = _shadowed_sync_hook_reason(repo_path, hook_name, start, install_command=install_cmd)
    return f"not installed ({shadowed})" if shadowed else "not installed"


def _block_status(repo_path: Path, hook_name: str, start: str) -> str:
    root = _git_root(repo_path)
    hooks_dir = _hooks_dir(repo_path) if root is not None else None
    if hooks_dir is None:
        return "not a git repository"
    hook_path = hooks_dir / hook_name
    if not hook_path.exists():
        return _not_installed_status(repo_path, hook_name, start)

    try:
        content = hook_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return "unreadable"
    if start in content:
        pending = husky_pending_reason(hook_path.parent)
        state = "installed" if _is_executable(hook_path) else "installed but not executable"
        return f"{state} ({pending})" if pending else state

    return _not_installed_status(repo_path, hook_name, start)
