"""Git-worktree detection and index seeding.

Shared by ``repowise init`` (explicit ``--seed-from`` and auto-detection) and
``repowise update`` (auto-seed of an unindexed worktree). A linked worktree
already knows its base checkout: its ``.git`` is a file whose common dir lives
under the base checkout's ``.git``, so seeding needs no user-supplied path.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path

from rich.markup import escape

from repowise.cli.helpers import (
    UPDATE_LOCK_FILENAME,
    UPDATE_QUEUED_FILENAME,
    as_commit_id,
    console,
    warn,
)

_SEED_TEMPDIR_STALENESS_SECS = 3600


def _git_output(args: list[str], cwd: Path) -> str:
    try:
        return subprocess.check_output(
            ["git", *args], cwd=cwd, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def detect_worktree_base(repo_path: Path) -> Path | None:
    """Return the base checkout of a linked git worktree, else None.

    Read from git's own metadata files, without a subprocess; see
    :func:`repowise.core.git_head.linked_worktree_base`.
    """
    from repowise.core.git_head import linked_worktree_base

    return linked_worktree_base(repo_path)


def base_is_seedable(base: Path) -> bool:
    """True when a checkout has the index artifacts seeding copies."""
    return (base / ".repowise" / "state.json").exists() and (
        base / ".repowise" / "wiki.db"
    ).exists()


def sweep_stale_seed_backups(paths: list[Path]) -> None:
    """Remove leftovers from previously disrupted seeds."""
    now = time.time()
    for root in paths:
        for glob_pattern in (".repowise.bak.*", ".repowise-seed-*"):
            for p in root.glob(glob_pattern):
                if p.is_dir():
                    try:
                        if ".repowise.bak." in p.name:
                            shutil.rmtree(p, ignore_errors=True)
                        else:
                            mtime = p.stat().st_mtime
                            if now - mtime > _SEED_TEMPDIR_STALENESS_SECS:
                                shutil.rmtree(p, ignore_errors=True)
                    except OSError:
                        pass


def _seed_commit_refusal(repo: Path, commit: str, *, require_ancestor: bool) -> str | None:
    """Why *commit* cannot start a seeded index in *repo*, or None when it can."""
    if as_commit_id(commit) is None:
        return "is not a commit id"
    if require_ancestor:
        args = ["merge-base", "--is-ancestor", "--end-of-options", commit, "HEAD"]
        refusal = "is not an ancestor of worktree HEAD"
    else:
        args = ["cat-file", "-e", f"{commit}^{{commit}}"]
        refusal = "is not in this repository"
    try:
        subprocess.check_call(["git", *args], cwd=repo, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return refusal
    return None


def _get_initial_commit(p: Path) -> str:
    return _git_output(["rev-list", "--max-parents=0", "HEAD"], p)


def _adopt_repository_identity(repowise_dir: Path, *, src_repo: Path, dest_repo: Path) -> None:
    """Point the copied wiki.db's repository row at the seeded checkout.

    ``upsert_repository`` matches by ``local_path``. Left untouched, the first
    update in the worktree upserts a second repository row named after the
    worktree dir, and every regenerated page lands under it while the seeded
    pages stay under the base row — prior-page reuse and repo-scoped queries
    both silently split. Rewriting name + local_path (and re-keying the two
    repo-level pages whose id carries the repo name) makes the copy fully the
    worktree's own. Ceiling: the vector store keeps the old page id until the
    page is regenerated, so semantic search can return an id that no longer
    resolves; re-keying vectors needs the store open, which seeding avoids. Best-effort: an unmatched row means the base index is
    unusual, and falling through leaves today's (pre-fix) behavior.
    """
    db = repowise_dir / "wiki.db"
    with closing(sqlite3.connect(db)) as conn:
        row = conn.execute(
            "SELECT id, name FROM repositories WHERE local_path = ?", (str(src_repo),)
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT id, name FROM repositories WHERE name = ?", (src_repo.name,)
            ).fetchone()
        if row is None:
            return
        repo_id, old_name = row
        conn.execute(
            "UPDATE repositories SET name = ?, local_path = ? WHERE id = ?",
            (dest_repo.name, str(dest_repo), repo_id),
        )
        # A page id is ``<type>:<target_path>``, so the id moves with the target:
        # generation writes the new id, and a page left under the old one is
        # never regenerated and never found by ``generate --page``. The shared
        # helper carries the pages with their versions, parents and FTS rows.
        from repowise.core.persistence.crud import (
            PAGE_FTS_HAS_REPOSITORY_SQL,
            repo_level_page_rekey_statements,
        )

        has_fts = conn.execute(PAGE_FTS_HAS_REPOSITORY_SQL).fetchone()
        for sql, params in repo_level_page_rekey_statements(
            repo_id, old_name, dest_repo.name, has_page_fts=has_fts is not None
        ):
            conn.execute(sql, params)
        conn.commit()


def _snapshot_database(source: Path, target: Path) -> None:
    """Copy committed rows, including any not yet checkpointed from the WAL."""
    deadline = time.monotonic() + 5
    location = source.absolute().as_uri()
    if not location.startswith("file:///"):
        # A network share: SQLite refuses a host in the URI and takes it in the path.
        location = location.replace("file://", "file:////", 1)

    def check_busy(status: int, _remaining: int, _total: int) -> None:
        # backup() retries a locked source even after the connection timeout.
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() >= deadline:
            raise TimeoutError(f"Database busy while seeding {source}")

    def snapshot(mode: str) -> None:
        uri = f"{location}?mode={mode}"
        with (
            closing(sqlite3.connect(uri, uri=True)) as reader,
            closing(sqlite3.connect(target)) as writer,
        ):
            reader.backup(writer, progress=check_busy)

    try:
        snapshot("ro")
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode != sqlite3.SQLITE_READONLY_ROLLBACK:
            raise
        # Only SQLite can safely roll back a crashed writer's hot journal.
        # rw permits recovery without creating a missing source.
        snapshot("rw")
    shutil.copymode(source, target)


def _copy_seed_tree(source: Path, target: Path) -> None:
    # SQLite can remove sidecars between scandir and copyfile when a session
    # closes. Never copy them separately from the database they belong to.
    databases: set[Path] = set()

    def ignore(directory: str, names: list[str]) -> set[str]:
        skipped = {UPDATE_LOCK_FILENAME, UPDATE_QUEUED_FILENAME}
        for name in names:
            if not name.endswith(".db"):
                continue
            db = Path(directory) / name
            if not db.is_file():
                continue
            with db.open("rb") as f:
                if f.read(16) != b"SQLite format 3\x00":
                    continue
            databases.add(db)
            skipped.update(name + suffix for suffix in ("-wal", "-shm", "-journal"))
        return skipped

    def copy(src: str, dst: str) -> None:
        if Path(src) in databases:
            _snapshot_database(Path(src), Path(dst))
        else:
            shutil.copy2(src, dst)

    shutil.copytree(source, target, dirs_exist_ok=True, ignore=ignore, copy_function=copy)


def seed_index_from_base(
    *,
    root: Path,
    repo_paths: list[Path],
    seed_base: Path,
    include_submodules: bool | None = None,
    dry_run: bool = False,
    require_ancestor: bool = True,
) -> bool:
    """Copy ``.repowise/`` from a base checkout into each target repo.

    Validates per repo (index artifacts present, shared initial commit,
    seed's last_sync_commit is an ancestor of the target HEAD), stages the
    copy into a temp dir, then swaps it in with a rename so a crash mid-copy
    never leaves a half-written index. All-or-nothing across ``repo_paths``:
    one failed validation rolls back every staged copy and returns False.
    Messages give the reason only; the caller says what happens next, since
    init falls back to a full init and update has nothing to fall back to.

    ``include_submodules`` is the caller's CLI flag; pass None to skip the
    conflict warning (update has no such flag).

    ``require_ancestor=False`` accepts any last_sync_commit the target repo
    has. ``update`` passes it: its catch-up diffs two trees, so a base that
    moved past the worktree's fork point is still a valid start, and update
    has no full init to fall back to.
    """
    # A dry run only validates: it must leave the old backups and seed dirs alone.
    if not dry_run:
        sweep_stale_seed_backups([root, *repo_paths])

    temp_dirs: list[tuple[Path, Path]] = []
    success = True

    for r_path in repo_paths:
        r_rel = r_path.relative_to(root)
        src_repo = seed_base / r_rel

        if not base_is_seedable(src_repo):
            console.print(f"[yellow]Seed source {src_repo} is missing .repowise state/db.[/yellow]")
            success = False
            break

        if _get_initial_commit(src_repo) != _get_initial_commit(r_path) or not _get_initial_commit(
            src_repo
        ):
            console.print(
                f"[yellow]Seed source {src_repo} does not share the same initial "
                f"commit as this checkout.[/yellow]"
            )
            success = False
            break

        state_path = src_repo / ".repowise" / "state.json"
        try:
            state_data = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            console.print(f"[yellow]Could not read {escape(str(state_path))}: {exc}[/yellow]")
            success = False
            break
        last_sync_commit = state_data.get("last_sync_commit")
        if not last_sync_commit:
            console.print(f"[yellow]Seed source {src_repo} has no last_sync_commit.[/yellow]")
            success = False
            break

        refusal = _seed_commit_refusal(r_path, last_sync_commit, require_ancestor=require_ancestor)
        if refusal is not None:
            console.print(
                f"[yellow]Seed source {src_repo} last_sync_commit "
                f"{last_sync_commit[:8]} {refusal}.[/yellow]"
            )
            success = False
            break

        source_head = _git_output(["rev-parse", "HEAD"], src_repo)
        if source_head and last_sync_commit != source_head:
            console.print(
                f"[dim]Note: Seed source {src_repo} is behind its HEAD, seeding "
                f"from last synced commit {last_sync_commit[:8]}.[/dim]"
            )

        if dry_run:
            continue

        try:
            temp_dir = Path(tempfile.mkdtemp(prefix=".repowise-seed-", dir=r_path))
            temp_dirs.append((r_path, temp_dir))

            # The base's update markers belong to the base: a copied lock
            # would defer this checkout's update to a run that never covers it.
            _copy_seed_tree(src_repo / ".repowise", temp_dir)

            # Since config.yaml is copied atomically alongside state.json, the
            # config_fingerprint remains valid.
            st_data = json.loads((temp_dir / "state.json").read_text(encoding="utf-8"))

            if include_submodules is not None:
                state_include = st_data.get("include_submodules", False)
                if include_submodules != state_include:
                    warn(
                        f"--include-submodules={include_submodules} "
                        f"conflicts with copied state ({state_include}). Seeded state "
                        f"will take precedence."
                    )

            (temp_dir / "state.json").write_text(json.dumps(st_data, indent=2), encoding="utf-8")

            _adopt_repository_identity(temp_dir, src_repo=src_repo, dest_repo=r_path)
        except Exception as e:
            console.print(f"[yellow]Error staging seed for {r_path}: {e}.[/yellow]")
            success = False
            break

    if not success:
        for _, temp_dir in temp_dirs:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return False

    if dry_run:
        return True

    backups_created: list[tuple[Path, Path]] = []
    renamed_targets: list[Path] = []

    try:
        # Pass 1: backup existing
        for r_path, _ in temp_dirs:
            target = r_path / ".repowise"
            if target.exists():
                backup = r_path / f".repowise.bak.{uuid.uuid4().hex[:8]}"
                target.rename(backup)
                backups_created.append((target, backup))

        # Pass 2: rename temp to target
        for r_path, temp_dir in temp_dirs:
            target = r_path / ".repowise"
            temp_dir.rename(target)
            renamed_targets.append(target)

        # Pass 3: clean backups
        for _, backup in backups_created:
            shutil.rmtree(backup, ignore_errors=True)
    except Exception:
        # Rollback target renames
        for target in renamed_targets:
            shutil.rmtree(target, ignore_errors=True)
        # Rollback backups
        for target, backup in backups_created:
            if backup.exists():
                backup.rename(target)
        # Clean temp dirs
        for _, temp_dir in temp_dirs:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    return True
