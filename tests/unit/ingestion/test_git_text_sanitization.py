"""GitPython's surrogate-escaped text must be safe to persist."""

from __future__ import annotations

import subprocess
from contextlib import closing

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.author_identity import clean_git_text
from repowise.core.ingestion.git_indexer import GitIndexer, GitIndexTier
from repowise.core.ingestion.git_indexer.function_blame import _parse_porcelain

_SHA = "a" * 40
_ESCAPED_BYTES = "\\xd1\\xf7"


def _git(repo, *args: str, input: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        input=input,
        check=True,
        capture_output=True,
    ).stdout


def _commit_with_raw_identity(repo_path) -> bytes:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo_path, check=True)
    (repo_path / "legacy.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo_path, "add", "legacy.py")
    tree = _git(repo_path, "write-tree").strip()
    invalid = b"\xd1\xf7"
    commit = (
        b"tree "
        + tree
        + b"\n"
        + b"author Legacy "
        + invalid
        + b" <"
        + invalid
        + b"@example.com> 1700000000 +0000\n"
        + b"committer Legacy "
        + invalid
        + b" <"
        + invalid
        + b"@example.com> 1700000000 +0000\n"
        + b"\nlegacy "
        + invalid
        + b"\n"
    )
    sha = _git(repo_path, "hash-object", "-t", "commit", "-w", "--stdin", input=commit).strip()
    _git(repo_path, "update-ref", "refs/heads/main", sha.decode("ascii"))
    _git(repo_path, "reset", "-q", "--hard", sha.decode("ascii"))
    return commit


def test_clean_git_text_escapes_surrogate_escaped_bytes() -> None:
    raw = b"\xd1\xf7@example.com"
    value = raw.decode("utf-8", "surrogateescape")

    cleaned = clean_git_text(value)
    assert cleaned == f"{_ESCAPED_BYTES}@example.com"
    assert cleaned is not None
    cleaned.encode("utf-8")
    assert clean_git_text(None) is None
    assert clean_git_text("valid ✓") == "valid ✓"


def test_clean_git_text_preserves_distinct_invalid_identities() -> None:
    first = "иван@example.com".encode("cp1251").decode("utf-8", "surrogateescape")
    second = "олег@example.com".encode("cp1251").decode("utf-8", "surrogateescape")

    cleaned_first = clean_git_text(first)
    cleaned_second = clean_git_text(second)

    assert cleaned_first == "\\xe8\\xe2\\xe0\\xed@example.com"
    assert cleaned_second == "\\xee\\xeb\\xe5\\xe3@example.com"
    assert cleaned_first != cleaned_second


def test_parse_porcelain_cleans_surrogate_escaped_identity() -> None:
    invalid = b"\xd1\xf7"
    author = invalid.decode("utf-8", "surrogateescape")
    raw = (
        f"{_SHA} 1 1 1\n"
        f"author Legacy {author}\n"
        f"author-mail <{author}@example.com>\n"
        "author-time 1700000000\n"
        "\tvalue = 1\n"
    )

    _lines, authors, _boundaries = _parse_porcelain(raw)
    name, email = authors[_SHA]

    assert name == f"Legacy {_ESCAPED_BYTES}"
    assert email == f"{_ESCAPED_BYTES}@example.com"
    name.encode("utf-8")
    email.encode("utf-8")


@pytest.mark.asyncio
async def test_index_repo_cleans_a_non_utf8_author_identity(tmp_path) -> None:
    _commit_with_raw_identity(tmp_path)

    summary, results = await GitIndexer(tmp_path, tier=GitIndexTier.FULL).index_repo("repo1")

    meta = next(row for row in results if row["file_path"] == "legacy.py")
    expected_email = f"{_ESCAPED_BYTES}@example.com"
    assert meta["primary_owner_email"] == expected_email
    assert summary.commit_rows[0]["author_email"] == expected_email
    assert summary.commit_rows[0]["author_name"] == f"Legacy {_ESCAPED_BYTES}"
    assert all(
        value.encode("utf-8")
        for value in (
            meta["primary_owner_name"],
            meta["primary_owner_email"],
            summary.commit_rows[0]["subject"],
        )
    )


def test_init_completes_with_a_non_utf8_author_identity(tmp_path) -> None:
    import sqlite3

    _commit_with_raw_identity(tmp_path)

    result = CliRunner().invoke(
        cli,
        ["init", str(tmp_path), "--index-only", "--yes"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0
    assert (tmp_path / ".repowise" / "state.json").exists()
    with closing(sqlite3.connect(tmp_path / ".repowise" / "wiki.db")) as conn:
        email = conn.execute(
            "SELECT primary_owner_email FROM git_metadata WHERE file_path = 'legacy.py'"
        ).fetchone()[0]
    assert email == f"{_ESCAPED_BYTES}@example.com"
