"""An ADR binds to the code files its decision names, and to nothing else."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from repowise.core.analysis.decisions.extractor import DecisionExtractor
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import parse_file

_SOURCES = {
    "src/SessionStore.ts": (
        "export function save(dir: string): string { return dir; }\n"
        "export function pruneStale(dir: string): void {}\n"
    ),
    "src/locks.ts": "export class LockFile {\n  acquire(): void {}\n  releaseAll(): void {}\n}\n",
    "src/orchestrator.ts": "export function runLoop(): void {}\n",
    "src/a/helpers.ts": "export function sharedHelper(): void {}\n",
    "src/b/helpers.ts": "export function sharedHelper(): void {}\n",
    "src/SessionStore.test.ts": "export function testOnlyHelper(): void {}\n",
    "src/retry.ts": "export function retryWithBackoff(): void {}\n",
}


def _parsed(tmp_path: Path) -> tuple[list, dict[str, bytes]]:
    parsed, source_map = [], {}
    for rel, src in _SOURCES.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(src, encoding="utf-8")
        raw = src.encode("utf-8")
        info = FileInfo(
            path=rel,
            abs_path=str(target),
            language="typescript",
            size_bytes=len(raw),
            git_hash="",
            last_modified=datetime.now(),
            is_test=".test." in rel,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        parsed.append(parse_file(info, raw))
        source_map[rel] = raw
    return parsed, source_map


async def _adr(tmp_path: Path, body: str, *, parsed: bool = True):
    adr_dir = tmp_path / "docs" / "adr"
    adr_dir.mkdir(parents=True, exist_ok=True)
    (adr_dir / "0007-locking.md").write_text(body, encoding="utf-8")
    files, source_map = _parsed(tmp_path) if parsed else ([], None)
    ex = DecisionExtractor(repo_path=tmp_path, parsed_files=files, source_map=source_map)
    (decision,) = await ex.discover_adrs()
    return decision


async def test_decision_names_bind_to_their_defining_files(tmp_path):
    d = await _adr(
        tmp_path,
        "# Session locking\n\n## Context\n\n`runLoop` hands out sessions.\n\n"
        "## Decision\n\nAcquire a lock when `SessionStore.save()` hands out a session, "
        "via `LockFile.acquire`, and clean up in `pruneStale()`. Lock with `O_EXCL` and "
        "`process.kill(pid, 0)`. See [the retry module](../../src/retry.ts).\n",
    )
    assert sorted(d.affected_files) == ["src/SessionStore.ts", "src/locks.ts", "src/retry.ts"]
    assert d.affected_modules == ["src"]


async def test_context_and_rejected_options_never_bind(tmp_path):
    d = await _adr(
        tmp_path,
        "# Locking\n\n## Context\n\n`runLoop` and `src/orchestrator.ts` race.\n\n"
        "## Decision\n\nUse a lock in `pruneStale`.\n\n"
        "## Rejected alternatives\n\n- `retryWithBackoff` on contention.\n",
    )
    assert d.affected_files == ["src/SessionStore.ts"]


async def test_ambiguous_test_only_and_external_names_bind_nothing(tmp_path):
    d = await _adr(
        tmp_path,
        "# Helpers\n\n## Decision\n\nCall `sharedHelper` and `testOnlyHelper`, never "
        "`lodash.debounce`, `Effect.gen` or `save`. Keep `docs/adr/0007-locking.md` short "
        "and do not touch `src/missing.ts`.\n",
    )
    assert d.affected_files == []


async def test_no_parsed_files_keeps_the_text_scope(tmp_path):
    d = await _adr(
        tmp_path,
        "# Locking\n\n## Decision\n\nUse `pruneStale` in `src/SessionStore.ts`.\n",
        parsed=False,
    )
    assert d.affected_files == []


async def test_negated_clauses_and_inline_rejected_options_bind_nothing(tmp_path):
    d = await _adr(
        tmp_path,
        "# Locking\n\n## Decision\n\nBuild locks on `LockFile.acquire`. Never on `runLoop`; "
        "do not touch `src/retry.ts`.\n\nRejected alternatives:\n\n- Call `pruneStale` first.\n",
    )
    assert d.affected_files == ["src/locks.ts"]


async def test_a_negated_list_and_bare_prose_words_bind_nothing(tmp_path):
    d = await _adr(
        tmp_path,
        "# Locking\n\n## Decision\n\nNever call `runLoop`, `pruneStale` or `retryWithBackoff` "
        "from a lock. Avoid: `sharedHelper`, `LockFile.acquire`. The LockFile and pruneStale "
        "helpers stay as they are.\n",
    )
    assert d.affected_files == []


async def test_options_considered_and_qualified_owners_bind_nothing(tmp_path):
    d = await _adr(
        tmp_path,
        "# Locking\n\n## Decision\n\nWrap `vendor.LockFile.acquire` once.\n\n"
        "Options considered:\n\n- `pruneStale` on every call.\n",
    )
    assert d.affected_files == []


async def test_a_named_test_file_binds_nothing(tmp_path):
    d = await _adr(
        tmp_path,
        "# Locking\n\n## Decision\n\nKeep the cases in `../../src/SessionStore.test.ts`.\n",
    )
    assert d.affected_files == []


async def test_members_bind_through_their_owner_and_packages_by_folder(tmp_path):
    d = await _adr(
        tmp_path,
        "# Locks\n\n## Decision\n\nCall `releaseAll` at shutdown. Route through "
        "`a.sharedHelper`. Keep the same stance as `runLoop`.\n",
    )
    assert d.affected_files == ["src/a/helpers.ts"]
    d = await _adr(tmp_path, "# Locks\n\n## Decision\n\nCall `LockFile.releaseAll` at shutdown.\n")
    assert d.affected_files == ["src/locks.ts"]


async def test_a_rejected_subsection_inside_the_decision_binds_nothing(tmp_path):
    d = await _adr(
        tmp_path,
        "# Locks\n\n## Decision\n\nGuard with a lock.\n\n### Lock release\n\n"
        "Release in `pruneStale()`.\n\n### Rejected alternatives\n\n- Retry in `retryWithBackoff`.\n",
    )
    assert d.affected_files == ["src/SessionStore.ts"]


async def test_a_negated_chinese_sentence_binds_nothing(tmp_path):
    d = await _adr(
        tmp_path,
        "# Locks\n\n## Decision\n\n\u5b83\u4e0d\u5728 `runLoop` \u91cc\u3002"
        "\u9501\u7531 `pruneStale` \u6e05\u7406\u3002\n",
    )
    assert d.affected_files == ["src/SessionStore.ts"]


def test_a_list_marker_fence_hides_headings():
    from repowise.core.analysis.decisions.adr import split_headings

    for opener, closer in [("- ```", "```"), ("1. ~~~", "~~~")]:
        sections = split_headings(
            f"# Title\n\n## Decision\n\n{opener}\n## Consequences\n{closer}\n\nWe pick X.\n"
        )

        assert set(sections) == {"title", "decision"}
        assert "We pick X." in sections["decision"]
