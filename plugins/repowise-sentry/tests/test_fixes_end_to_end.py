"""``repowise sources sync --source sentry`` end to end: the line it prints and what the fix surfaces read.

A small checkout gets a hand-made index (a repository row, no pages), Sentry
is the fake in conftest.py, and the sync runs through repowise's own CLI, the
issue seam's store and the readers ``get_why``, change cards and the fix walk
use. A Jira link stored on the same commit under ``API-42`` stays as it was.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from conftest import FIXTURES, SECRET, FakeSentry
from repowise_sentry import SETTINGS, TOKEN, SentryFixes, SentrySource
from sqlalchemy import select

from repowise.core.evidence.sources import evidence_sources
from repowise.core.issues import issue_sources
from repowise.core.issues.sources import StoredLink
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine, init_db
from repowise.core.persistence.models import IssueLink, Repository
from repowise.core.settings.plugins import register_settings


def _git(root: Path, *args: str) -> str:
    import subprocess

    out = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _commit(root: Path, path: str, text: str, message: str) -> str:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")
    _git(root, "add", path)
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def checkout(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "shop"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "alice@example.com")
    _git(root, "config", "user.name", "Alice")
    shas = {
        "first": _commit(root, "app/db.py", "def load(k):\n    return {}[k]\n", "add db"),
        "fix": _commit(
            root,
            "app/db.py",
            "def load(k):\n    return {}.get(k)\n",
            "Handle the missing key\n\nFixes MY-API-26",
        ),
        "jira": _commit(
            root, "app/cart.py", "def total(x):\n    return sum(x)\n", "Cart totals\n\nFixes API-42"
        ),
    }
    (root / ".repowise").mkdir()
    (root / ".repowise" / "config.yaml").write_text(
        "plugins:\n  sentry:\n    org: acme\n    projects: [my-api, api]\n", encoding="utf-8"
    )
    asyncio.run(_seed(root, shas["fix"]))
    return root, shas


async def _seed(root: Path, head: str) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            session.add(
                Repository(id="r1", name="shop", local_path=str(root), url="", head_commit=head)
            )
    finally:
        await engine.dispose()


async def _read(root: Path, fn) -> Any:
    engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
    try:
        async with get_session(create_session_factory(engine)) as session:
            return await fn(session)
    finally:
        await engine.dispose()


@pytest.fixture
def plugin(sentry: FakeSentry, monkeypatch) -> FakeSentry:
    """The plugin registered as its entry point would, talking to the fake."""
    with contextlib.suppress(ValueError):  # already registered by an earlier test
        register_settings(*SETTINGS)
    for registry, name, impl in (
        (evidence_sources, "sentry", SentrySource(transport=sentry.transport())),
        (issue_sources, "sentry", SentryFixes(transport=sentry.transport())),
    ):
        monkeypatch.setitem(registry._impls, name, impl)
    monkeypatch.setenv(TOKEN.env.name, SECRET)
    return sentry


def _sentry_knows(sentry: FakeSentry, short: str, issue_id: str, project: str, sha: str) -> None:
    found = json.loads((FIXTURES / "shortid.json").read_text(encoding="utf-8"))
    sentry.short_ids[short] = {
        **found,
        "shortId": short,
        "groupId": issue_id,
        "projectSlug": project,
    }
    issue = json.loads((FIXTURES / "issue_details.json").read_text(encoding="utf-8"))
    issue["activity"].append(
        {
            "id": "1563270699",
            "type": "set_resolved_in_release",
            "data": {"version": "2026.12.8", "commit": {"id": sha, "message": f"Fixes {short}"}},
            "dateCreated": "2026-12-08T07:12:00Z",
        }
    )
    sentry.details[issue_id] = {
        **issue,
        "id": issue_id,
        "shortId": short,
        "status": "resolved",
        "statusDetails": {"inRelease": "2026.12.8", "actor": None},
    }


def _sync(root: Path) -> Any:
    from repowise.cli.main import cli

    return CliRunner().invoke(cli, ["sources", "sync", "--source", "sentry", "--path", str(root)])


def _issue_line(output: str) -> str:
    """The issue source's line, unwrapped: the console wraps at the terminal's width.

    The sync's last line points at the next setup step, so it is left out.
    """
    text = " ".join(output.rstrip().rsplit("\n", 1)[0].split())
    return "issue-source" + text.split("issue-source", 1)[1]


def test_a_sync_prints_the_fixes_and_every_surface_reads_them(checkout, plugin) -> None:
    from repowise.core.persistence.crud.issue_links import (
        change_issue_quotes,
        commit_issues,
        load_tracker_fixes,
        store_issue_links,
    )

    root, shas = checkout
    _sentry_knows(plugin, "MY-API-26", "6081234567", "my-api", shas["fix"])
    _sentry_knows(plugin, "API-42", "6081234999", "api", shas["jira"])

    async def jira(session):
        link = StoredLink(
            shas["jira"], "API-42", "feature", "Done", "Cart totals", "", "message names API-42"
        )
        await store_issue_links(session, "r1", [link], source="jira")

    asyncio.run(_read(root, jira))

    result = _sync(root)
    assert result.exit_code == 0, result.output
    assert _issue_line(result.output) == (
        "issue-source sentry: stored 2 issue links (2 to a bug or incident). 2 commits count "
        "as fixes: Sentry resolved API-42, MY-API-26. Next: repowise update"
    )
    assert SECRET not in result.output

    async def surfaces(session):
        rows = (await session.execute(select(IssueLink.issue_key, IssueLink.source))).all()
        return (
            sorted(rows),
            await load_tracker_fixes(session, "r1"),
            await commit_issues(session, "r1", [shas["fix"]]),
            await change_issue_quotes(session, "r1", [], [shas["fix"]]),
        )

    rows, fixes, why, card = asyncio.run(_read(root, surfaces))
    # The Jira link on the same commit is untouched: the Sentry one is keyed apart.
    assert rows == [("API-42", "jira"), ("sentry:API-42", "sentry"), ("sentry:MY-API-26", "sentry")]
    assert fixes == {
        shas["fix"]: frozenset({"sentry:MY-API-26"}),
        shas["jira"]: frozenset({"sentry:API-42"}),
    }
    assert why == {
        shas["fix"]: [
            {
                "key": "sentry:MY-API-26",
                "type": "bug",
                "status": "resolved",
                "title": "SIGSEGV / SEGV_MAPERR / 0x0",
                "url": "https://sentry.io/organizations/acme/issues/6081234567/",
            }
        ]
    }
    assert card == ["sentry:MY-API-26 (bug, resolved): SIGSEGV / SEGV_MAPERR / 0x0"]


def test_nothing_resolved_adds_no_words(checkout, plugin) -> None:
    root, _ = checkout
    result = _sync(root)
    assert result.exit_code == 0, result.output
    assert _issue_line(result.output) == (
        "issue-source sentry: stored 0 issue links. Next: repowise update"
    )


def test_a_fix_stays_once_sentry_forgets_the_issue(checkout, plugin) -> None:
    from repowise.core.persistence.crud.issue_links import load_tracker_fixes

    root, shas = checkout
    _sentry_knows(plugin, "MY-API-26", "6081234567", "my-api", shas["fix"])
    assert _sync(root).exit_code == 0
    # Past Sentry's retention the issue is gone: its short id answers 404.
    plugin.short_ids.clear()
    result = _sync(root)
    assert result.exit_code == 0, result.output
    fixes = asyncio.run(_read(root, lambda session: load_tracker_fixes(session, "r1")))
    assert fixes == {shas["fix"]: frozenset({"sentry:MY-API-26"})}
