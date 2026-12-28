"""Security finding writers."""

from __future__ import annotations

import asyncio
from typing import Any

import structlog

logger = structlog.get_logger("repowise.core.pipeline.persist")


async def persist_security_findings(result: Any, session: Any, repo_id: str) -> str | None:
    """Scan every parsed file's source and replace its security findings.

    Source bytes come from ``result.source_map`` (ingestion read them once);
    ``FileInfo`` itself carries no content, only ``content_hash``, so reading
    it off ``file_info`` yields empty text and a scan that can never fire.
    Resume views without a ``source_map`` degrade to the symbol-name scan.
    Returns a sentence naming the files the scan failed on, or None.
    """
    source_map = getattr(result, "source_map", None) or {}
    return await _replace_security_findings(session, repo_id, result.parsed_files, source_map)


async def persist_incremental_security_findings(
    session: Any,
    repo_id: str,
    parsed_files: list[Any] | None,
    source_map: dict[str, Any] | None,
    changed_paths: list[str],
) -> str | None:
    """Rescan the changed and added files' working-tree security findings.

    Without this, update kept every finding from the last full index: new
    secrets in changed files were missed and old rows pointed at moved lines.
    Deleted files are dropped by ``prune_deleted_file_rows``. No source map
    means no text to scan, and scanning empty text would wipe real findings,
    so that case is a no-op. Returns what ``persist_security_findings`` does.
    """
    if not parsed_files or not source_map:
        return None
    changed = set(changed_paths)
    targets = [pf for pf in parsed_files if pf.file_info.path in changed]
    if not targets:
        return None
    return await _replace_security_findings(session, repo_id, targets, source_map)


async def _replace_security_findings(
    session: Any, repo_id: str, parsed_files: Any, source_map: dict[str, Any]
) -> str | None:
    from repowise.core.analysis.security_scan import SecurityScanner, scan_source_map

    # The scan is CPU-bound regex work over every file's text; on a large repo
    # it runs for seconds, so keep it off the event loop.
    findings_by_file, scanned_paths = await asyncio.to_thread(
        scan_source_map, parsed_files, source_map
    )
    await SecurityScanner(session, repo_id).replace_findings(findings_by_file, scanned_paths)
    failed = sorted({pf.file_info.path for pf in parsed_files} - set(scanned_paths))
    if not failed:
        return None
    more = f" and {len(failed) - 5} more" if len(failed) > 5 else ""
    return (
        f"Security scan could not finish {len(failed)} file(s): {', '.join(failed[:5])}{more}. "
        "They were not checked; findings stored for them earlier are kept."
    )


async def rescan_repo_security(
    repo_path: Any, parsed_files: Any, source_map: dict[str, Any]
) -> str | None:
    """Replace every working-tree security finding from a whole-repo parse.

    The rescan a scanner version bump owes (#3072): the incremental persist only
    rescans the changed files, so every other file keeps rows the old scanner
    wrote. *parsed_files* and *source_map* must cover the whole repo.
    ``replace_findings`` only replaces working-tree rows; history rows from
    ``scan --history`` are untouched. Returns what ``persist_security_findings`` does.
    """
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import resolve_db_url

    if parsed_files and not source_map:
        # Scanning no text would wipe every real finding; fail so the stamp stays.
        raise ValueError("a full security rescan needs the parsed source text")
    engine = create_engine(resolve_db_url(repo_path))
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
            return await _replace_security_findings(session, repo.id, parsed_files, source_map)
    finally:
        await engine.dispose()
